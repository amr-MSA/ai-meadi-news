import os
import tempfile
import unittest
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_ROOT, "news_bot"))

from contract import ContractError, TAXONOMY, validate_response, taxonomy_prompt, to_interactions_schema
from decision_engine import evaluate_analysis
from event_matcher import build_event_context, retrieve_event_candidates
from event_store import EventStore, canonicalize_url
from pipeline import analyze_and_choose, reserve_choice
from telegram import markdown_to_telegram_html


def make_analysis(**overrides):
    item = {
        "candidate_id": 1,
        "decision": "new_event",
        "matched_event_id": "none",
        "domain": "cybersecurity",
        "event_type": "ransomware",
        "affected_assets": ["database"],
        "attack_vectors": ["supply_chain"],
        "event_status": "under_investigation",
        "article_role": "initial_report",
        "event_date": "2026-12-20",
        "organizations": [{"name": "Acme", "role": "affected"}],
        "products": ["Acme Cloud"],
        "facts": [{
            "text": "Acme confirmed unauthorized access to its database.",
            "occurred_at": "2026-12-20",
            "fact_type": "discovery",
            "novelty": "new",
        }],
        "reliability": "corroborated",
        "title": "Acme confirms ransomware incident",
        "summary": "Acme confirmed a ransomware incident affecting its database.",
        "details": ["The investigation is ongoing."],
        "importance_score": 90,
        "reason": "New incident with a confirmed statement.",
        "channel_context_summary": "2026-12-28: نُشر خبر تأكيد حادث أمني أصاب قاعدة بيانات Acme.",
    }
    item.update(overrides)
    return item


class ContractTests(unittest.TestCase):
    def test_taxonomy_is_closed_and_sent_to_prompt(self):
        prompt = taxonomy_prompt()
        for value in TAXONOMY["event_types"]:
            self.assertIn(value, prompt)
        self.assertIn("Never pluralize", prompt)

    def test_interactions_schema_uses_standard_json_schema_types(self):
        schema = to_interactions_schema()
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["properties"]["analyses"]["type"], "array")
        self.assertEqual(schema["properties"]["analyses"]["items"]["type"], "object")

    def test_contract_rejects_new_or_renamed_keys(self):
        item = make_analysis()
        item["eventType"] = item.pop("event_type")
        with self.assertRaises(ContractError):
            validate_response({"analyses": [item]}, [1], {1: []})

    def test_contract_rejects_unknown_enum_value(self):
        item = make_analysis(event_type="database_hack")
        with self.assertRaises(ContractError):
            validate_response({"analyses": [item]}, [1], {1: []})

    def test_contract_canonicalizes_safe_taxonomy_aliases(self):
        item = make_analysis(
            event_type="Attack",
            affected_assets=["personal data"],
            attack_vectors=["supply chain"],
        )
        result = validate_response({"analyses": [item]}, [1], {1: []})[0]
        self.assertEqual(result["event_type"], "cyberattack")
        self.assertEqual(result["affected_assets"], ["personal_data"])
        self.assertEqual(result["attack_vectors"], ["supply_chain"])

    def test_contract_rejects_duplicates_after_canonicalization(self):
        item = make_analysis(attack_vectors=["supply_chain", "supply chain"])
        with self.assertRaises(ContractError):
            validate_response({"analyses": [item]}, [1], {1: []})

    def test_contract_rejects_event_id_not_supplied_for_candidate(self):
        item = make_analysis(decision="new_development", matched_event_id="evt_other")
        with self.assertRaises(ContractError):
            validate_response({"analyses": [item]}, [1], {1: ["evt_known"]})

    def test_contract_accepts_exact_shape(self):
        item = make_analysis()
        self.assertEqual(validate_response({"analyses": [item]}, [1], {1: []}), [item])


class TelegramFormattingTests(unittest.TestCase):
    def test_markdown_is_converted_to_telegram_html(self):
        rendered = markdown_to_telegram_html("## عنوان\n**مهم** `SELECT 1`\n> اقتباس\n- نقطة\n```sql\nSELECT 1;\n```")
        self.assertIn("<b>عنوان</b>", rendered)
        self.assertIn("<b>مهم</b>", rendered)
        self.assertIn("<code>SELECT 1</code>", rendered)
        self.assertIn("<blockquote>اقتباس</blockquote>", rendered)
        self.assertIn("• نقطة", rendered)
        self.assertIn("<pre><code>SELECT 1;</code></pre>", rendered)


class EventStoreTests(unittest.TestCase):
    def test_event_is_persisted_with_initial_facts_and_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "events.json")
            store = EventStore(path)
            article = {
                "link": "https://example.com/story?utm_source=rss",
                "title": "Acme confirms incident",
                "summary": "Incident summary",
                "source_name": "Example",
                "published_at": "2026-12-20T10:00:00Z",
            }
            event = store.create_event(
                make_analysis(), article, "daily", 123, "https://t.me/channel/123"
            )
            self.assertEqual(len(event["timeline"]), 1)
            self.assertEqual(event["publications"][0]["state"], "published")
            loaded = EventStore(path)
            self.assertEqual(loaded.get(event["event_id"])["canonical_title"], event["canonical_title"])

    def test_channel_context_is_compact_and_event_based(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {
                "link": "https://example.com/context",
                "title": "Acme confirms incident",
                "source_name": "Example",
            }
            event = store.create_event(make_analysis(), article, "daily")
            context = store.build_channel_context()
            self.assertEqual(len(context["published_events"]), 1)
            compact = context["published_events"][0]
            self.assertEqual(compact["event_id"], event["event_id"])
            self.assertEqual(compact["status"], "under_investigation")
            self.assertIn("Acme confirms incident", compact["published_article_titles"])
            self.assertEqual(compact["update_count"], 0)

    def test_image_quota_counts_only_successfully_published_images(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {"link": "https://example.com/image", "title": "Image"}
            event = store.create_event(
                make_analysis(), article, "daily", publication_state="pending",
                publication_token="image-token", run_id="run-1",
            )
            self.assertEqual(store.count_images_today(), 0)
            store.complete_publication(event["event_id"], "image-token", has_image=True)
            self.assertEqual(store.count_images_today(), 1)

    def test_url_tracking_parameters_are_canonicalized(self):
        self.assertEqual(
            canonicalize_url("https://EXAMPLE.com/story/?utm_source=x&ref=home#top"),
            "https://example.com/story?ref=home",
        )

    def test_same_article_cannot_be_added_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {"link": "https://example.com/story", "title": "Story"}
            store.create_event(make_analysis(), article, "daily")
            with self.assertRaises(ValueError):
                store.create_event(make_analysis(), article, "daily")

    def test_update_requires_new_timeline_fact(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {"link": "https://example.com/first", "title": "First", "source_name": "A"}
            event = store.create_event(make_analysis(), article, "daily")
            update = make_analysis(
                candidate_id=1,
                decision="new_development",
                matched_event_id=event["event_id"],
                facts=[{
                    "text": "Acme confirmed unauthorized access to its database.",
                    "occurred_at": "2026-12-20",
                    "fact_type": "discovery",
                    "novelty": "new",
                }],
            )
            with self.assertRaises(ValueError):
                store.update_event(event["event_id"], update, {
                    "link": "https://example.com/second", "title": "Second", "source_name": "B"
                }, "daily")

    def test_corrupt_memory_never_falls_back_to_empty(self):
        from event_store import StoreCorruptionError
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "events.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{broken")
            with self.assertRaises(StoreCorruptionError):
                EventStore(path)

    def test_stale_pending_delivery_becomes_unknown_not_retried(self):
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {"link": "https://example.com/pending", "title": "Pending"}
            event = store.create_event(
                make_analysis(), article, "daily",
                publication_state="pending", publication_token="token-1",
            )
            event["publications"][0]["reserved_at"] = (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat()
            store.save()
            self.assertEqual(store.recover_stale_pending(max_age_minutes=30), 1)
            self.assertEqual(
                store.get(event["event_id"])["publications"][0]["state"],
                "delivery_unknown",
            )

    def test_definitive_failure_rolls_back_new_event(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            event = store.create_event(
                make_analysis(),
                {"link": "https://example.com/fail", "title": "Failed"},
                "daily",
                publication_state="pending",
                publication_token="token-fail",
            )
            store.fail_publication(event["event_id"], "token-fail", ambiguous=False)
            self.assertIsNone(store.get(event["event_id"]))

    def test_ambiguous_failure_keeps_event_as_unknown_to_prevent_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            event = store.create_event(
                make_analysis(),
                {"link": "https://example.com/unknown", "title": "Unknown delivery"},
                "daily",
                publication_state="pending",
                publication_token="token-unknown",
            )
            store.fail_publication(event["event_id"], "token-unknown", ambiguous=True)
            self.assertEqual(
                store.get(event["event_id"])["publications"][0]["state"],
                "delivery_unknown",
            )
            self.assertTrue(store.is_seen_url("https://example.com/unknown"))

    def test_legacy_exact_url_is_not_republished(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            store.data["legacy_article_urls"] = ["https://example.com/old"]
            store.save()
            self.assertTrue(store.is_seen_url("https://example.com/old?utm_source=rss"))
    def test_foreign_run_pending_delivery_is_never_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            event = store.create_event(
                make_analysis(),
                {"link": "https://example.com/previous-run", "title": "Previous run"},
                "daily",
                publication_state="pending",
                publication_token="token-old",
                run_id="run-old",
                delivery_text="prepared message",
            )
            self.assertEqual(len(store.pending_publications("run-old", "daily")), 1)
            self.assertEqual(store.recover_foreign_pending("run-new"), 1)
            self.assertEqual(store.pending_publications("run-old", "daily"), [])
            self.assertEqual(
                store.get(event["event_id"])["publications"][0]["state"],
                "delivery_unknown",
            )
    def test_definitive_update_failure_restores_event_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            first_article = {
                "link": "https://example.com/initial",
                "title": "Initial",
                "source_name": "Source A",
            }
            event = store.create_event(make_analysis(), first_article, "daily")
            update_analysis = make_analysis(
                decision="new_development",
                matched_event_id=event["event_id"],
                summary="Acme has now restored the affected database.",
                event_status="resolved",
                event_date="2026-12-20",
                facts=[{
                    "text": "Acme restored the affected database.",
                    "occurred_at": "2026-12-24",
                    "fact_type": "recovery",
                    "novelty": "new",
                }],
            )
            store.update_event(
                event["event_id"],
                update_analysis,
                {"link": "https://example.com/update", "title": "Update", "source_name": "Source B"},
                "daily",
                publication_state="pending",
                publication_token="update-token",
                run_id="run-1",
                delivery_text="post",
            )
            store.fail_publication(event["event_id"], "update-token", ambiguous=False)
            restored = store.get(event["event_id"])
            self.assertEqual(restored["summary"], make_analysis()["summary"])
            self.assertEqual(restored["event_status"], "under_investigation")
            self.assertEqual(restored["event_date"], "2026-12-20")
            self.assertEqual(len(restored["timeline"]), 1)
            self.assertEqual(len(restored["articles"]), 1)
            self.assertEqual(len(restored["publications"]), 1)
    def test_weekly_digest_reservation_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            self.assertTrue(store.reserve_weekly_digest("2026-W53", "digest", "run-1"))
            self.assertFalse(store.reserve_weekly_digest("2026-W53", "digest again", "run-1"))
            self.assertEqual(store.pending_weekly_digest("2026-W53", "run-1")["delivery_text"], "digest")
            store.complete_weekly_digest("2026-W53", "run-1", 42, "https://t.me/channel/42")
            self.assertFalse(store.reserve_weekly_digest("2026-W53", "duplicate", "run-2"))
            self.assertEqual(store.data["weekly_digests"]["2026-W53"]["state"], "published")

    def test_weekly_digest_foreign_pending_becomes_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            store.reserve_weekly_digest("2026-W53", "digest", "run-old")
            self.assertEqual(store.recover_foreign_weekly_pending("run-new"), 1)
            self.assertIsNone(store.pending_weekly_digest("2026-W53", "run-old"))
            self.assertEqual(store.data["weekly_digests"]["2026-W53"]["state"], "delivery_unknown")

class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.event = {
            "event_id": "evt_acme",
            "timeline": [{
                "text": "Acme confirmed unauthorized access to its database.",
                "occurred_at": "2026-12-20",
                "fact_type": "discovery",
            }],
        }
        self.context = [{"event": self.event, "score": 0.8, "reason": "test"}]

    def test_old_background_story_is_never_published(self):
        analysis = make_analysis(
            decision="historical_reference",
            matched_event_id="evt_acme",
            article_role="historical_background",
        )
        self.assertEqual(evaluate_analysis(analysis, self.context)["action"], "skip")

    def test_new_event_must_not_claim_existing_event_id(self):
        analysis = make_analysis(matched_event_id="evt_acme")
        self.assertEqual(
            evaluate_analysis(analysis, self.context)["reason"],
            "new_event_has_matched_event_id",
        )

    def test_update_requires_novel_fact(self):
        analysis = make_analysis(
            decision="new_development",
            matched_event_id="evt_acme",
            facts=[{
                "text": "Acme confirmed unauthorized access to its database.",
                "occurred_at": "2026-12-20",
                "fact_type": "discovery",
                "novelty": "new",
            }],
        )
        self.assertEqual(evaluate_analysis(analysis, self.context)["reason"], "no_novel_timeline_facts")

    def test_new_fact_allows_update(self):
        analysis = make_analysis(
            decision="new_development",
            matched_event_id="evt_acme",
            facts=[{
                "text": "Acme restored access to the affected cloud database.",
                "occurred_at": "2026-12-24",
                "fact_type": "recovery",
                "novelty": "new",
            }],
        )
        self.assertEqual(evaluate_analysis(analysis, self.context)["action"], "publish_update")

    def test_weak_claim_is_not_published(self):
        analysis = make_analysis(reliability="unverified")
        self.assertEqual(evaluate_analysis(analysis, [])["reason"], "reliability_below_publish_threshold")

    def test_weak_leak_signal_can_be_published_but_not_daily_news(self):
        analysis = make_analysis(reliability="weak")
        self.assertEqual(evaluate_analysis(analysis, [], is_leak=True)["action"], "publish_new")
        self.assertEqual(
            evaluate_analysis(analysis, [], is_leak=False)["reason"],
            "reliability_below_publish_threshold",
        )


class PipelineTests(unittest.TestCase):
    def test_new_event_analysis_reserves_before_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            article = {
                "link": "https://example.com/new-acme-event",
                "title": "Acme announces a new cloud security incident",
                "summary": "Acme confirmed a new incident affecting its cloud service.",
                "source_name": "Example",
                "published_at": "2026-12-25",
            }

            def fake_analyzer(candidates, contexts):
                self.assertEqual(len(candidates), 1)
                self.assertEqual(contexts[1], [])
                return [make_analysis(candidate_id=1)]

            choice = analyze_and_choose([article], store, analyzer=fake_analyzer)
            self.assertEqual(choice["decision"]["action"], "publish_new")
            event_id, token = reserve_choice(
                choice, store, "daily", "run-123", "prepared telegram post"
            )
            pending = store.pending_publications("run-123", "daily")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["event_id"], event_id)
            self.assertEqual(pending[0]["publication_token"], token)
            self.assertEqual(pending[0]["delivery_text"], "prepared telegram post")
            self.assertEqual(store.get(event_id)["publications"][0]["state"], "pending")

    def test_old_article_url_is_filtered_before_gemini(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(os.path.join(directory, "events.json"))
            store.data["legacy_article_urls"] = ["https://example.com/already-seen"]
            store.save()
            called = {"value": False}

            def fake_analyzer(candidates, contexts):
                called["value"] = True
                return []

            choice = analyze_and_choose([{
                "link": "https://example.com/already-seen?utm_source=rss",
                "title": "Old article",
                "summary": "Old summary",
            }], store, analyzer=fake_analyzer)
            self.assertIsNone(choice)
            self.assertFalse(called["value"])

class MatcherTests(unittest.TestCase):
    def test_retrieval_suggests_candidates_but_does_not_decide_identity(self):
        events = [{
            "event_id": "evt_acme",
            "canonical_title": "Acme database ransomware incident",
            "summary": "Acme is investigating a ransomware incident.",
            "domain": "cybersecurity",
            "event_type": "ransomware",
            "organizations": [{"name": "Acme", "role": "affected"}],
            "products": [],
            "articles": [],
            "timeline": [],
        }]
        article = {"title": "Acme says investigation continues after ransomware attack", "summary": "Acme ransomware incident"}
        result = retrieve_event_candidates(article, {
            "domain": "cybersecurity",
            "event_type": "ransomware",
            "organizations": [{"name": "Acme", "role": "affected"}],
        }, events)
        self.assertEqual(result[0]["event"]["event_id"], "evt_acme")
        self.assertEqual(result[0]["reason"], "entity_title_domain_retrieval")

    def test_event_context_is_compact_and_contains_ids(self):
        event = {
            "event_id": "evt_acme",
            "canonical_title": "Acme incident",
            "summary": "Acme incident summary",
            "domain": "cybersecurity",
            "event_type": "data_breach",
            "event_status": "ongoing",
            "event_date": "2026-12-20",
            "organizations": [],
            "products": [],
            "timeline": [],
            "articles": [],
        }
        context = build_event_context({"title": "Acme incident"}, [event])
        self.assertEqual(context[0]["event_id"], "evt_acme")


if __name__ == "__main__":
    unittest.main()

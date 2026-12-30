import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "news_bot"))

from decision_engine import evaluate_analysis
from event_store import EventStore
from memory_index import build_index
from reviewed import ReviewedLog


def event(status="resolved"):
    return {"event_id": "evt_1", "event_status": status, "timeline": [
        {"text": "Police arrested the attacker.", "occurred_at": "2026-12-20"}]}


def update(fact_type, occurred_at, decision="new_development"):
    return {"decision": decision, "matched_event_id": "evt_1", "reliability": "verified",
            "article_role": "follow_up", "facts": [{
                "text": "Hackers first entered the network.", "occurred_at": occurred_at,
                "fact_type": fact_type, "novelty": "new"}]}


class OldCaseTests(unittest.TestCase):
    def action(self, analysis, status="resolved"):
        return evaluate_analysis(analysis, [{"event": event(status)}])["action"]

    def test_beginning_after_ending_is_blocked(self):
        self.assertEqual(self.action(update("incident_start", "unknown")), "skip")

    def test_older_background_is_blocked_even_if_status_unknown(self):
        self.assertEqual(self.action(update("technical_detail", "2026-12-01"), "unknown"), "skip")

    def test_later_development_and_correction_still_publish(self):
        self.assertEqual(self.action(update("legal_action", "2026-12-27")), "publish_update")
        self.assertEqual(self.action(update("discovery", "2026-12-01", "correction")), "publish_update")

    def test_real_memory_is_no_longer_invisible(self):
        store = EventStore(os.path.join(ROOT, "memory", "events.json"))
        context = store.build_channel_context()["published_events"]
        self.assertEqual(len(context), len(store.all_events()))

    def test_english_article_finds_arabic_event_by_words(self):
        store = EventStore(os.path.join(ROOT, "memory", "events.json"))
        article = {"title": "USPS says cyberattack by The Cabal began last week", "summary": ""}
        _, nearest = build_index([article], store.all_events(), embed=lambda texts: None)
        self.assertIn("evt_951996544255dc2b", nearest[1])

    def test_reviewed_url_survives_reload_per_channel(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "r.json")
            log = ReviewedLog(path)
            log.add("leak", "https://example.com/a", "duplicate")
            log.save()
            self.assertTrue(ReviewedLog(path).seen("leak", "https://example.com/a"))
            self.assertFalse(ReviewedLog(path).seen("daily", "https://example.com/a"))


if __name__ == "__main__":
    unittest.main()

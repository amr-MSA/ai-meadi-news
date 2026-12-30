"""Batch analysis and deterministic candidate selection."""

from article_text import fetch_full_text
from decision_engine import evaluate_analysis
from event_matcher import build_event_context, build_event_context_for
from event_store import article_id
from memory_index import build_index


def analyze_and_choose(candidates, event_store, is_leak=False, analyzer=None,
                       reviewed=None, screener=None):
    if not candidates:
        return None
    channel = "leak" if is_leak else "daily"
    candidates = [
        article for article in candidates
        if not event_store.is_seen_url(article.get("link"))
        and not (reviewed and reviewed.seen(channel, article.get("link")))
    ]
    if not candidates:
        print("Nothing new since the last review; no Gemini request used.")
        return None

    def context_for(article, extra_ids=()):
        ranked = build_event_context(article, event_store.all_events(), limit=3)
        by_id = {item["event_id"]: item for item in ranked}
        extra = [event_store.get(i) for i in extra_ids if i not in by_id and event_store.get(i)]
        for item in build_event_context_for(extra):
            by_id[item["event_id"]] = item
        return list(by_id.values())

    related = "none"
    if analyzer is None:
        from gemini_client import analyze_candidate, screen_candidates
        index, nearest = build_index(candidates, event_store.all_events())
        screen = (screener or screen_candidates)(candidates, index, nearest, is_leak)
        if reviewed:
            for number, article in enumerate(candidates, start=1):
                if number in screen["repeats"] or screen["selected"] == 0:
                    reviewed.add(channel, article.get("link"), "screened_out")
        selected = screen["selected"]
        if not selected:
            return None
        related = screen["related"]
        article = candidates[selected - 1]
        wanted = [related] if related != "none" else []
        context = context_for(article, wanted + nearest.get(selected, []))
        article_for_model = {**article, "full_text": fetch_full_text(article)}
        print(f"Full text characters: {len(article_for_model['full_text'])}")
        analyses = analyze_candidate(selected, article_for_model, context, related, is_leak)
        event_ids_by_candidate = {selected: [e["event_id"] for e in context]}
        if not analyses and reviewed:
            reviewed.add(channel, article.get("link"), "stopped_at_identity")
    else:
        contexts = {n: context_for(a) for n, a in enumerate(candidates, start=1)}
        event_ids_by_candidate = {n: [e["event_id"] for e in c] for n, c in contexts.items()}
        analyses = analyzer(candidates, contexts)
    ordered = sorted(
        analyses,
        key=lambda item: (
            item["importance_score"],
            item["reliability"] in {"verified", "corroborated"},
        ),
        reverse=True,
    )
    for analysis in ordered:
        article = candidates[analysis["candidate_id"] - 1]
        possible = [
            {"event": event_store.get(event_id), "score": 0.0, "reason": "gemini_context"}
            for event_id in event_ids_by_candidate[analysis["candidate_id"]]
            if event_store.get(event_id)
        ]
        decision = evaluate_analysis(analysis, possible, is_leak=is_leak)
        if related != "none" and decision["action"] == "publish_new":
            # The two passes disagree about a known case: stay silent.
            decision = {"action": "skip", "reason": "known_case_reported_as_new"}
        if decision["action"] in {"publish_new", "publish_update"}:
            return {
                "analysis": analysis,
                "article": article,
                "decision": decision,
            }
        print(f"Skipped: {decision['reason']}")
        if reviewed:
            reviewed.add(channel, article.get("link"), decision["reason"])
    return None


def reserve_choice(choice, event_store, channel, run_id, delivery_text):
    analysis = choice["analysis"]
    article = choice["article"]
    decision = choice["decision"]
    token = article_id(article.get("link"))
    if decision["action"] == "publish_new":
        event = event_store.create_event(
            analysis, article, channel,
            publication_state="pending",
            publication_token=token,
            run_id=run_id,
            delivery_text=delivery_text,
        )
    elif decision["action"] == "publish_update":
        event = event_store.update_event(
            decision["event"]["event_id"], analysis, article, channel,
            publication_state="pending",
            publication_token=token,
            run_id=run_id,
            delivery_text=delivery_text,
        )
    else:
        raise ValueError("Cannot reserve a choice that is not publishable.")
    return event["event_id"], token


def complete_choice(choice, event_store, event_id, token, telegram_message_id=None, telegram_message_url=None):
    return event_store.complete_publication(
        event_id, token, telegram_message_id, telegram_message_url
    )


def fail_choice(event_store, event_id, token, ambiguous=False):
    event_store.fail_publication(event_id, token, ambiguous=ambiguous)

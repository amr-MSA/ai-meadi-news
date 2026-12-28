"""Batch analysis and deterministic candidate selection."""

from decision_engine import evaluate_analysis
from event_matcher import build_event_context
from event_store import article_id


def analyze_and_choose(candidates, event_store, is_leak=False, analyzer=None):
    if not candidates:
        return None
    candidates = [
        article for article in candidates
        if not event_store.is_seen_url(article.get("link"))
    ]
    if not candidates:
        return None

    event_context_by_candidate = {}
    event_ids_by_candidate = {}
    for index, article in enumerate(candidates, start=1):
        possible = build_event_context(article, event_store.all_events(), limit=4)
        event_context_by_candidate[index] = possible
        event_ids_by_candidate[index] = {
            item["event_id"]: item for item in possible
        }

    if analyzer is None:
        from gemini_client import analyze_candidates
        analyses = analyze_candidates(
            candidates,
            event_context_by_candidate,
            is_leak=is_leak,
        )
    else:
        analyses = analyzer(candidates, event_context_by_candidate)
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
        if decision["action"] in {"publish_new", "publish_update"}:
            return {
                "analysis": analysis,
                "article": article,
                "decision": decision,
            }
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

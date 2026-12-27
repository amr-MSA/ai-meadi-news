"""Deterministic safety gate for Gemini's event relationship decision."""

from difflib import SequenceMatcher

PUBLISHABLE_DAILY_RELIABILITY = {"verified", "corroborated", "moderate"}
PUBLISHABLE_LEAK_RELIABILITY = {"verified", "corroborated", "moderate", "weak"}
UPDATE_DECISIONS = {"new_development", "correction", "retraction"}


def _normalized(value):
    return " ".join(str(value or "").casefold().split())


def _fact_is_new(fact, existing_event):
    text = _normalized(fact.get("text"))
    if not text:
        return False
    for known in existing_event.get("timeline", []):
        previous = _normalized(known.get("text"))
        if previous and SequenceMatcher(None, text, previous).ratio() >= 0.84:
            return False
    return True


def evaluate_analysis(analysis, candidate_events, is_leak=False):
    decision = analysis["decision"]
    matched_id = analysis["matched_event_id"]
    by_id = {item["event"]["event_id"]: item["event"] for item in candidate_events}

    allowed_reliability = PUBLISHABLE_LEAK_RELIABILITY if is_leak else PUBLISHABLE_DAILY_RELIABILITY
    if analysis["reliability"] not in allowed_reliability:
        return {"action": "skip", "reason": "reliability_below_publish_threshold"}

    if analysis["article_role"] in {"historical_background", "retrospective", "opinion"}:
        return {"action": "skip", "reason": "historical_or_opinion_article"}

    if decision in {"duplicate", "historical_reference", "uncertain"}:
        return {"action": "skip", "reason": decision}

    if decision == "new_event":
        if matched_id != "none":
            return {"action": "skip", "reason": "new_event_has_matched_event_id"}
        if not analysis["facts"]:
            return {"action": "skip", "reason": "new_event_has_no_source_facts"}
        return {"action": "publish_new", "reason": "new_event"}

    if decision in UPDATE_DECISIONS:
        event = by_id.get(matched_id)
        if event is None:
            return {"action": "skip", "reason": "matched_event_not_in_candidate_context"}
        novel = [
            fact for fact in analysis["facts"]
            if fact.get("novelty") == "new" and _fact_is_new(fact, event)
        ]
        if not novel:
            return {"action": "skip", "reason": "no_novel_timeline_facts"}
        return {
            "action": "publish_update",
            "reason": decision,
            "event": event,
            "novel_facts": novel,
        }

    return {"action": "skip", "reason": "unrecognized_decision"}

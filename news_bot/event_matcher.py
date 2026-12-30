"""Candidate retrieval only. Similarity suggests candidates; it never proves event identity."""

import re
from difflib import SequenceMatcher

from event_store import canonicalize_url


STOP_WORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "by", "with",
    "after", "before", "from", "as", "at", "is", "are", "was", "were",
    "شركة", "في", "من", "على", "إلى", "عن", "بعد", "قبل", "مع", "هذا", "هذه",
    "التي", "الذي", "تم", "يتم", "أن", "إن", "أو", "و",
}


def normalize(value):
    value = str(value or "").casefold()
    value = re.sub(r"https?://\S+", " ", value)
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(token for token in value.split() if token not in STOP_WORDS and len(token) > 1)


def token_overlap(left, right):
    a, b = set(normalize(left).split()), set(normalize(right).split())
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def text_similarity(left, right):
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _entity_names(analysis):
    names = set()
    for item in analysis.get("organizations", []):
        if isinstance(item, dict) and item.get("name"):
            names.add(normalize(item["name"]))
    names.update(normalize(item) for item in analysis.get("products", []) if item)
    return {name for name in names if name}



def retrieve_event_candidates(article, analysis, events, limit=5):
    url = canonicalize_url(article.get("link"))
    article_text = normalize(
        str(article.get("title", "")) + " " + str(article.get("summary", ""))
    )
    article_tokens = set(article_text.split())
    candidate_entities = _entity_names(analysis)
    results = []

    for event in events:
        event_urls = {
            canonicalize_url(item.get("url"))
            for item in event.get("articles", [])
            if isinstance(item, dict)
        }
        if url and url in event_urls:
            results.append({"event": event, "score": 1.0, "reason": "exact_url"})
            continue

        title_score = text_similarity(article.get("title"), event.get("canonical_title"))
        summary_score = token_overlap(article.get("summary"), event.get("summary"))
        event_entities = _entity_names(event)
        mentioned_entities = {
            name for name in event_entities
            if len(name) >= 3 and name in article_text
        }
        if candidate_entities:
            entity_score = (
                len(candidate_entities & event_entities) / len(candidate_entities | event_entities)
                if event_entities else 0.0
            )
        else:
            entity_score = min(1.0, len(mentioned_entities) / max(1, min(2, len(event_entities))))
        domain_score = 1.0 if analysis.get("domain") == event.get("domain") else 0.0
        type_score = 1.0 if analysis.get("event_type") == event.get("event_type") else 0.0
        legacy_topic_score = token_overlap(
            article_text, event.get("legacy_topic_key", "")
        )

        score = (
            0.28 * title_score
            + 0.25 * summary_score
            + 0.30 * entity_score
            + 0.08 * domain_score
            + 0.05 * type_score
            + 0.04 * legacy_topic_score
        )
        if score >= 0.10:
            results.append({
                "event": event,
                "score": round(score, 4),
                "reason": "entity_title_domain_retrieval",
            })

    results.sort(key=lambda item: item["score"], reverse=True)
    return results[:limit]


def build_event_context(article, events, limit=4):
    ranked = retrieve_event_candidates(article, {}, events, limit=limit)
    return build_event_context_for([item["event"] for item in ranked])


def build_event_context_for(events):
    context = []
    for event in events:
        article_titles = [
            str(article.get("title", "")).strip()
            for article in event.get("articles", [])
            if str(article.get("title", "")).strip()
        ]
        timeline = event.get("timeline", [])
        aliases = list(dict.fromkeys([
            event.get("canonical_title", ""),
            *article_titles,
        ]))
        context.append({
            "event_id": event["event_id"],
            "canonical_title": event.get("canonical_title", ""),
            "summary": event.get("summary", ""),
            "domain": event.get("domain", "other"),
            "event_type": event.get("event_type", "other"),
            "event_status": event.get("event_status", "unknown"),
            "event_date": event.get("event_date", "unknown"),
            "channel_context_summary": event.get("channel_context_summary", ""),
            "legacy_import": bool(event.get("legacy_import")),
            "legacy_topic_key": event.get("legacy_topic_key", ""),
            "aliases": [value for value in aliases[-8:] if value],
            "published_article_titles": article_titles[-8:],
            "organizations": event.get("organizations", [])[:5],
            "products": event.get("products", [])[:5],
            "recent_timeline": [
                {
                    "text": fact.get("text", ""),
                    "occurred_at": fact.get("occurred_at", "unknown"),
                    "fact_type": fact.get("fact_type", "other"),
                }
                for fact in timeline[-5:]
            ],
            "last_update": timeline[-1].get("text", "") if timeline else "",
            "last_update_date": timeline[-1].get("occurred_at", "unknown") if timeline else "unknown",
            "update_count": max(0, len(timeline) - 1),
        })
    return context

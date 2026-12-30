"""Compact, cross-language view of everything already published.

The channel writes Arabic while RSS feeds are English, so every entry also carries
English hints (entities, legacy topic key, original titles and URL words).
"""

import math
import os
import re
from urllib.parse import urlsplit

import requests

from event_matcher import normalize

MAX_INDEX_ENTRIES = 150
EMBEDDING_MODEL = "@cf/baai/bge-m3"


def _slug_words(url):
    parts = [p for p in urlsplit(str(url or "")).path.split("/") if p]
    words = re.findall(r"[A-Za-z]{3,}", parts[-1] if parts else "")
    return " ".join(words[:12])


def keywords(event):
    values = [
        item.get("name", "") if isinstance(item, dict) else str(item)
        for item in event.get("organizations", [])
    ]
    values += [str(item) for item in event.get("products", [])]
    values.append(str(event.get("legacy_topic_key", "")).replace("-", " "))
    for article in event.get("articles", [])[-3:]:
        values.append(str(article.get("title", "")))
        values.append(_slug_words(article.get("url")))
    unique = dict.fromkeys(v.strip() for v in values if v and v.strip())
    return " | ".join(unique)[:300]


def entry(event):
    timeline = event.get("timeline", [])
    last_fact = timeline[-1].get("text", "") if timeline else ""
    description = event.get("channel_context_summary") or "{}: {}".format(
        str(event.get("first_seen_at", ""))[:10], event.get("canonical_title", "")
    )
    return {
        "event_id": event["event_id"],
        "description": str(description)[:320],
        "status": event.get("event_status", "unknown"),
        "keywords": keywords(event),
        "last_fact": str(last_fact)[:200],
        "update_count": max(0, len(timeline) - 1),
    }


def _lexical(article, event_entry):
    left = set(normalize(f"{article.get('title', '')} {article.get('summary', '')}").split())
    right = set(normalize(f"{event_entry['keywords']} {event_entry['description']}").split())
    if not left or not right:
        return 0.0
    return len(left & right) / math.sqrt(len(left) * len(right))


def _embed(texts):
    """Free multilingual embeddings. Returns None on any problem; never blocks publishing."""
    from config import CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN

    if not CLOUDFLARE_API_TOKEN or os.environ.get("DISABLE_EMBEDDINGS"):
        return None
    url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{EMBEDDING_MODEL}"
    try:
        vectors = []
        for start in range(0, len(texts), 50):
            response = requests.post(
                url,
                headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"},
                json={"text": texts[start:start + 50], "truncate_inputs": True},
                timeout=30,
            )
            response.raise_for_status()
            vectors.extend(response.json()["result"]["data"])
        return vectors if len(vectors) == len(texts) else None
    except Exception as exc:
        print(f"Embeddings unavailable, using word matching: {type(exc).__name__}")
        return None


def _cosine(a, b):
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def build_index(candidates, events, embed=_embed):
    """Return (index entries for the prompt, {candidate_id: [nearest event_ids]}).

    Similarity only ranks what Gemini sees; it never decides that two stories match.
    """
    ordered = sorted(events, key=lambda e: str(e.get("last_seen_at", "")), reverse=True)
    entries = [entry(event) for event in ordered]
    if not entries or not candidates:
        return entries[:MAX_INDEX_ENTRIES], {}

    vectors = embed(
        [f"{a.get('title', '')}. {a.get('summary', '')[:400]}" for a in candidates]
        + [f"{e['keywords']}. {e['description']}" for e in entries]
    )
    nearest, best = {}, [0.0] * len(entries)
    for number, article in enumerate(candidates, start=1):
        if vectors:
            scores = [_cosine(vectors[number - 1], v) for v in vectors[len(candidates):]]
        else:
            scores = [_lexical(article, e) for e in entries]
        ranked = sorted(range(len(entries)), key=lambda i: scores[i], reverse=True)
        nearest[number] = [entries[i]["event_id"] for i in ranked[:3] if scores[i] > 0]
        best = [max(old, new) for old, new in zip(best, scores)]

    if len(entries) > MAX_INDEX_ENTRIES:
        recent = list(range(50))
        similar = sorted(range(50, len(entries)), key=lambda i: best[i], reverse=True)
        entries = [entries[i] for i in recent + similar[:MAX_INDEX_ENTRIES - 50]]
    return entries, nearest

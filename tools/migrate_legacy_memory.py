"""One-time, non-destructive migration from the v1 JSON files."""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PROJECT, "news_bot"))

from event_store import event_id_for, canonicalize_url


OLD_CATEGORY_TO_DOMAIN = {
    "ذكاء اصطناعي": "artificial_intelligence",
    "أمن سيبراني": "cybersecurity",
    "برمجيات": "software",
    "أجهزة وعتاد": "hardware",
    "أنظمة تشغيل": "operating_systems",
    "تطوير وبرمجة": "software",
    "سحابة ومراكز بيانات": "cloud_infrastructure",
    "أعمال وتقنية": "business_technology",
    "خصوصية وبيانات": "privacy_data",
    "أخرى": "other",
}
OLD_RELIABILITY = {"🟢": "corroborated", "🟡": "moderate", "🟠": "weak", "🔴": "unverified"}


def _read_json(path, fallback):
    if not os.path.exists(path):
        return fallback
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _legacy_event(item):
    url = canonicalize_url(item.get("link"))
    if not url:
        return None
    classification = item.get("classification") or item
    company = classification.get("company_name")
    product = classification.get("product_name")
    domain = OLD_CATEGORY_TO_DOMAIN.get(classification.get("news_type"), "other")
    published_at = item.get("posted_at") or item.get("month") or "unknown"
    event_id = event_id_for(url, item.get("title", ""))
    message_id = item.get("telegram_message_id")
    message_url = item.get("telegram_message_url")
    publication = {
        "channel": item.get("type", "legacy"),
        "state": "legacy_recorded",
        "telegram_message_id": message_id,
        "telegram_message_url": message_url,
        "published_at": published_at,
        "kind": "legacy_import",
    }
    return {
        "event_id": event_id,
        "schema_version": 1,
        "legacy_import": True,
        "canonical_title": item.get("title", ""),
        "summary": item.get("summary", ""),
        "domain": domain,
        "event_type": "other",
        "affected_assets": [],
        "attack_vectors": [],
        "event_status": "unknown",
        "event_date": "unknown",
        "organizations": (
            [{"name": company, "role": "affected"}]
            if company and company != "غير محدد" else []
        ),
        "products": [product] if product and product != "غير محدد" else [],
        "reliability": OLD_RELIABILITY.get(item.get("reliability_level"), "unknown"),
        "first_seen_at": published_at,
        "last_seen_at": published_at,
        "last_development_at": published_at,
        "timeline": [],
        "articles": [{
            "url": url,
            "title": item.get("title", ""),
            "source_name": item.get("source_name", ""),
            "published_at": published_at,
            "article_role": "initial_report",
        }],
        "publications": [publication],
        "legacy_topic_key": item.get("topic_key", ""),
    }


def migrate(source_root, destination, force=False):
    source_news_bot = os.path.join(source_root, "news_bot")
    active_history = _read_json(os.path.join(source_news_bot, "posted_history.json"), [])
    root_history = _read_json(os.path.join(source_root, "posted_history.json"), [])
    rejected = _read_json(os.path.join(source_news_bot, "rejected_news.json"), [])
    if not all(isinstance(value, list) for value in (active_history, root_history, rejected)):
        raise ValueError("Legacy history and rejection files must contain JSON arrays.")

    os.makedirs(destination, exist_ok=True)
    event_path = os.path.join(destination, "events.json")
    if os.path.exists(event_path) and not force:
        raise RuntimeError("events.json already exists; refusing to overwrite without --force.")

    events = {}
    skipped = []
    legacy_urls = []
    imported = 0

    for item in active_history if isinstance(active_history, list) else []:
        if not isinstance(item, dict):
            continue
        if item.get("status", "published") != "published" or item.get("type") not in {"daily", "leak"}:
            skipped.append(item)
            continue
        event = _legacy_event(item)
        if event:
            events[event["event_id"]] = event
            imported += 1

    for item in root_history if isinstance(root_history, list) else []:
        if isinstance(item, str):
            if item.startswith(("http://", "https://")):
                legacy_urls.append(canonicalize_url(item))
            continue
        if not isinstance(item, dict):
            continue
        event = _legacy_event(item)
        if event:
            if event["event_id"] not in events:
                events[event["event_id"]] = event
                imported += 1
            else:
                legacy_urls.append(event["articles"][0]["url"])

    payload = {
        "schema_version": 1,
        "events": events,
        "legacy_article_urls": sorted(set(legacy_urls)),
        "weekly_digests": {},
    }
    with open(event_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)

    with open(os.path.join(destination, "legacy_skipped_candidates.json"), "w", encoding="utf-8") as handle:
        json.dump(skipped, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(destination, "legacy_rejections.json"), "w", encoding="utf-8") as handle:
        json.dump(rejected, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(destination, "legacy_posted_history_news_bot.json"), "w", encoding="utf-8") as handle:
        json.dump(active_history, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(destination, "legacy_posted_history_root.json"), "w", encoding="utf-8") as handle:
        json.dump(root_history, handle, ensure_ascii=False, indent=2)

    return {"imported_published_events": imported, "skipped_candidates_archived": len(skipped),
            "legacy_exact_urls": len(set(legacy_urls)), "rejections_archived": len(rejected)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source_root", help="Path to the extracted v1 repository root.")
    parser.add_argument("--destination", default=os.path.join(PROJECT, "memory"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(args.source_root, args.destination, args.force), ensure_ascii=False, indent=2))

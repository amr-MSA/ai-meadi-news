"""Idempotent weekly digest with the same two-phase delivery protocol."""

import argparse
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from google import genai

from app import _acquire_lock, _release_lock
from api_keys import with_backup_key
from config import EVENTS_FILE, GEMINI_MODEL, TELEGRAM_CHAT_ID
from event_store import EventStore
from telegram import TelegramDeliveryError, send_message, markdown_to_telegram_html


SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "A concise Arabic weekly technology news digest.",
        }
    },
    "required": ["summary"],
}


def current_period_key():
    # The Monday run reports the seven days that just ended.
    iso = (datetime.now(timezone.utc) - timedelta(days=7)).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def collect_weekly_events(store, days=7):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    items = []
    for event in store.all_events():
        recent_publications = [
            publication for publication in event.get("publications", [])
            if publication.get("state") == "published"
            and (_parse_time(publication.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= cutoff
        ]
        if not recent_publications:
            continue
        published_urls = {
            publication.get("source_url")
            for publication in recent_publications
            if publication.get("source_url")
        }
        recent_facts = [
            fact for fact in event.get("timeline", [])
            if fact.get("source_url") in published_urls
            and (_parse_time(fact.get("recorded_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= cutoff
        ]
        latest_publication = max(
            recent_publications,
            key=lambda publication: _parse_time(publication.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc),
        )
        items.append({
            "title": event.get("canonical_title", ""),
            "summary": latest_publication.get("summary") or event.get("summary", ""),
            "domain": event.get("domain", "other"),
            "event_type": event.get("event_type", "other"),
            "status": latest_publication.get("event_status") or event.get("event_status", "unknown"),
            "new_facts_this_week": [fact.get("text", "") for fact in recent_facts],
            "publication_count": len(recent_publications),
        })
    return items


def generate_weekly_summary(items):
    if not items:
        return None
    if not GEMINI_MODEL.startswith("gemini-"):
        raise RuntimeError("Only Gemini model IDs are allowed.")

    prompt = (
        "اكتب ملخصًا أسبوعيًا عربيًا لأهم الأحداث التقنية المنشورة في البيانات. "
        "اجمع التحديثات تحت الحدث الأصلي ولا تكرر الحدث نفسه. "
        "اعتمد على البيانات فقط، ولا تضف أخبارًا أو أرقامًا أو استنتاجات غير موجودة. "
        "استخدم Markdown منضبطًا: عناوين قصيرة، عريض للمهم، اقتباس فقط عند وجود نص منقول، وقوائم عند الحاجة. "
        "ابدأ بأبرز الاتجاهات، ثم الأحداث والتطورات المترابطة، واختم بما يستحق المتابعة. "
        "لا تستخدم تنويهات دفاعية أو مقدمات تسويقية. لا تتجاوز 3200 حرف. "
        "JSON contract: أعد كائنًا بجذر واحد يحتوي المفتاح summary فقط، وقيمته نص. "
        "لا تضف أو تحذف أو تعيد تسمية أي مفتاح.\n\n"
        + json.dumps(items[:15], ensure_ascii=False, indent=2)
    )
    def call(api_key):
        client = genai.Client(api_key=api_key)
        return client.interactions.create(
            model=GEMINI_MODEL,
            input=prompt,
            store=False,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": SUMMARY_SCHEMA,
            },
            generation_config={"temperature": 0.2, "thinking_level": "low", "max_output_tokens": 4096},
        )

    response = with_backup_key(call)
    if getattr(response, "status", "completed") != "completed":
        raise RuntimeError(f"Gemini weekly digest did not complete: {getattr(response, 'status', 'unknown')}")
    payload = json.loads((response.output_text or "").strip())
    if not isinstance(payload, dict) or set(payload) != {"summary"}:
        raise ValueError("Weekly summary JSON contract mismatch.")
    summary = str(payload["summary"]).strip()[:3400]
    return summary or None


def _prepare(store, period_key, run_id):
    existing = store.pending_weekly_digest(period_key, run_id)
    if existing:
        print("Weekly digest is already reserved for this run.")
        return True

    recovered = store.recover_foreign_weekly_pending(run_id)
    if recovered:
        print(f"Marked {recovered} old weekly digest reservation(s) as delivery_unknown.")

    if period_key in store.data.get("weekly_digests", {}):
        print(f"Weekly digest {period_key} already has a delivery record; no duplicate will be sent.")
        return False

    items = collect_weekly_events(store)
    if not items:
        print("No published event activity to summarize.")
        return False
    summary = generate_weekly_summary(items)
    if not summary:
        return False

    text = "<b>🗞️ التقرير الأسبوعي | EngLimitless</b>\n<i>أبرز أحداث التقنية خلال الأيام السبعة الماضية</i>\n\n" + markdown_to_telegram_html(summary)
    if not store.reserve_weekly_digest(period_key, text, run_id):
        return False
    print(f"Reserved weekly digest {period_key}.")
    return True


def _deliver(store, period_key, run_id):
    digest = store.pending_weekly_digest(period_key, run_id)
    if digest is None:
        print("No reserved weekly digest for this run.")
        return False
    try:
        receipt = send_message(TELEGRAM_CHAT_ID, digest["delivery_text"])
    except TelegramDeliveryError as exc:
        store.fail_weekly_digest(period_key, run_id, ambiguous=exc.ambiguous)
        print(f"Weekly Telegram delivery failed safely: {exc}")
        return False
    store.complete_weekly_digest(
        period_key, run_id,
        telegram_message_id=receipt["message_id"],
        telegram_message_url=receipt["message_url"],
    )
    print(f"Weekly digest {period_key} published.")
    return True


def run(phase="both", run_id=None):
    if phase not in {"prepare", "deliver", "both"}:
        raise ValueError("phase must be prepare, deliver, or both")
    if not TELEGRAM_CHAT_ID:
        print("Telegram destination is not configured.")
        return False
    run_id = str(run_id or os.environ.get("AUTOMATION_RUN_ID") or uuid.uuid4().hex)
    period_key = current_period_key()

    if not _acquire_lock():
        print("Another local run is active; stopping safely.")
        return False
    try:
        store = EventStore(EVENTS_FILE)
        result = False
        if phase in {"prepare", "both"}:
            result = _prepare(store, period_key, run_id) or result
        if phase in {"deliver", "both"}:
            result = _deliver(store, period_key, run_id) or result
        return result
    finally:
        _release_lock()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--deliver", action="store_true")
    args = parser.parse_args()
    phase = "prepare" if args.prepare else "deliver" if args.deliver else "both"
    run(phase=phase)

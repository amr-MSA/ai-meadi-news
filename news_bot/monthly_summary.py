"""Idempotent monthly digest with the same two-phase delivery protocol."""

import argparse
import json
import os
import uuid
from datetime import datetime, timedelta, timezone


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
            "description": "A concise Arabic monthly technology report.",
        }
    },
    "required": ["summary"],
}


def current_period_key():
    now = datetime.now(timezone.utc)
    year, month = now.year, now.month - 1
    if month == 0:
        year, month = year - 1, 12
    return f"{year}-{month:02d}"


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def collect_monthly_events(store, period_key):
    year, month = (int(part) for part in period_key.split("-"))
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    if month == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month + 1, 1, tzinfo=timezone.utc)
    items = []
    for event in store.all_events():
        publications = [
            publication for publication in event.get("publications", [])
            if publication.get("state") == "published"
            and start <= (_parse_time(publication.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc)) < end
        ]
        if not publications:
            continue
        urls = {item.get("source_url") for item in publications if item.get("source_url")}
        facts = [fact.get("text", "") for fact in event.get("timeline", [])
                 if fact.get("source_url") in urls and start <= (_parse_time(fact.get("recorded_at")) or datetime.min.replace(tzinfo=timezone.utc)) < end]
        latest = max(publications, key=lambda item: _parse_time(item.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc))
        items.append({
            "title": event.get("canonical_title", ""),
            "summary": latest.get("summary") or event.get("summary", ""),
            "domain": event.get("domain", "other"),
            "event_type": event.get("event_type", "other"),
            "status": latest.get("event_status") or event.get("event_status", "unknown"),
            "new_facts_this_month": facts,
            "publication_count": len(publications),
        })
    return items


def generate_monthly_summary(items, period_key):
    if not items:
        return None
    if not GEMINI_MODEL.startswith("gemini-"):
        raise RuntimeError("Only Gemini model IDs are allowed.")

    prompt = (
        f"اكتب تقريرًا شهريًا عربيًا عن أحداث التقنية خلال {period_key}. "
        "لا تكتفِ بتجميع الأخبار؛ استخلص الاتجاهات من الوقائع المتاحة، واربط التغطيات المتعددة بالحدث الواحد. "
        "اعتمد على البيانات فقط، ولا تضف أخبارًا أو أرقامًا أو استنتاجات غير مدعومة. "
        "استخدم Markdown منضبطًا: عناوين فرعية، عريض للمهم، اقتباس فقط عند وجود نص منقول، وقوائم عند الحاجة. "
        "غطِّ أبرز الاتجاهات، المجالات الأكثر نشاطًا، القضايا المستمرة والمنتهية، وأهم ما يستحق المتابعة. "
        "لا تستخدم تنويهات دفاعية أو مقدمات تسويقية. لا تتجاوز 3200 حرف. "
        "JSON contract: أعد كائنًا بجذر واحد يحتوي المفتاح summary فقط، وقيمته نص. "
        "لا تضف أو تحذف أو تعيد تسمية أي مفتاح.\n\n"
        + json.dumps(items[:40], ensure_ascii=False, indent=2)
    )
    from google import genai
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
            generation_config={"temperature": 0.2, "thinking_level": "low", "max_output_tokens": 8192},
        )

    response = with_backup_key(call)
    if getattr(response, "status", "completed") != "completed":
        raise RuntimeError(f"Gemini monthly digest did not complete: {getattr(response, 'status', 'unknown')}")
    payload = json.loads((response.output_text or "").strip())
    if not isinstance(payload, dict) or set(payload) != {"summary"}:
        raise ValueError("Monthly summary JSON contract mismatch.")
    summary = str(payload["summary"]).strip()[:3200]
    return summary or None


def _prepare(store, period_key, run_id):
    existing = store.pending_monthly_digest(period_key, run_id)
    if existing:
        print("Monthly digest is already reserved for this run.")
        return True

    recovered = store.recover_foreign_monthly_pending(run_id)
    if recovered:
        print(f"Marked {recovered} old monthly digest reservation(s) as delivery_unknown.")

    if period_key in store.data.get("monthly_digests", {}):
        print(f"Monthly digest {period_key} already has a delivery record; no duplicate will be sent.")
        return False

    items = collect_monthly_events(store, period_key)
    if not items:
        print("No published event activity to summarize.")
        return False
    summary = generate_monthly_summary(items, period_key)
    if not summary:
        return False

    text = f"<b>📊 التقرير الشهري | EngLimitless</b>\n<i>حصاد أحداث التقنية خلال {period_key}</i>\n\n" + markdown_to_telegram_html(summary)
    if not store.reserve_monthly_digest(period_key, text, run_id):
        return False
    print(f"Reserved monthly digest {period_key}.")
    return True


def _deliver(store, period_key, run_id):
    digest = store.pending_monthly_digest(period_key, run_id)
    if digest is None:
        print("No reserved monthly digest for this run.")
        return False
    try:
        receipt = send_message(TELEGRAM_CHAT_ID, digest["delivery_text"])
    except TelegramDeliveryError as exc:
        store.fail_monthly_digest(period_key, run_id, ambiguous=exc.ambiguous)
        print(f"Monthly Telegram delivery failed safely: {exc}")
        return False
    store.complete_monthly_digest(
        period_key, run_id,
        telegram_message_id=receipt["message_id"],
        telegram_message_url=receipt["message_url"],
    )
    print(f"Monthly digest {period_key} published.")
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

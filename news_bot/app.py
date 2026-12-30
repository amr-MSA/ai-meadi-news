"""Two-phase shared execution path for daily news and leak monitoring."""

import os
import time
import uuid

from config import (
    CHANNEL_CONTEXT_FILE, DAILY_SOURCES, EVENTS_FILE, LEAK_SOURCES, LEAK_TELEGRAM_CHAT_ID,
    MAX_DAILY_CANDIDATES, MAX_ITEMS_PER_LEAK_SOURCE, MAX_LEAK_CANDIDATES,
    MEMORY_DIR, TELEGRAM_CHAT_ID,
)
from editorial import build_post
from event_store import EventStore
from fetcher import fetch_candidates
from pipeline import analyze_and_choose, fail_choice, reserve_choice
from reviewed import ReviewedLog
from telegram import TelegramDeliveryError, send_message, send_photo
from image_generator import generate_editorial_image
from config import DAILY_IMAGE_LIMIT


LOCK_FILE = os.path.join(MEMORY_DIR, ".run.lock")


def _acquire_lock():
    os.makedirs(MEMORY_DIR, exist_ok=True)
    try:
        descriptor = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(str(time.time()))
        return True
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(LOCK_FILE) > 20 * 60:
                os.remove(LOCK_FILE)
                return _acquire_lock()
        except FileNotFoundError:
            return _acquire_lock()
        return False


def _release_lock():
    try:
        os.remove(LOCK_FILE)
    except FileNotFoundError:
        pass


def _prepare(channel, store, run_id):
    existing = store.pending_publications(run_id, channel)
    if existing:
        print(f"Found {len(existing)} already-reserved {channel} delivery item(s) for this run.")
        return True

    recovered = store.recover_foreign_pending(run_id)
    if recovered:
        print(f"Marked {recovered} pending delivery item(s) from older runs as delivery_unknown.")

    if channel == "daily":
        candidates = fetch_candidates(DAILY_SOURCES, MAX_DAILY_CANDIDATES)
    else:
        candidates = fetch_candidates(
            LEAK_SOURCES, MAX_LEAK_CANDIDATES, per_source=MAX_ITEMS_PER_LEAK_SOURCE
        )

    if not candidates:
        print("No recent RSS candidates.")
        return False

    reviewed = ReviewedLog(os.path.join(MEMORY_DIR, "reviewed.json"))
    choice = analyze_and_choose(candidates, store, is_leak=(channel == "leak"), reviewed=reviewed)
    reviewed.save()
    if not choice:
        print("No candidate passed the event, novelty, and reliability gates.")
        return False

    post = build_post(
        choice["analysis"], choice["article"],
        is_update=(choice["decision"]["action"] == "publish_update"),
        leak=(channel == "leak"),
    )
    event_id, token = reserve_choice(choice, store, channel, run_id, post)
    print(f"Reserved {channel} delivery; event_id={event_id}.")
    return True


def _deliver(channel, store, run_id):
    pending = store.pending_publications(run_id, channel)
    if not pending:
        print(f"No reserved {channel} delivery for this run.")
        return False

    chat_id = TELEGRAM_CHAT_ID if channel == "daily" else LEAK_TELEGRAM_CHAT_ID
    delivered = False
    for item in pending:
        event_id = item["event_id"]
        token = item["publication_token"]
        try:
            receipt = send_message(chat_id, item["delivery_text"])
        except TelegramDeliveryError as exc:
            fail_choice(store, event_id, token, ambiguous=exc.ambiguous)
            print(f"Telegram delivery failed safely: {exc}")
            continue
        except Exception as exc:
            fail_choice(store, event_id, token, ambiguous=True)
            print(f"Unexpected delivery error; reservation retained as unknown: {exc}")
            continue

        has_image = False
        if store.count_images_today() < DAILY_IMAGE_LIMIT:
            try:
                event = store.get(event_id) or {}
                image_bytes = generate_editorial_image(
                    event.get("canonical_title", "خبر تقني"),
                    event.get("summary", ""),
                )
                if image_bytes:
                    try:
                        send_photo(chat_id, image_bytes)
                        has_image = True
                    except TelegramDeliveryError as image_error:
                        print(f"Image delivery skipped; text publication remains successful: {image_error}")
            except Exception as image_error:
                print(f"Image generation skipped; text publication remains successful: {image_error}")

        store.complete_publication(
            event_id, token,
            telegram_message_id=receipt["message_id"],
            telegram_message_url=receipt["message_url"],
            has_image=has_image,
        )
        print(
            f"Published to {channel}; event_id={event_id}, "
            f"message_id={receipt['message_id']}."
        )
        delivered = True
    return delivered


def run(channel, phase="both", run_id=None):
    if channel not in {"daily", "leak"}:
        raise ValueError("channel must be daily or leak")
    if phase not in {"prepare", "deliver", "both"}:
        raise ValueError("phase must be prepare, deliver, or both")
    run_id = str(run_id or os.environ.get("AUTOMATION_RUN_ID") or uuid.uuid4().hex)

    if phase in {"prepare", "both"} and not (TELEGRAM_CHAT_ID if channel == "daily" else LEAK_TELEGRAM_CHAT_ID):
        print("Telegram destination is not configured; stopping safely.")
        return False
    if not _acquire_lock():
        print("Another local run is active; stopping safely.")
        return False

    store = None
    try:
        store = EventStore(EVENTS_FILE)
        result = False
        if phase in {"prepare", "both"}:
            result = _prepare(channel, store, run_id) or result
        if phase in {"deliver", "both"}:
            result = _deliver(channel, store, run_id) or result
        return result
    finally:
        if store is not None:
            try:
                store.write_channel_context(CHANNEL_CONTEXT_FILE)
            except Exception as exc:
                print(f"Channel context refresh failed safely: {exc}")
        _release_lock()

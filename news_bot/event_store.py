"""Atomic JSON event memory. Published event records are never pruned by age."""

import hashlib
import copy
import json
import os
import tempfile
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

STORE_VERSION = 1
TRACKING_PREFIXES = ("utm_",)
TRACKING_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid"}


class StoreCorruptionError(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def canonicalize_url(url):
    value = str(url or "").strip()
    if not value.startswith(("http://", "https://")):
        return value
    parts = urlsplit(value)
    query = [
        (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_KEYS
        and not any(key.lower().startswith(prefix) for prefix in TRACKING_PREFIXES)
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def article_id(url):
    return hashlib.sha256(canonicalize_url(url).encode("utf-8")).hexdigest()[:24]


def event_id_for(url, title):
    seed = canonicalize_url(url) or str(title or "").strip().casefold()
    return "evt_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _atomic_json_write(path, payload):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".event-store.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


class EventStore:
    def __init__(self, path):
        self.path = path
        self.data = self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return {"schema_version": STORE_VERSION, "events": {}, "legacy_article_urls": [], "weekly_digests": {}, "monthly_digests": {}}
        try:
            with open(self.path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise StoreCorruptionError(
                f"Event memory is unreadable; refusing to start with an empty memory: {exc}"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != STORE_VERSION
            or not isinstance(payload.get("events"), dict)
            or not isinstance(payload.get("legacy_article_urls", []), list)
            or not isinstance(payload.get("weekly_digests", {}), dict)
            or not isinstance(payload.get("monthly_digests", {}), dict)
        ):
            raise StoreCorruptionError("Event memory has an unsupported or invalid structure.")
        payload.setdefault("legacy_article_urls", [])
        payload.setdefault("weekly_digests", {})
        payload.setdefault("monthly_digests", {})
        if any(not isinstance(url, str) for url in payload["legacy_article_urls"]):
            raise StoreCorruptionError("legacy_article_urls must contain strings.")
        for event_id, event in payload["events"].items():
            if (
                not isinstance(event_id, str)
                or not isinstance(event, dict)
                or event.get("event_id") != event_id
                or not isinstance(event.get("canonical_title"), str)
                or not isinstance(event.get("articles"), list)
                or not isinstance(event.get("timeline"), list)
                or not isinstance(event.get("publications"), list)
            ):
                raise StoreCorruptionError(f"Invalid event record: {event_id!r}")
        return payload

    def save(self):
        _atomic_json_write(self.path, self.data)

    def build_channel_context(self):
        """Build a compact editorial projection; events.json remains authoritative."""
        published_events = []
        for event in self.all_events():
            # Legacy events without a Gemini-authored context description are
            # intentionally excluded from the new channel context projection.
            if not str(event.get("channel_context_summary") or "").strip():
                continue
            articles = event.get("articles", [])
            titles = [
                str(item.get("title", "")).strip()
                for item in articles
                if str(item.get("title", "")).strip()
            ]
            timeline = event.get("timeline", [])
            timeline_summary = [
                str(item.get("text", "")).strip()
                for item in timeline[-5:]
                if str(item.get("text", "")).strip()
            ]
            organization_names = []
            for item in event.get("organizations", []):
                name = str(item.get("name", "")).strip() if isinstance(item, dict) else str(item).strip()
                if name and name.casefold() not in {value.casefold() for value in organization_names}:
                    organization_names.append(name)
            products = []
            for value in event.get("products", []):
                name = str(value).strip()
                if name and name.casefold() not in {item.casefold() for item in products}:
                    products.append(name)
            aliases = []
            for value in [event.get("canonical_title", ""), *titles]:
                value = str(value).strip()
                if value and value.casefold() not in {item.casefold() for item in aliases}:
                    aliases.append(value)
            published_at = [
                item.get("published_at") for item in event.get("publications", [])
                if item.get("state") == "published" and item.get("published_at")
            ]
            description = str(event.get("channel_context_summary") or "").strip()
            published_events.append({
                "event_id": event["event_id"],
                "canonical_title": event.get("canonical_title", ""),
                "description": description,
                "domain": event.get("domain", "other"),
                "event_type": event.get("event_type", "other"),
                "status": event.get("event_status", "unknown"),
                "event_date": event.get("event_date", "unknown"),
                "organizations": organization_names[:8],
                "products": products[:8],
                "aliases": aliases[:8],
                "timeline_summary": timeline_summary,
                "last_update": timeline_summary[-1] if timeline_summary else "",
                "last_update_date": timeline[-1].get("occurred_at", "unknown") if timeline else "unknown",
                "published_article_titles": titles[-8:],
                "last_published_at": max(published_at, default=None),
                "update_count": max(0, len(timeline) - 1),
            })
        return {
            "context_version": 1,
            "generated_at": utc_now(),
            "channel_rules": {
                "language": "Arabic",
                "style": "factual_technical",
                "avoid_reposts": True,
                "avoid_old_case_openings": True,
            },
            "published_events": published_events,
        }

    def write_channel_context(self, path):
        context = self.build_channel_context()
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as handle:
                    previous = json.load(handle)
                comparable_context = dict(context)
                comparable_previous = dict(previous)
                comparable_context.pop("generated_at", None)
                comparable_previous.pop("generated_at", None)
                if comparable_context == comparable_previous:
                    return False
            except (OSError, json.JSONDecodeError, TypeError):
                pass
        _atomic_json_write(path, context)
        return True

    def all_events(self):
        return list(self.data["events"].values())

    def get(self, event_id):
        return self.data["events"].get(event_id)

    def find_by_article_url(self, url):
        target = canonicalize_url(url)
        for event in self.data["events"].values():
            for article in event.get("articles", []):
                if canonicalize_url(article.get("url")) == target:
                    return event
        return None

    def is_seen_url(self, url):
        target = canonicalize_url(url)
        if not target:
            return False
        if target in {canonicalize_url(value) for value in self.data.get("legacy_article_urls", [])}:
            return True
        return self.find_by_article_url(target) is not None

    def create_event(self, analysis, article, channel, telegram_message_id=None, telegram_message_url=None,
                     publication_state="published", publication_token=None, run_id=None, delivery_text=""):
        url = canonicalize_url(article.get("link"))
        if self.is_seen_url(url):
            raise ValueError("Article URL already exists in event memory or legacy archive.")
        event_id = event_id_for(url, analysis.get("title"))
        if event_id in self.data["events"]:
            raise ValueError("Generated event_id already exists.")
        now = utc_now()
        event = {
            "event_id": event_id,
            "schema_version": STORE_VERSION,
            "canonical_title": analysis["title"],
            "summary": analysis["summary"],
            "channel_context_summary": analysis["channel_context_summary"],
            "domain": analysis["domain"],
            "event_type": analysis["event_type"],
            "affected_assets": list(analysis["affected_assets"]),
            "attack_vectors": list(analysis["attack_vectors"]),
            "event_status": analysis["event_status"],
            "event_date": analysis["event_date"],
            "organizations": list(analysis["organizations"]),
            "products": list(analysis["products"]),
            "reliability": analysis["reliability"],
            "first_seen_at": now,
            "last_seen_at": now,
            "last_development_at": now,
            "timeline": self._fact_records(analysis.get("facts", []), article),
            "articles": [self._article_record(article, analysis)],
            "publications": [{
                "channel": channel,
                "state": publication_state,
                "publication_token": publication_token or article_id(url),
                "source_url": url,
                "summary": analysis["summary"],
                "event_status": analysis["event_status"],
                "run_id": run_id,
                "delivery_text": delivery_text,
                "reserved_at": now if publication_state == "pending" else None,
                "telegram_message_id": telegram_message_id,
                "telegram_message_url": telegram_message_url,
                "published_at": now if publication_state == "published" else None,
                "kind": "initial",
            }],
        }
        self.data["events"][event_id] = event
        self.save()
        return event

    def update_event(self, event_id, analysis, article, channel, telegram_message_id=None, telegram_message_url=None,
                     publication_state="published", publication_token=None, run_id=None, delivery_text=""):
        event = self.get(event_id)
        if event is None:
            raise KeyError(f"Unknown event_id: {event_id}")
        url = canonicalize_url(article.get("link"))
        existing = self.find_by_article_url(url)
        if existing:
            raise ValueError("Article URL already exists in event memory.")

        now = utc_now()
        rollback_snapshot = {
            key: copy.deepcopy(event.get(key))
            for key in (
                "summary", "event_status", "reliability", "affected_assets",
                "attack_vectors", "organizations", "products", "event_date",
                "channel_context_summary", "last_seen_at", "last_development_at",
            )
        }
        known = {self._fact_key(fact.get("text", "")) for fact in event.get("timeline", [])}
        added = []
        for fact in self._fact_records(analysis.get("facts", []), article):
            key = self._fact_key(fact["text"])
            if fact["novelty"] == "new" and key not in known:
                event.setdefault("timeline", []).append(fact)
                known.add(key)
                added.append(fact)

        if not added:
            raise ValueError("Update contains no new timeline facts.")

        event["summary"] = analysis["summary"] or event["summary"]
        event["channel_context_summary"] = analysis["channel_context_summary"] or event.get("channel_context_summary", "")
        event["event_status"] = analysis["event_status"]
        event["reliability"] = analysis["reliability"]
        event["affected_assets"] = sorted(set(event.get("affected_assets", [])) | set(analysis.get("affected_assets", [])))
        event["attack_vectors"] = sorted(set(event.get("attack_vectors", [])) | set(analysis.get("attack_vectors", [])))
        known_orgs = {(str(item.get("name", "")).casefold(), item.get("role")) for item in event.get("organizations", [])}
        for org in analysis.get("organizations", []):
            key = (str(org.get("name", "")).casefold(), org.get("role"))
            if key not in known_orgs:
                event.setdefault("organizations", []).append(org)
                known_orgs.add(key)
        known_products = {str(item).casefold() for item in event.get("products", [])}
        for product in analysis.get("products", []):
            if str(product).casefold() not in known_products:
                event.setdefault("products", []).append(product)
                known_products.add(str(product).casefold())
        if event.get("event_date") == "unknown" and analysis.get("event_date") != "unknown":
            event["event_date"] = analysis["event_date"]
        event["last_seen_at"] = now
        event["last_development_at"] = now
        event.setdefault("articles", []).append(self._article_record(article, analysis))
        event.setdefault("publications", []).append({
            "channel": channel,
            "state": publication_state,
            "publication_token": publication_token or article_id(url),
            "source_url": url,
            "summary": analysis["summary"],
            "event_status": analysis["event_status"],
            "run_id": run_id,
            "delivery_text": delivery_text,
            "rollback_snapshot": rollback_snapshot if publication_state == "pending" else None,
            "reserved_at": now if publication_state == "pending" else None,
            "telegram_message_id": telegram_message_id,
            "telegram_message_url": telegram_message_url,
            "published_at": now if publication_state == "published" else None,
            "kind": analysis["decision"],
        })
        self.save()
        return event


    def complete_publication(self, event_id, publication_token, telegram_message_id=None, telegram_message_url=None, has_image=False):
        event = self.get(event_id)
        if event is None:
            raise KeyError(f"Unknown event_id: {event_id}")
        for publication in event.get("publications", []):
            if publication.get("publication_token") == publication_token:
                publication["state"] = "published"
                publication["telegram_message_id"] = telegram_message_id
                publication["telegram_message_url"] = telegram_message_url
                publication["published_at"] = utc_now()
                publication["reserved_at"] = None
                publication["run_id"] = None
                publication["delivery_text"] = ""
                publication["has_image"] = bool(has_image)
                publication["image_date"] = datetime.now(timezone.utc).date().isoformat() if has_image else None
                publication.pop("rollback_snapshot", None)
                self.save()
                return event
        raise KeyError("Pending publication token was not found.")

    def fail_publication(self, event_id, publication_token, ambiguous=False):
        event = self.get(event_id)
        if event is None:
            return
        publication = next((
            item for item in event.get("publications", [])
            if item.get("publication_token") == publication_token
        ), None)
        if publication is None:
            return
        if ambiguous:
            publication["state"] = "delivery_unknown"
            publication["reserved_at"] = None
            publication["run_id"] = None
            publication["delivery_text"] = ""
            publication.pop("rollback_snapshot", None)
            self.save()
            return

        if publication.get("kind") == "initial":
            del self.data["events"][event_id]
            self.save()
            return

        source_url = publication.get("source_url")
        event["articles"] = [
            item for item in event.get("articles", [])
            if canonicalize_url(item.get("url")) != source_url
        ]
        event["timeline"] = [
            fact for fact in event.get("timeline", [])
            if fact.get("source_url") != source_url
        ]
        event["publications"] = [
            item for item in event.get("publications", [])
            if item.get("publication_token") != publication_token
        ]
        snapshot = publication.get("rollback_snapshot") or {}
        for key, value in snapshot.items():
            event[key] = value
        self.save()


    def count_images_today(self, day=None):
        target = day or datetime.now(timezone.utc).date().isoformat()
        return sum(
            1
            for event in self.data["events"].values()
            for publication in event.get("publications", [])
            if publication.get("state") == "published"
            and publication.get("has_image") is True
            and publication.get("image_date") == target
        )

    def pending_publications(self, run_id, channel):
        pending = []
        for event in self.data["events"].values():
            for publication in event.get("publications", []):
                if (
                    publication.get("state") == "pending"
                    and publication.get("run_id") == run_id
                    and publication.get("channel") == channel
                ):
                    pending.append({
                        "event_id": event["event_id"],
                        "publication_token": publication.get("publication_token"),
                        "delivery_text": publication.get("delivery_text", ""),
                    })
        return pending

    def recover_foreign_pending(self, current_run_id):
        recovered = 0
        for event in self.data["events"].values():
            for publication in event.get("publications", []):
                if publication.get("state") == "pending" and publication.get("run_id") != current_run_id:
                    publication["state"] = "delivery_unknown"
                    publication["reserved_at"] = None
                    publication["run_id"] = None
                    publication["delivery_text"] = ""
                    publication.pop("rollback_snapshot", None)
                    recovered += 1
        if recovered:
            self.save()
        return recovered

    def recover_stale_pending(self, max_age_minutes=30):
        from datetime import timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
        recovered = 0
        for event in self.data["events"].values():
            for publication in event.get("publications", []):
                if publication.get("state") != "pending":
                    continue
                reserved = publication.get("reserved_at")
                try:
                    parsed = datetime.fromisoformat(str(reserved).replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    parsed = cutoff - timedelta(seconds=1)
                if parsed < cutoff:
                    publication["state"] = "delivery_unknown"
                    publication["reserved_at"] = None
                    publication["run_id"] = None
                    publication["delivery_text"] = ""
                    publication.pop("rollback_snapshot", None)
                    recovered += 1
        if recovered:
            self.save()
        return recovered


    def reserve_weekly_digest(self, period_key, delivery_text, run_id):
        if period_key in self.data.setdefault("weekly_digests", {}):
            return False
        self.data["weekly_digests"][period_key] = {
            "state": "pending",
            "run_id": run_id,
            "delivery_text": delivery_text,
            "reserved_at": utc_now(),
            "published_at": None,
            "telegram_message_id": None,
            "telegram_message_url": None,
        }
        self.save()
        return True

    def pending_weekly_digest(self, period_key, run_id):
        digest = self.data.setdefault("weekly_digests", {}).get(period_key)
        if digest and digest.get("state") == "pending" and digest.get("run_id") == run_id:
            return dict(digest)
        return None

    def recover_foreign_weekly_pending(self, current_run_id):
        recovered = 0
        for digest in self.data.setdefault("weekly_digests", {}).values():
            if digest.get("state") == "pending" and digest.get("run_id") != current_run_id:
                digest["state"] = "delivery_unknown"
                digest["run_id"] = None
                digest["delivery_text"] = ""
                digest["reserved_at"] = None
                recovered += 1
        if recovered:
            self.save()
        return recovered

    def complete_weekly_digest(self, period_key, run_id, telegram_message_id=None, telegram_message_url=None):
        digest = self.pending_weekly_digest(period_key, run_id)
        if digest is None:
            raise KeyError("Pending weekly digest was not found for this run.")
        stored = self.data["weekly_digests"][period_key]
        stored["state"] = "published"
        stored["run_id"] = None
        stored["delivery_text"] = ""
        stored["reserved_at"] = None
        stored["published_at"] = utc_now()
        stored["telegram_message_id"] = telegram_message_id
        stored["telegram_message_url"] = telegram_message_url
        self.save()
        return stored

    def fail_weekly_digest(self, period_key, run_id, ambiguous=False):
        digest = self.pending_weekly_digest(period_key, run_id)
        if digest is None:
            return
        if ambiguous:
            digest = self.data["weekly_digests"][period_key]
            digest["state"] = "delivery_unknown"
            digest["run_id"] = None
            digest["delivery_text"] = ""
            digest["reserved_at"] = None
        else:
            del self.data["weekly_digests"][period_key]
        self.save()

    @staticmethod
    def _fact_key(text):
        return " ".join(str(text or "").casefold().split())

    @staticmethod
    def _fact_records(facts, article):
        now = utc_now()
        records = []
        for fact in facts:
            if not isinstance(fact, dict) or not str(fact.get("text", "")).strip():
                continue
            records.append({
                "text": fact["text"].strip(),
                "occurred_at": fact.get("occurred_at", "unknown"),
                "fact_type": fact["fact_type"],
                "novelty": fact["novelty"],
                "source_url": canonicalize_url(article.get("link")),
                "source_name": article.get("source_name", ""),
                "recorded_at": now,
            })
        return records

    @staticmethod
    def _article_record(article, analysis):
        return {
            "url": canonicalize_url(article.get("link")),
            "title": article.get("title", ""),
            "source_name": article.get("source_name", ""),
            "published_at": article.get("published_at", ""),
            "article_role": analysis["article_role"],
        }

    def reserve_monthly_digest(self, period_key, delivery_text, run_id):
        if period_key in self.data.setdefault("monthly_digests", {}):
            return False
        self.data["monthly_digests"][period_key] = {
            "state": "pending", "run_id": run_id, "delivery_text": delivery_text,
            "reserved_at": utc_now(), "published_at": None,
            "telegram_message_id": None, "telegram_message_url": None,
        }
        self.save()
        return True

    def pending_monthly_digest(self, period_key, run_id):
        digest = self.data.setdefault("monthly_digests", {}).get(period_key)
        if digest and digest.get("state") == "pending" and digest.get("run_id") == run_id:
            return dict(digest)
        return None

    def recover_foreign_monthly_pending(self, current_run_id):
        recovered = 0
        for digest in self.data.setdefault("monthly_digests", {}).values():
            if digest.get("state") == "pending" and digest.get("run_id") != current_run_id:
                digest.update({"state": "delivery_unknown", "run_id": None, "delivery_text": "", "reserved_at": None})
                recovered += 1
        if recovered:
            self.save()
        return recovered

    def complete_monthly_digest(self, period_key, run_id, telegram_message_id=None, telegram_message_url=None):
        digest = self.pending_monthly_digest(period_key, run_id)
        if digest is None:
            raise KeyError("Pending monthly digest was not found for this run.")
        stored = self.data["monthly_digests"][period_key]
        stored.update({"state": "published", "run_id": None, "delivery_text": "", "reserved_at": None,
                       "published_at": utc_now(), "telegram_message_id": telegram_message_id,
                       "telegram_message_url": telegram_message_url})
        self.save()
        return stored

    def fail_monthly_digest(self, period_key, run_id, ambiguous=False):
        digest = self.pending_monthly_digest(period_key, run_id)
        if digest is None:
            return
        if ambiguous:
            self.data["monthly_digests"][period_key].update({"state": "delivery_unknown", "run_id": None,
                                                              "delivery_text": "", "reserved_at": None})
        else:
            del self.data["monthly_digests"][period_key]
        self.save()

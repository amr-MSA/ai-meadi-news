"""RSS ingestion with separate publication and update timestamps."""

import calendar
from html import unescape
import re
from datetime import datetime, timedelta, timezone

import feedparser
import requests

from config import NEWS_MAX_AGE_DAYS, RSS_REQUEST_TIMEOUT_SECONDS, USER_AGENT
from event_store import canonicalize_url
from event_matcher import normalize, text_similarity


HEADERS = {"User-Agent": USER_AGENT}


def _parsed_datetime(value):
    if not value:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(value), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _clean_summary(value, fallback):
    text = re.sub(r"<[^>]+>", " ", str(value or fallback))
    return re.sub(r"\s+", " ", unescape(text)).strip()[:900]


def _social_post_url(entry):
    candidates = []
    for item in getattr(entry, "links", []) or []:
        href = str(item.get("href", ""))
        if re.match(r"https?://(?:www\.)?(?:x\.com|twitter\.com)/", href, re.I):
            candidates.append(href)
    raw = str(getattr(entry, "summary", "") or "")
    candidates.extend(re.findall(r'https?://(?:www\.)?(?:x\.com|twitter\.com)/[^\s\"\'<>]+', raw, re.I))
    return candidates[0].rstrip(".,)") if candidates else ""


def _entry_date(entry):
    published = _parsed_datetime(getattr(entry, "published_parsed", None))
    updated = _parsed_datetime(getattr(entry, "updated_parsed", None))
    effective = max([item for item in (published, updated) if item], default=None)
    return published, updated, effective


def _fetch_feed(url):
    response = requests.get(url, headers=HEADERS, timeout=RSS_REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    return feedparser.parse(response.content)


def fetch_candidates(sources, max_items, per_source=None):
    cutoff = datetime.now(timezone.utc) - timedelta(days=NEWS_MAX_AGE_DAYS)
    candidates = []
    seen_urls = set()

    for source in sources:
        accepted = 0
        try:
            feed = _fetch_feed(source["url"])
            if getattr(feed, "bozo", False) and not feed.entries:
                raise ValueError("Invalid RSS response.")
            for entry in feed.entries:
                if per_source is not None and accepted >= per_source:
                    break
                title = str(getattr(entry, "title", "")).strip()
                link = canonicalize_url(getattr(entry, "link", ""))
                summary = _clean_summary(getattr(entry, "summary", ""), title)
                published, updated, effective = _entry_date(entry)
                if (
                    not title
                    or not link.startswith(("http://", "https://"))
                    or effective is None
                    # An old article edited today is still old.
                    or (published or effective) < cutoff
                ):
                    continue
                if link in seen_urls:
                    continue
                seen_urls.add(link)
                candidates.append({
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "source_name": source["name"],
                    "x_url": _social_post_url(entry),
                    "published_at": published.isoformat() if published else "unknown",
                    "updated_at": updated.isoformat() if updated else "unknown",
                    "feed_effective_at": effective.isoformat(),
                })
                accepted += 1
        except Exception as exc:
            print(f"RSS source failed ({source['name']}): {exc}")

    unique = []
    for article in candidates:
        normalized_title = normalize(article["title"])
        if any(text_similarity(normalized_title, normalize(old["title"])) >= 0.88 for old in unique):
            continue
        unique.append(article)
    unique.sort(key=lambda item: item["feed_effective_at"], reverse=True)
    return unique[:max_items]

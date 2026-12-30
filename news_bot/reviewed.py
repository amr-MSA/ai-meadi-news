"""URLs already judged and rejected, so they do not burn quota every two hours.

This is not event memory: it blocks only the exact URL and expires.
"""

import json
from datetime import datetime, timedelta, timezone

from event_store import _atomic_json_write, article_id

KEEP_DAYS = 30


class ReviewedLog:
    def __init__(self, path):
        self.path = path
        try:
            with open(path, encoding="utf-8") as handle:
                self.items = dict(json.load(handle))
        except (OSError, ValueError, TypeError):
            self.items = {}  # A cache: losing it only costs a repeated review.

    def _key(self, channel, url):
        return f"{channel}:{article_id(url)}"

    def seen(self, channel, url):
        return self._key(channel, url) in self.items

    def add(self, channel, url, reason):
        self.items[self._key(channel, url)] = {
            "date": datetime.now(timezone.utc).date().isoformat(),
            "reason": reason,
        }

    def save(self):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).date().isoformat()
        self.items = {k: v for k, v in self.items.items() if v.get("date", "") >= cutoff}
        _atomic_json_write(self.path, self.items)

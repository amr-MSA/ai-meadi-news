"""Full text of the one chosen article, fetched by code: no Gemini request, no rewriting."""

from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests

from config import USER_AGENT
from event_matcher import normalize

MAX_CHARS = 8000
MAX_BYTES = 2_000_000
MIN_CHARS = 600
# Pages that mix many stories together would contaminate the facts.
AGGREGATORS = ("techmeme.com", "reddit.com", "news.ycombinator.com", "x.com", "twitter.com")
SKIP_TAGS = {"script", "style", "nav", "footer", "aside", "form", "header"}


class _Paragraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip, self.inside, self.parts, self.buffer = 0, False, [], []

    def _flush(self):
        text = " ".join("".join(self.buffer).split())
        if len(text) > 40:
            self.parts.append(text)
        self.buffer, self.inside = [], False

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag == "p":
            self._flush()
            self.inside = True

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag == "p":
            self._flush()

    def handle_data(self, data):
        if self.inside and not self.skip:
            self.buffer.append(data)


def cut_at_sentence(text, limit):
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(mark) for mark in (". ", "! ", "? ", "۔ ", "؟ "))
    return head[:end + 1] if end > limit // 2 else head.rsplit(" ", 1)[0]


def extract(html, title):
    parser = _Paragraphs()
    parser.feed(html)
    parser.close()
    parser._flush()
    text = "\n".join(dict.fromkeys(parser.parts))
    words = set(normalize(title).split())
    # A cookie wall or the wrong page will not mention the headline's words.
    related = len(words & set(normalize(text).split())) >= min(3, len(words))
    return cut_at_sentence(text, MAX_CHARS) if len(text) >= MIN_CHARS and related else ""


def fetch_full_text(article):
    """Return "" on any problem; the RSS summary is then used as before."""
    url = article.get("link", "")
    host = (urlsplit(url).hostname or "").lower()
    if any(host == site or host.endswith("." + site) for site in AGGREGATORS):
        return ""
    try:
        with requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20, stream=True) as response:
            response.raise_for_status()
            if "html" not in response.headers.get("content-type", ""):
                return ""
            body = b""
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            declared = "charset" in response.headers.get("content-type", "").lower()
            encoding = response.encoding if declared and response.encoding else "utf-8"
        return extract(body.decode(encoding, errors="replace"), article.get("title", ""))
    except Exception as exc:
        print(f"Full text unavailable, using RSS summary: {type(exc).__name__}")
        return ""

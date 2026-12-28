"""Runtime configuration for the v2 automation."""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
MEMORY_DIR = os.path.join(PROJECT_DIR, "memory")
EVENTS_FILE = os.path.join(MEMORY_DIR, "events.json")
CHANNEL_CONTEXT_FILE = os.path.join(MEMORY_DIR, "channel_context.json")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
LEAK_TELEGRAM_CHAT_ID = os.environ.get("LEAK_TELEGRAM_CHAT_ID", "").strip() or TELEGRAM_CHAT_ID

NEWS_MAX_AGE_DAYS = 7
RSS_REQUEST_TIMEOUT_SECONDS = 18
MAX_DAILY_CANDIDATES = 15
MAX_LEAK_CANDIDATES = 14
MAX_ITEMS_PER_LEAK_SOURCE = 2

DAILY_SOURCES = [
    {"name": "BleepingComputer", "url": "https://www.bleepingcomputer.com/feed/"},
    {"name": "Hacker News", "url": "https://news.ycombinator.com/rss"},
    {"name": "The Verge", "url": "https://www.theverge.com/rss/index.xml"},
    {"name": "TechCrunch", "url": "https://techcrunch.com/feed/"},
]

LEAK_SOURCES = [
    {"name": "Techmeme", "url": "https://www.techmeme.com/feed.xml"},
    {"name": "Hacker News - leak/breach", "url": "https://hnrss.org/newest?q=leak+OR+breach+OR+source+code"},
    {"name": "r/LocalLLaMA", "url": "https://www.reddit.com/r/LocalLLaMA/.rss"},
    {"name": "r/singularity", "url": "https://www.reddit.com/r/singularity/.rss"},
    {"name": "r/artificial", "url": "https://www.reddit.com/r/artificial/.rss"},
    {"name": "DataBreaches.net", "url": "https://databreaches.net/feed/"},
    {"name": "GitHub Trending", "url": "https://mshibanami.github.io/GitHubTrendingRSS/daily/all.xml"},
]

USER_AGENT = "ai-meadi-news/2.0 (+https://github.com/amr-MSA/ai-meadi-news)"
TELEGRAM_TEXT_LIMIT = 3900

# Cloudflare Account ID is an identifier, not a secret. CFAK stores the API token.
CLOUDFLARE_ACCOUNT_ID = "b4e3f66d0a19f9bb88ad3cf3a57f0277"
CLOUDFLARE_API_TOKEN = os.environ.get("CFAK", "").strip()
DAILY_IMAGE_LIMIT = 2

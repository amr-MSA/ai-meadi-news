"""Primary Gemini key, plus GEMINI2 used only when the first one is out of quota."""

import os


def gemini_keys():
    values = (os.environ.get("GEMINI_API_KEY", ""), os.environ.get("GEMINI2", ""))
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def is_quota_error(exc):
    text = str(exc).lower()
    return "429" in text or "resource_exhausted" in text or "rate limit" in text


def with_backup_key(call):
    """Run call(api_key); move to the next key only on a quota error."""
    keys = gemini_keys()
    if not keys:
        raise RuntimeError("GEMINI_API_KEY is not configured.")
    for number, key in enumerate(keys):
        try:
            return call(key)
        except Exception as exc:
            if number == len(keys) - 1 or not is_quota_error(exc):
                raise
            print("Gemini quota reached on the first key; trying GEMINI2.")

"""Telegram delivery with safe HTML formatting and optional generated images."""

import html
import re
import requests

from config import TELEGRAM_BOT_TOKEN, TELEGRAM_TEXT_LIMIT


class TelegramDeliveryError(RuntimeError):
    def __init__(self, message, ambiguous=False):
        super().__init__(message)
        self.ambiguous = ambiguous


def message_url(chat_id, message_id):
    target = str(chat_id or "").strip()
    if target.startswith("@"):
        return f"https://t.me/{target[1:]}/{message_id}"
    if target.startswith("-100"):
        return f"https://t.me/c/{target[4:]}/{message_id}"
    return None


def markdown_to_telegram_html(value):
    """Convert a safe Markdown subset into Telegram HTML."""
    lines = str(value or "").replace("\r\n", "\n").split("\n")
    rendered = []
    in_code = False
    code_lines = []
    for raw in lines:
        line = raw.strip()
        if line.startswith("```"):
            if in_code:
                rendered.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(raw)
            continue
        if not line:
            rendered.append("")
            continue
        if line.startswith(("### ", "## ", "# ")):
            line = f"<b>{html.escape(line.lstrip('# ').strip())}</b>"
        elif line.startswith("> "):
            line = f"<blockquote>{html.escape(line[2:])}</blockquote>"
        elif re.match(r"^[-*•] ", line):
            line = "• " + html.escape(line[2:])
        else:
            line = html.escape(line)
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        line = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", line)
        line = re.sub(r"`([^`]+)`", r"<code>\1</code>", line)
        line = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', line)
        rendered.append(line)
    if in_code:
        rendered.append("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>")
    return "\n".join(rendered).strip()


def _post(url, data=None, files=None, timeout=40):
    try:
        response = requests.post(url, data=data, files=files, timeout=timeout)
    except requests.Timeout as exc:
        raise TelegramDeliveryError(f"Telegram request timed out: {exc}", ambiguous=True) from exc
    except requests.RequestException as exc:
        raise TelegramDeliveryError(f"Telegram connection failed: {exc}", ambiguous=True) from exc
    if response.status_code != 200:
        raise TelegramDeliveryError(
            f"Telegram returned HTTP {response.status_code}: {response.text[:300]}",
            ambiguous=response.status_code >= 500,
        )
    try:
        payload = response.json()
        if not payload.get("ok"):
            raise TelegramDeliveryError(f"Telegram rejected the message: {payload}", ambiguous=False)
        return payload["result"]
    except TelegramDeliveryError:
        raise
    except Exception as exc:
        raise TelegramDeliveryError("Telegram response could not be verified.", ambiguous=True) from exc


def send_message(chat_id, text):
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        raise TelegramDeliveryError("Telegram credentials are missing.", ambiguous=False)
    content = str(text or "").strip()
    if not content:
        raise TelegramDeliveryError("Refusing to send an empty Telegram message.", ambiguous=False)
    if len(content) > TELEGRAM_TEXT_LIMIT:
        content = content[:TELEGRAM_TEXT_LIMIT - 1].rstrip() + "…"
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    result = _post(url, data={
        "chat_id": chat_id,
        "text": content,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    })
    message_id = result["message_id"]
    return {"message_id": message_id, "message_url": message_url(chat_id, message_id)}


def send_photo(chat_id, image_bytes, caption="صورة توضيحية مولدة بالذكاء الاصطناعي"):
    if not TELEGRAM_BOT_TOKEN or not chat_id:
        raise TelegramDeliveryError("Telegram credentials are missing.", ambiguous=False)
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    result = _post(url, data={"chat_id": chat_id, "caption": caption[:900]},
                   files={"photo": ("editorial-image.png", image_bytes, "image/png")})
    message_id = result["message_id"]
    return {"message_id": message_id, "message_url": message_url(chat_id, message_id)}

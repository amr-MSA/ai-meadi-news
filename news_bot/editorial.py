"""Readable, compact Telegram HTML news layout."""

import html
import re
from urllib.parse import urlsplit


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _link_label(url):
    host = (urlsplit(url).hostname or "").lower()
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}:
        return "منشور X الأصلي"
    return "المصدر الأصلي"


def build_post(analysis, article, is_update=False, leak=False):
    title = _clean(analysis.get("title") or article.get("title"))[:180]
    # Clean each paragraph on its own so the reader line stays separate.
    raw_summary = str(analysis.get("summary") or article.get("summary") or "")
    summary = "\n\n".join(p for p in (_clean(part) for part in raw_summary.split("\n\n")) if p)[:1600]
    details = [_clean(item)[:280] for item in analysis.get("details", []) if _clean(item)][:3]
    event_labels = {
        "cyberattack": "هجوم سيبراني", "data_breach": "تسريب بيانات",
        "data_leak": "تسريب بيانات", "ransomware": "برمجية فدية",
        "product_launch": "إطلاق منتج", "service_outage": "انقطاع خدمة",
        "vulnerability_disclosure": "ثغرة أمنية", "acquisition": "استحواذ",
    }
    event_label = event_labels.get(analysis.get("event_type"), "أخبار التقنية")
    lines = [f"<b>⚡ EngLimitless | {event_label}</b>"]
    if leak:
        label = {
            "verified": "موثّق", "corroborated": "مدعوم بمصادر متعددة",
            "moderate": "موثوقية متوسطة", "weak": "مؤشر أولي غير مؤكد",
        }.get(analysis.get("reliability"), "")
        if label:
            lines.append(f"<i>⚠️ {label}</i>")
    if is_update:
        lines.append("<b>🔄 تحديث على خبر سابق</b>")
    lines.extend([f"<b>{html.escape(title)}</b>", "", html.escape(summary)])
    if details:
        lines.extend(["", *[f"• {html.escape(item)}" for item in details]])

    source = _clean(article.get("source_name"))
    link = _clean(article.get("link"))
    x_url = _clean(article.get("x_url"))
    if link.startswith(("https://", "http://")):
        label = _link_label(link)
        lines.extend(["", f"🔗 <a href=\"{html.escape(link, quote=True)}\">{label}</a>"])
        if source:
            lines.append(f"<i>الناشر: {html.escape(source)}</i>")
    elif source:
        lines.extend(["", f"<i>المصدر: {html.escape(source)}</i>"])
    if x_url.startswith(("https://", "http://")) and x_url != link:
        lines.append(f"𝕏 <a href=\"{html.escape(x_url, quote=True)}\">المنشور الأصلي على X</a>")
    lines.extend(["", "#تقنية  #EngLimitless"])
    return "\n".join(lines)

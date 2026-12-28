"""Staged Gemini analyzer with strict canonical taxonomy and final merge validation."""

import json
import os
import signal
import time
from datetime import datetime, timezone

from google import genai
from google.genai import types

from contract import (
    TAXONOMY,
    canonical_taxonomy_list,
    canonical_taxonomy_value,
    validate_response,
)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
MAX_ATTEMPTS = 2
REQUEST_INTERVAL_SECONDS = 8
RATE_LIMIT_RETRY_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 90
_last_request_at = 0.0


class GeminiUnavailable(RuntimeError):
    pass


class _GeminiTimeout(TimeoutError):
    pass


def _timeout_handler(signum, frame):
    raise _GeminiTimeout(f"Gemini request exceeded {REQUEST_TIMEOUT_SECONDS} seconds.")


def _retryable(exc):
    code = getattr(exc, "code", None)
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    return (
        isinstance(exc, _GeminiTimeout)
        or
        code in (429, 500, 503, 504)
        or str(code) in {"429", "500", "503", "504"}
        or status in (429, 500, 503, 504)
        or any(word in text for word in ("timeout", "rate limit", "too many requests", "temporarily unavailable", "service unavailable"))
    )


def _wait_for_slot(seconds=REQUEST_INTERVAL_SECONDS):
    global _last_request_at
    now = time.monotonic()
    remaining = seconds - (now - _last_request_at)
    if remaining > 0:
        time.sleep(remaining)
    _last_request_at = time.monotonic()


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def _compact_context(context):
    compact = []
    for event in context:
        if not str(event.get("channel_context_summary") or "").strip():
            continue
        organizations = []
        for item in event.get("organizations", []):
            name = item.get("name", "") if isinstance(item, dict) else str(item)
            if name and name not in organizations:
                organizations.append(name)
        compact.append({
            "event_id": event.get("event_id", ""),
            "title": event.get("canonical_title", ""),
            "status": event.get("event_status", "unknown"),
            "event_date": event.get("event_date", "unknown"),
            "organizations": organizations[:5],
            "products": event.get("products", [])[:5],
            "aliases": event.get("aliases", [])[:4],
            "last_update": event.get("last_update", ""),
            "last_update_date": event.get("last_update_date", "unknown"),
            "recent_timeline": event.get("recent_timeline", [])[-3:],
            "published_article_titles": event.get("published_article_titles", [])[-4:],
        })
    return compact


def _request_json(prompt, stage):
    if not GEMINI_API_KEY:
        raise GeminiUnavailable("GEMINI_API_KEY is not configured.")
    if not GEMINI_MODEL.startswith("gemini-"):
        raise GeminiUnavailable("Only Gemini model IDs are allowed.")

    # The SDK retries transient HTTP errors internally (up to five attempts by
    # default). That can consume the whole request deadline before our caller
    # gets a chance to apply the staged pipeline's own retry policy. Keep the
    # SDK to one HTTP attempt and let this function handle retries explicitly.
    client = genai.Client(
        api_key=GEMINI_API_KEY,
        http_options=types.HttpOptions(
            timeout=REQUEST_TIMEOUT_SECONDS * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )
    last_error = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            _wait_for_slot()
            previous_handler = signal.signal(signal.SIGALRM, _timeout_handler)
            signal.setitimer(signal.ITIMER_REAL, REQUEST_TIMEOUT_SECONDS)
            try:
                interaction = client.interactions.create(
                    model=GEMINI_MODEL,
                    input=prompt,
                    store=False,
                    response_format={"type": "text", "mime_type": "application/json"},
                    generation_config={
                        "temperature": 0.0,
                        "thinking_level": "low",
                        "max_output_tokens": 8000,
                    },
                )
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous_handler)
            status = getattr(interaction, "status", "completed")
            if status != "completed":
                raise GeminiUnavailable(f"{stage}: interaction did not complete: {status}")
            raw = (getattr(interaction, "output_text", "") or "").strip()
            if not raw:
                raise GeminiUnavailable(f"{stage}: Gemini returned an empty response.")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise GeminiUnavailable(f"{stage}: response must be a JSON object.")
            return payload
        except Exception as exc:
            last_error = exc
            if attempt >= MAX_ATTEMPTS - 1 or not _retryable(exc):
                break
            time.sleep(RATE_LIMIT_RETRY_SECONDS if "429" in str(exc) or "rate limit" in str(exc).lower() else 12)
    raise GeminiUnavailable(f"{stage} failed safely: {last_error}") from last_error


def _require_keys(payload, keys, stage):
    if set(payload) != set(keys):
        raise GeminiUnavailable(
            f"{stage}: JSON keys must be exactly {list(keys)}; got {sorted(payload)}"
        )


def _require_enum(payload, key, taxonomy_key, stage):
    value = canonical_taxonomy_value(payload.get(key), taxonomy_key)
    payload[key] = value
    if value not in TAXONOMY[taxonomy_key]:
        raise GeminiUnavailable(
            f"{stage}: {key} must be one exact canonical value from taxonomy.{taxonomy_key}; got {value!r}"
        )


def _require_string_list(payload, key, stage, maximum):
    values = payload.get(key)
    if not isinstance(values, list) or len(values) > maximum or any(not isinstance(v, str) or not v.strip() for v in values):
        raise GeminiUnavailable(f"{stage}: {key} must be a non-empty-string list with at most {maximum} items.")


def _taxonomy_lines(keys):
    return "\n".join(
        f"- {key}: {_json(TAXONOMY[key])}" for key in keys
    )


def _candidate_packet(candidates, event_context_by_candidate):
    return [
        {
            "candidate_id": index,
            "source_name": item.get("source_name", ""),
            "title": item.get("title", ""),
            "summary": item.get("summary", ""),
            "published_at": item.get("published_at", "unknown"),
            "updated_at": item.get("updated_at", "unknown"),
            "url": item.get("link", ""),
            "possible_existing_events": _compact_context(event_context_by_candidate.get(index, [])),
        }
        for index, item in enumerate(candidates, start=1)
    ]


def _select_candidate(candidates, event_context_by_candidate, is_leak):
    channel = "التسريبات" if is_leak else "الأخبار اليومية"
    prompt = f"""
أنت محرر اختيار أخبار تقنية لقناة {channel}.
اختر خبرًا واحدًا فقط من المرشحين، ولا تحلل أو تعيد كتابة بقية الأخبار.
استخدم possible_existing_events كسياق القناة: كل عنصر فيه يمثل قضية منشورة سابقًا.
اختر الخبر الأعلى قيمة أرشيفية: خبر جديد مهم أو تطور حقيقي مهم، وليس إعادة صياغة أو رأيًا أو خلفية قديمة.
إذا كان الخبر يعيد بداية قضية وصلت في السياق إلى contained أو resolved، فلا تختره إلا إذا أضاف تطورًا زمنيًا واضحًا.
لا تختر خبرًا لمجرد أن عنوانه مثير. إذا لم يوجد مرشح صالح، أعد selected_candidate_id بالقيمة 0.

أعد JSON فقط بهذه المفاتيح حرفيًا، دون أي مفاتيح إضافية:
{{"selected_candidate_id": 1, "reason": "سبب عربي موجز"}}

قواعد صارمة:
- selected_candidate_id عدد صحيح من قائمة المرشحين، أو 0 فقط عند عدم صلاحية أي مرشح.
- لا تستخدم أي رقم غير موجود في candidate_id.
- لا تخترع معلومات غير موجودة في البيانات.

المرشحون مع سياق القناة:
{_json(_candidate_packet(candidates, event_context_by_candidate))}
""".strip()
    payload = _request_json(prompt, "candidate selection")
    _require_keys(payload, ("selected_candidate_id", "reason"), "candidate selection")
    selected = payload["selected_candidate_id"]
    if isinstance(selected, bool) or not isinstance(selected, int) or not 0 <= selected <= len(candidates):
        raise GeminiUnavailable("candidate selection: selected_candidate_id is invalid.")
    if not isinstance(payload["reason"], str) or not payload["reason"].strip():
        raise GeminiUnavailable("candidate selection: reason must be a non-empty string.")
    return selected


def _analyze_identity(article, context, is_leak):
    allowed_ids = [item["event_id"] for item in context]
    prompt = f"""
أنت محلل هوية أحداث تقنية. حلل المقال المحدد فقط، وقارنه بسياق الذاكرة المرفق.
لا تخلط بين المقال والحدث الواقعي. لا تعتبر اختلاف المصدر أو العنوان تطورًا.
إذا لم يطابق المقال حدثًا بثقة، استخدم new_event وmatched_event_id=none.

أعد JSON فقط بهذه المفاتيح حرفيًا:
{{"decision":"new_event","matched_event_id":"none","event_date":"unknown","event_status":"unknown"}}

القيم المعتمدة حرفيًا:
{_taxonomy_lines(["decisions", "event_statuses"])}

قواعد matched_event_id:
- يجب أن يكون none أو قيمة event_id موجودة حرفيًا في سياق الذاكرة.
- لا تخترع أي event_id.
قواعد التاريخ:
- event_date بصيغة YYYY-MM-DD أو unknown فقط.
- استخدم تاريخ وقوع الحدث، وليس تاريخ نشر المقال.

المقال:
{_json(article)}

سياق الذاكرة المحتمل:
{_json(context)}
""".strip()
    payload = _request_json(prompt, "event identity")
    _require_keys(payload, ("decision", "matched_event_id", "event_date", "event_status"), "event identity")
    _require_enum(payload, "decision", "decisions", "event identity")
    _require_enum(payload, "event_status", "event_statuses", "event identity")
    if payload["matched_event_id"] != "none" and payload["matched_event_id"] not in allowed_ids:
        raise GeminiUnavailable("event identity: matched_event_id was not supplied in context.")
    if not isinstance(payload["event_date"], str):
        raise GeminiUnavailable("event identity: event_date must be a string.")
    return payload


def _analyze_classification(article, is_leak):
    prompt = f"""
أنت مصنف أخبار تقنية. صنف المقال المحدد فقط باستخدام القيم المعتمدة أدناه.
لا تكتب مرادفات أو صيغًا بديلة. القيمة يجب أن تطابق عنصر القائمة حرفيًا، بحروف صغيرة وبـ snake_case.
مثال ممنوع: attack أو attacks أو Attack. استخدم فقط القيمة الموجودة حرفيًا في القائمة، مثل cyberattack إذا كانت هي المعتمدة.

أعد JSON فقط بهذه المفاتيح حرفيًا:
{{"domain":"other","event_type":"other","affected_assets":[],"attack_vectors":["not_applicable"],"article_role":"other","reliability":"unknown"}}

القيم المعتمدة حرفيًا:
{_taxonomy_lines(["domains", "event_types", "affected_assets", "attack_vectors", "article_roles", "reliability_levels"])}

قواعد:
- affected_assets وattack_vectors قوائم بلا تكرار وبحد أقصى 6 و5 عناصر.
- الخبر غير الأمني يجب أن يستخدم attack_vectors=["not_applicable"] فقط.
- لا تضف قيمة غير موجودة، ولا تترجم قيم taxonomy.

المقال:
{_json(article)}
""".strip()
    payload = _request_json(prompt, "classification")
    _require_keys(payload, ("domain", "event_type", "affected_assets", "attack_vectors", "article_role", "reliability"), "classification")
    for key, taxonomy_key in (("domain", "domains"), ("event_type", "event_types"), ("article_role", "article_roles"), ("reliability", "reliability_levels")):
        _require_enum(payload, key, taxonomy_key, "classification")
    _require_string_list(payload, "affected_assets", "classification", 6)
    _require_string_list(payload, "attack_vectors", "classification", 5)
    for key, taxonomy_key in (("affected_assets", "affected_assets"), ("attack_vectors", "attack_vectors")):
        payload[key] = canonical_taxonomy_list(payload[key], taxonomy_key)
        if any(value not in TAXONOMY[taxonomy_key] for value in payload[key]):
            raise GeminiUnavailable(f"classification: {key} contains a non-canonical taxonomy value.")
        if len(payload[key]) != len(set(payload[key])):
            raise GeminiUnavailable(f"classification: {key} contains duplicate values after canonicalization.")
    if payload["domain"] != "cybersecurity" and payload["attack_vectors"] != ["not_applicable"]:
        raise GeminiUnavailable("classification: non-cybersecurity event must use attack_vectors=['not_applicable'].")
    return payload


def _analyze_entities(article):
    prompt = f"""
استخرج الكيانات المذكورة صراحة في المقال فقط.
لا تستنتج من السياق ولا تضف أسماء غير موجودة. حافظ على الاسم كما ورد في المقال، لكن لا تكرر الكيان.
الأدوار المعتمدة يجب أن تطابق القائمة حرفيًا وبـ snake_case.

أعد JSON فقط بهذه المفاتيح حرفيًا:
{{"organizations":[{{"name":"اسم صريح من المقال","role":"other"}}],"products":[]}}

القيم المعتمدة للأدوار:
{_taxonomy_lines(["organization_roles"])}

قواعد:
- organizations بحد أقصى 8 عناصر، وكل name غير فارغ.
- products بحد أقصى 8 عناصر، وكل عنصر اسم منتج أو خدمة مذكور صراحة.
- لا تكرر organizations أو products.

المقال:
{_json(article)}
""".strip()
    payload = _request_json(prompt, "entities")
    _require_keys(payload, ("organizations", "products"), "entities")
    if not isinstance(payload["organizations"], list) or len(payload["organizations"]) > 8:
        raise GeminiUnavailable("entities: organizations list is invalid.")
    seen = set()
    for item in payload["organizations"]:
        if not isinstance(item, dict) or set(item) != {"name", "role"} or not isinstance(item["name"], str) or not item["name"].strip():
            raise GeminiUnavailable("entities: organization object is invalid.")
        _require_enum(item, "role", "organization_roles", "entities")
        normalized = item["name"].casefold().strip()
        if normalized in seen:
            raise GeminiUnavailable("entities: duplicate organization.")
        seen.add(normalized)
    _require_string_list(payload, "products", "entities", 8)
    if len({item.casefold().strip() for item in payload["products"]}) != len(payload["products"]):
        raise GeminiUnavailable("entities: duplicate product.")
    return payload


def _analyze_facts(article, identity):
    prompt = f"""
استخرج الحقائق الزمنية المحددة التي يدعمها المقال نصيًا.
هذه المرحلة للأرشفة، وليست للكتابة الإنشائية. لا تستنتج ولا تضف أرقامًا أو تواريخ أو أسماء غير موجودة.
لكل fact استخدم قيمة taxonomy حرفية، ولا تستخدم مرادفات مثل attack/attacks/Attack.
حدد novelty بالنسبة إلى الحدث المحدد في هوية الحدث أدناه، ولا تعتبر اختلاف المصدر حقيقة جديدة.

أعد JSON فقط بهذه المفاتيح حرفيًا:
{{"facts":[{{"text":"حقيقة محددة","occurred_at":"unknown","fact_type":"other","novelty":"uncertain"}}]}}

القيم المعتمدة حرفيًا:
{_taxonomy_lines(["fact_types", "fact_novelty"])}

قواعد:
- facts بحد أقصى 8 عناصر، ويمكن أن تكون فارغة.
- text حقيقة واحدة قابلة للأرشفة، بحد أقصى 500 حرف.
- occurred_at بصيغة YYYY-MM-DD أو unknown.
- لا تكرر الحقائق، ولا تجعل facts مجرد إعادة صياغة للعنوان.

هوية الحدث:
{_json(identity)}

المقال:
{_json(article)}
""".strip()
    payload = _request_json(prompt, "facts")
    _require_keys(payload, ("facts",), "facts")
    if not isinstance(payload["facts"], list) or len(payload["facts"]) > 8:
        raise GeminiUnavailable("facts: facts list is invalid.")
    seen = set()
    for fact in payload["facts"]:
        if not isinstance(fact, dict) or set(fact) != {"text", "occurred_at", "fact_type", "novelty"}:
            raise GeminiUnavailable("facts: fact object keys are invalid.")
        if not isinstance(fact["text"], str) or not fact["text"].strip() or len(fact["text"]) > 500:
            raise GeminiUnavailable("facts: fact text is invalid.")
        _require_enum(fact, "fact_type", "fact_types", "facts")
        _require_enum(fact, "novelty", "fact_novelty", "facts")
        if not isinstance(fact["occurred_at"], str):
            raise GeminiUnavailable("facts: occurred_at must be a string.")
        key = fact["text"].casefold().strip()
        if key in seen:
            raise GeminiUnavailable("facts: duplicate fact.")
        seen.add(key)
    return payload


def _analyze_editorial(article, merged, existing_context=None):
    publication_date = datetime.now(timezone.utc).date().isoformat()
    existing_summary = ""
    if existing_context:
        existing_summary = existing_context[0].get("channel_context_summary", "")
    prompt = f"""
اكتب حقول العرض التحريري اعتمادًا على الحقائق المنظمة أدناه والمقال فقط.
لا تضف معلومة جديدة ولا تغيّر التصنيفات. العنوان والملخص عربيان مباشران بلا مبالغة.
اكتب أيضًا channel_context_summary: وصف عربي قصير جدًا للحدث كما أصبح معروفًا بعد هذا المقال.
هذا الوصف يُحفظ في ذاكرة القناة ليعرف Gemini ما الذي نُشر سابقًا.
يجب أن يبدأ الوصف بتاريخ نشر هذا المنشور بالصيغة {publication_date}، وليس بتاريخ وقوع الحدث.
إذا كان هذا تحديثًا، اذكر في الوصف أنه تحديث لنفس القضية وأضف الحقيقة الجديدة، ولا تصفه كحدث مستقل.

أعد JSON فقط بهذه المفاتيح حرفيًا:
{{"title":"عنوان مباشر","summary":"ملخص factual","details":[],"importance_score":50,"reason":"سبب داخلي موجز","channel_context_summary":"{publication_date}: وصف موجز لما نُشر عن الحدث"}}

قواعد:
- title غير فارغ وبحد أقصى 180 حرفًا.
- summary غير فارغ وبحد أقصى 1900 حرف.
- details بحد أقصى 4 عناصر، وكل عنصر أقل من 280 حرفًا.
- importance_score عدد صحيح من 0 إلى 100.
- channel_context_summary غير فارغ وبحد أقصى 320 حرفًا.
- لا تضع روابط أو Markdown أو قائمة احتمالات داخل channel_context_summary.
- لا تكتب في summary شيئًا غير موجود في المقال أو البيانات المنظمة.

وصف السياق السابق لنفس القضية إن وجد:
{existing_summary or "لا يوجد؛ هذا قد يكون حدثًا جديدًا."}

البيانات المنظمة:
{_json(merged)}

المقال:
{_json(article)}
""".strip()
    payload = _request_json(prompt, "editorial")
    _require_keys(payload, ("title", "summary", "details", "importance_score", "reason", "channel_context_summary"), "editorial")
    for key in ("title", "summary", "reason", "channel_context_summary"):
        if not isinstance(payload[key], str) or (key != "reason" and not payload[key].strip()):
            raise GeminiUnavailable(f"editorial: {key} is invalid.")
    if len(payload["title"]) > 180 or len(payload["summary"]) > 1900 or len(payload["reason"]) > 300 or len(payload["channel_context_summary"]) > 320:
        raise GeminiUnavailable("editorial: text length is invalid.")
    if not payload["channel_context_summary"].startswith(f"{publication_date}:"):
        raise GeminiUnavailable("editorial: channel_context_summary must start with the publication date.")
    _require_string_list(payload, "details", "editorial", 4)
    if any(len(value) > 280 for value in payload["details"]):
        raise GeminiUnavailable("editorial: detail is too long.")
    score = payload["importance_score"]
    if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 100:
        raise GeminiUnavailable("editorial: importance_score must be an integer from 0 to 100.")
    return payload


def analyze_candidates(candidates, event_context_by_candidate, is_leak=False):
    """Select one candidate, enrich it in small stages, then merge and validate once."""
    selected_id = _select_candidate(candidates, event_context_by_candidate, is_leak)
    if selected_id == 0:
        return []

    article = candidates[selected_id - 1]
    context = event_context_by_candidate.get(selected_id, [])
    identity = _analyze_identity(article, context, is_leak)
    classification = _analyze_classification(article, is_leak)
    entities = _analyze_entities(article)
    facts = _analyze_facts(article, identity)

    merged = {
        "candidate_id": selected_id,
        **identity,
        **classification,
        **entities,
        **facts,
    }
    editorial = _analyze_editorial(article, merged, context)
    merged.update(editorial)

    # The only object allowed to reach the event store is the fully merged,
    # canonical response validated by the same contract used by the old pipeline.
    return validate_response(
        {"analyses": [merged]},
        expected_candidate_ids=[selected_id],
        allowed_event_ids_by_candidate={
            selected_id: [event["event_id"] for event in context]
        },
    )

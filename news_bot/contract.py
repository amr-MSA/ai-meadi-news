"""Stable JSON contract shared by every Gemini analysis request."""

import json
import os
import re
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAXONOMY_PATH = os.path.join(ROOT, "config", "taxonomy.json")

with open(TAXONOMY_PATH, encoding="utf-8") as _handle:
    TAXONOMY = json.load(_handle)

ROOT_KEYS = ("analyses",)
ANALYSIS_KEYS = (
    "candidate_id", "decision", "matched_event_id", "domain", "event_type",
    "affected_assets", "attack_vectors", "event_status", "article_role",
    "event_date", "organizations", "products", "facts", "reliability",
    "title", "summary", "details", "importance_score", "reason",
    "channel_context_summary",
)
FACT_KEYS = ("text", "occurred_at", "fact_type", "novelty")
ORGANIZATION_KEYS = ("name", "role")

# Only unambiguous aliases are normalized. Ambiguous words are intentionally
# rejected instead of being guessed into the archive.
TAXONOMY_ALIASES = {
    "event_types": {
        "attack": "cyberattack",
        "attacks": "cyberattack",
        "cyber attack": "cyberattack",
        "cyber_attack": "cyberattack",
        "cyber-attacks": "cyberattack",
    },
    "attack_vectors": {
        "supply chain": "supply_chain",
        "supply-chain": "supply_chain",
        "credential theft": "credential_theft",
        "zero day": "zero_day",
        "zero-day": "zero_day",
        "social engineering": "social_engineering",
        "exposed service": "exposed_service",
        "not applicable": "not_applicable",
        "not-applicable": "not_applicable",
        "n/a": "not_applicable",
    },
    "affected_assets": {
        "personal data": "personal_data",
        "customer data": "customer_data",
        "source code": "source_code",
        "cloud service": "cloud_service",
        "internal systems": "internal_systems",
        "critical infrastructure": "critical_infrastructure",
        "ai model": "ai_model",
    },
    "organization_roles": {
        "affected organization": "affected",
        "affected organisation": "affected",
    },
}


class ContractError(ValueError):
    pass


def canonical_taxonomy_value(value, taxonomy_key):
    """Return one exact taxonomy value, accepting only safe explicit aliases."""
    if not isinstance(value, str):
        return value
    cleaned = re.sub(r"\s+", " ", value.strip()).casefold()
    canonical_by_folded = {
        item.casefold(): item for item in TAXONOMY[taxonomy_key]
    }
    if cleaned in canonical_by_folded:
        return canonical_by_folded[cleaned]
    return TAXONOMY_ALIASES.get(taxonomy_key, {}).get(cleaned, value)


def canonical_taxonomy_list(values, taxonomy_key):
    if not isinstance(values, list):
        return values
    return [canonical_taxonomy_value(value, taxonomy_key) for value in values]


def _string_enum(values, description):
    return {
        "type": "STRING",
        "enum": list(values),
        "description": description,
    }


def _array(items, description, maximum=8):
    return {
        "type": "ARRAY",
        "items": items,
        "maxItems": maximum,
        "description": description,
    }


def _object(properties, required, description):
    return {
        "type": "OBJECT",
        "properties": properties,
        "required": list(required),
        "description": description,
    }


def build_response_schema():
    fact_schema = _object({
        "text": {"type": "STRING", "maxLength": 500, "description": "One concrete, source-supported fact."},
        "occurred_at": {"type": "STRING", "maxLength": 10, "description": "YYYY-MM-DD or unknown."},
        "fact_type": _string_enum(TAXONOMY["fact_types"], "Canonical fact kind."),
        "novelty": _string_enum(TAXONOMY["fact_novelty"], "Whether this fact is new to the event timeline."),
    }, FACT_KEYS, "A dated fact in the event timeline.")

    org_schema = _object({
        "name": {"type": "STRING", "maxLength": 150, "description": "Exact organization name as written by the source."},
        "role": _string_enum(TAXONOMY["organization_roles"], "Organization role in this event."),
    }, ORGANIZATION_KEYS, "An organization and its role.")

    analysis_schema = _object({
        "candidate_id": {"type": "INTEGER", "description": "The candidate ID supplied in the input."},
        "decision": _string_enum(TAXONOMY["decisions"], "Relationship between this article and the event memory."),
        "matched_event_id": {"type": "STRING", "description": "An exact event_id from supplied context, or the literal none."},
        "domain": _string_enum(TAXONOMY["domains"], "One primary technology domain."),
        "event_type": _string_enum(TAXONOMY["event_types"], "One primary event action/type."),
        "affected_assets": _array(_string_enum(TAXONOMY["affected_assets"], "Affected asset."), "Zero or more affected asset types.", 6),
        "attack_vectors": _array(_string_enum(TAXONOMY["attack_vectors"], "Attack vector."), "Zero or more attack vectors; use not_applicable for non-security events.", 5),
        "event_status": _string_enum(TAXONOMY["event_statuses"], "Current known state of the event."),
        "article_role": _string_enum(TAXONOMY["article_roles"], "The article's role in the event timeline."),
        "event_date": {"type": "STRING", "description": "Date of the real-world event in YYYY-MM-DD form, or unknown. Do not use the article publication date as a substitute."},
        "organizations": _array(org_schema, "Organizations involved, with roles.", 8),
        "products": _array({"type": "STRING"}, "Product or service names.", 8),
        "facts": _array(fact_schema, "Concrete facts supported by the article. Include facts from the original report too.", 8),
        "reliability": _string_enum(TAXONOMY["reliability_levels"], "Evidence strength, separate from event status."),
        "title": {"type": "STRING", "maxLength": 180, "description": "A direct Arabic news headline."},
        "summary": {"type": "STRING", "maxLength": 1900, "description": "A concise factual Arabic summary."},
        "details": _array({"type": "STRING", "maxLength": 280}, "Only useful technical details; omit empty filler.", 4),
        "importance_score": {"type": "INTEGER", "minimum": 0, "maximum": 100, "description": "Editorial importance score."},
        "reason": {"type": "STRING", "maxLength": 300, "description": "Short internal reason for the decision; not for publication."},
    }, ANALYSIS_KEYS, "Analysis for one candidate article.")

    return _object({
        "analyses": _array(analysis_schema, "One analysis for every supplied candidate.", 20)
    }, ROOT_KEYS, "Canonical analysis response. Do not add properties.")


def taxonomy_prompt():
    labels = {
        "domain": "domains",
        "event_type": "event_types",
        "affected_assets": "affected_assets",
        "attack_vectors": "attack_vectors",
        "event_status": "event_statuses",
        "article_role": "article_roles",
        "fact_type": "fact_types",
        "organization_role": "organization_roles",
        "reliability": "reliability_levels",
        "decision": "decisions",
        "fact_novelty": "fact_novelty",
    }
    lines = [
        "CANONICAL JSON PROPERTY NAMES — exact spelling and snake_case:",
        "Root object keys: analyses",
        "Each analyses item keys: " + ", ".join(ANALYSIS_KEYS),
        "Each organizations item keys: " + ", ".join(ORGANIZATION_KEYS),
        "Each facts item keys: " + ", ".join(FACT_KEYS),
        "Do not create aliases, singular/plural variants, capitalized keys, or extra properties.",
        "CANONICAL TAXONOMY — use these exact lowercase values only:",
    ]
    for field, key in labels.items():
        lines.append(f"- {field}: {', '.join(TAXONOMY[key])}")
    lines.extend([
        "Never pluralize, capitalize, translate, rename, or invent a value.",
        "If no value fits, use 'other' for category fields or 'unknown' where available.",
        "The JSON property names are fixed by the response schema. Never add, remove, or rename keys.",
    ])
    return "\n".join(lines)


def validate_response(payload, expected_candidate_ids, allowed_event_ids_by_candidate=None):
    if not isinstance(payload, dict) or set(payload) != set(ROOT_KEYS):
        raise ContractError("Root JSON keys do not match the canonical contract.")
    analyses = payload["analyses"]
    if not isinstance(analyses, list) or len(analyses) > 20:
        raise ContractError("'analyses' must be an array with at most 20 items.")

    expected = set(int(value) for value in expected_candidate_ids)
    seen = set()
    allowed_by_candidate = allowed_event_ids_by_candidate or {}
    for item in analyses:
        if not isinstance(item, dict) or set(item) != set(ANALYSIS_KEYS):
            raise ContractError("An analysis contains missing or unexpected JSON keys.")
        cid = item["candidate_id"]
        if isinstance(cid, bool) or not isinstance(cid, int) or cid not in expected or cid in seen:
            raise ContractError("candidate_id is invalid or repeated.")
        seen.add(cid)

        for key, taxonomy_key in (
            ("domain", "domains"), ("event_type", "event_types"),
            ("event_status", "event_statuses"), ("article_role", "article_roles"),
            ("reliability", "reliability_levels"), ("decision", "decisions"),
        ):
            item[key] = canonical_taxonomy_value(item[key], taxonomy_key)
            if item[key] not in TAXONOMY[taxonomy_key]:
                raise ContractError(f"Invalid canonical value for {key}: {item[key]!r}")

        list_limits = {"affected_assets": 6, "attack_vectors": 5}
        for key, taxonomy_key in (
            ("affected_assets", "affected_assets"),
            ("attack_vectors", "attack_vectors"),
        ):
            item[key] = canonical_taxonomy_list(item[key], taxonomy_key)
            if (
                not isinstance(item[key], list)
                or len(item[key]) > list_limits[key]
                or any(v not in TAXONOMY[taxonomy_key] for v in item[key])
            ):
                raise ContractError(f"Invalid list values for {key}.")
            if len(item[key]) != len(set(item[key])):
                raise ContractError(f"Duplicate canonical values are not allowed in {key}.")

        limits = {"organizations": 8, "products": 8, "facts": 8, "details": 4}
        for key, maximum in limits.items():
            if not isinstance(item[key], list) or len(item[key]) > maximum:
                raise ContractError(f"{key} must be an array with at most {maximum} items.")
        if any(not isinstance(value, str) for value in item["products"] + item["details"]):
            raise ContractError("products and details must contain strings.")

        for org in item["organizations"]:
            if not isinstance(org, dict) or set(org) != set(ORGANIZATION_KEYS):
                raise ContractError("Organization object keys are invalid.")
            org["role"] = canonical_taxonomy_value(org["role"], "organization_roles")
            if org["role"] not in TAXONOMY["organization_roles"] or not isinstance(org["name"], str) or not org["name"].strip():
                raise ContractError("Organization object values are invalid.")

        for fact in item["facts"]:
            if not isinstance(fact, dict) or set(fact) != set(FACT_KEYS):
                raise ContractError("Fact object keys are invalid.")
            fact["fact_type"] = canonical_taxonomy_value(fact["fact_type"], "fact_types")
            fact["novelty"] = canonical_taxonomy_value(fact["novelty"], "fact_novelty")
            if fact["fact_type"] not in TAXONOMY["fact_types"] or fact["novelty"] not in TAXONOMY["fact_novelty"]:
                raise ContractError("Fact taxonomy value is invalid.")
            if not isinstance(fact["text"], str) or not fact["text"].strip() or len(fact["text"]) > 500:
                raise ContractError("Fact text is empty or too long.")
            if not isinstance(fact["occurred_at"], str):
                raise ContractError("Fact occurred_at must be a string.")
            if fact["occurred_at"] != "unknown":
                try:
                    date.fromisoformat(fact["occurred_at"])
                except ValueError as exc:
                    raise ContractError("Fact occurred_at must be a real YYYY-MM-DD date or unknown.") from exc

        if not isinstance(item["matched_event_id"], str):
            raise ContractError("matched_event_id must be a string.")
        allowed_events = set(allowed_by_candidate.get(cid, []))
        if item["matched_event_id"] != "none" and item["matched_event_id"] not in allowed_events:
            raise ContractError("Gemini returned an event_id that was not supplied for this candidate.")

        if isinstance(item["importance_score"], bool) or not isinstance(item["importance_score"], int) or not 0 <= item["importance_score"] <= 100:
            raise ContractError("importance_score must be an integer from 0 to 100.")

        for key in ("title", "summary", "event_date", "reason", "channel_context_summary"):
            if not isinstance(item[key], str):
                raise ContractError(f"{key} must be a string.")
        if not item["title"].strip() or len(item["title"]) > 180:
            raise ContractError("title must not be empty and must be at most 180 characters.")
        if not item["summary"].strip() or len(item["summary"]) > 1900:
            raise ContractError("summary must not be empty and must be at most 1900 characters.")
        if not item["channel_context_summary"].strip() or len(item["channel_context_summary"]) > 320:
            raise ContractError("channel_context_summary must not be empty and must be at most 320 characters.")
        if any(not value.strip() or len(value) > 120 for value in item["products"]):
            raise ContractError("Product names must be non-empty strings of at most 120 characters.")
        if any(not value.strip() or len(value) > 280 for value in item["details"]):
            raise ContractError("Details must be non-empty strings of at most 280 characters.")
        if item["event_date"] != "unknown":
            try:
                date.fromisoformat(item["event_date"])
            except ValueError as exc:
                raise ContractError("event_date must be a real YYYY-MM-DD date or unknown.") from exc
        if item["domain"] != "cybersecurity" and item["attack_vectors"] != ["not_applicable"]:
            raise ContractError("Non-cybersecurity events must use attack_vectors=['not_applicable'].")

    if seen != expected:
        raise ContractError("Gemini did not analyze every candidate exactly once.")
    return analyses


def to_interactions_schema(schema=None):
    """Convert Gemini Schema-style uppercase type names to JSON Schema for Interactions."""
    schema = schema or build_response_schema()
    converted = {}
    for key, value in schema.items():
        if key == "type" and isinstance(value, str):
            converted[key] = value.lower()
        elif key == "properties" and isinstance(value, dict):
            converted[key] = {
                name: to_interactions_schema(prop) for name, prop in value.items()
            }
        elif key == "items" and isinstance(value, dict):
            converted[key] = to_interactions_schema(value)
        else:
            converted[key] = value
    return converted

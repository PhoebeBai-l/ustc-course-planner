"""Deterministic catalog recall and advisory-to-section mapping.

This module is deliberately provider agnostic.  It exposes only catalog facts
already present in normalized planner input, performs bounded lexical recall,
and maps validated base-course preferences back to concrete section ids.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any


CATALOG_SCHEMA_VERSION = "1.0"
MATCH_REPORT_SCHEMA_VERSION = "1.0"
MAX_CANDIDATES_PER_INTENT = 8
MAX_UNIQUE_CANDIDATES = 40
MATCH_CATEGORY_ORDER = (
    "exact_course_code",
    "exact_course_name",
    "name_substring",
    "complete_token_coverage",
    "semantic_tag",
    "token_overlap",
)
_MATCH_CATEGORY_RANK = {
    category: index for index, category in enumerate(MATCH_CATEGORY_ORDER)
}
_TOKEN_RE = re.compile(r"[0-9a-z]+|[\u3400-\u4dbf\u4e00-\u9fff]+")


def normalize_course_name(value: Any) -> str:
    """Return the normalized course-name form used by grouping and hashing."""
    return _normalize_text(value)


def build_catalog_digest(courses: Sequence[Mapping[str, Any]] | Mapping[str, Any]) -> dict[str, Any]:
    """Group concrete sections into stable base-course catalog entries.

    The first non-empty grouping identity is selected in the frozen order:
    ``section_group``, ``base_course_code``, then normalized course name.
    ``catalog_ref`` is derived only from that group key and the normalized name.
    """
    if isinstance(courses, Mapping):
        courses = courses.get("candidate_courses", [])
    if not _is_sequence(courses):
        raise TypeError("courses must be a list of course objects")

    groups: dict[str, list[tuple[Mapping[str, Any], str]]] = {}
    section_count = 0
    for index, course in enumerate(courses):
        if not isinstance(course, Mapping):
            raise TypeError(f"courses[{index}] must be an object")
        section_id = _required_text(course.get("id"), f"courses[{index}].id")
        normalized_name = normalize_course_name(course.get("course_name"))
        if not normalized_name:
            raise ValueError(f"courses[{index}].course_name must be a non-empty string")
        group_kind, group_key = _course_group_identity(course, normalized_name)
        groups.setdefault(group_key, []).append((course, group_kind))
        section_count += 1

    entries = [
        _catalog_entry(group_key, grouped_sections)
        for group_key, grouped_sections in groups.items()
    ]
    entries.sort(key=lambda entry: entry["catalog_ref"])
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_ref_policy": (
            "CAT- + sha256(group_key + '|' + normalized_course_name)[:12]"
        ),
        "course_count": len(entries),
        "section_count": section_count,
        "courses": entries,
    }


def recall_catalog_candidates(
    catalog_digest: Mapping[str, Any],
    intents: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    *,
    max_per_intent: int = MAX_CANDIDATES_PER_INTENT,
    max_unique: int = MAX_UNIQUE_CANDIDATES,
) -> dict[str, Any]:
    """Return bounded, reproducible lexical matches for course intents."""
    entries = _catalog_entries(catalog_digest)
    if isinstance(intents, Mapping):
        intents = intents.get("course_intents", [])
    if not _is_sequence(intents):
        raise TypeError("intents must be a list of intent objects")
    if not isinstance(max_per_intent, int) or isinstance(max_per_intent, bool) or max_per_intent < 0:
        raise ValueError("max_per_intent must be a non-negative integer")
    if not isinstance(max_unique, int) or isinstance(max_unique, bool) or max_unique < 0:
        raise ValueError("max_unique must be a non-negative integer")

    raw_results: list[dict[str, Any]] = []
    for index, intent in enumerate(intents):
        if not isinstance(intent, Mapping):
            raise TypeError(f"intents[{index}] must be an object")
        intent_id = _required_text(
            intent.get("intent_id"), f"intents[{index}].intent_id"
        )
        terms = _intent_terms(intent)
        candidates = []
        for entry in entries:
            match = _best_entry_match(entry, terms)
            if match is not None:
                candidates.append(match)
        candidates.sort(key=_candidate_sort_key)
        raw_results.append(
            {
                "intent_id": intent_id,
                "match_terms": terms,
                "candidates": candidates[:max_per_intent],
            }
        )

    global_best: dict[str, dict[str, Any]] = {}
    for result in raw_results:
        for candidate in result["candidates"]:
            existing = global_best.get(candidate["catalog_ref"])
            if existing is None or _candidate_sort_key(candidate) < _candidate_sort_key(existing):
                global_best[candidate["catalog_ref"]] = candidate
    selected_global = sorted(global_best.values(), key=_candidate_sort_key)[:max_unique]
    allowed_refs = {candidate["catalog_ref"] for candidate in selected_global}

    intent_reports = []
    for raw_result in raw_results:
        selected = [
            candidate
            for candidate in raw_result["candidates"]
            if candidate["catalog_ref"] in allowed_refs
        ]
        selected.sort(key=_candidate_sort_key)
        intent_reports.append(
            _intent_report(
                raw_result["intent_id"],
                raw_result["match_terms"],
                selected,
                matched_before_global_limit=bool(raw_result["candidates"]),
            )
        )

    if not intent_reports or all(report["status"] == "no_match" for report in intent_reports):
        status = "no_match"
    elif any(report["status"] == "ambiguous" for report in intent_reports):
        status = "ambiguous"
    else:
        status = "matched"
    return {
        "schema_version": MATCH_REPORT_SCHEMA_VERSION,
        "status": status,
        "limits": {
            "max_candidates_per_intent": max_per_intent,
            "max_unique_candidates": max_unique,
        },
        "candidate_catalog_refs": [
            candidate["catalog_ref"] for candidate in selected_global
        ],
        "intents": intent_reports,
    }


def map_advice_to_sections(
    catalog_digest: Mapping[str, Any],
    advice: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Atomically map valid base-course preferences to every grouped section.

    Unknown or duplicate catalog references reject the whole mapping.  This
    prevents one invalid preference from partially manufacturing course facts.
    """
    entries = _catalog_entries(catalog_digest)
    if isinstance(advice, Mapping):
        preferences = advice.get("course_preferences", [])
    else:
        preferences = advice
    if not _is_sequence(preferences):
        raise TypeError("advice.course_preferences must be a list")

    entries_by_ref: dict[str, Mapping[str, Any]] = {}
    section_owner: dict[str, str] = {}
    digest_errors: list[dict[str, Any]] = []
    for entry in entries:
        catalog_ref = _required_text(
            entry.get("catalog_ref"), "catalog_digest.courses[].catalog_ref"
        )
        if catalog_ref in entries_by_ref:
            digest_errors.append(
                {"code": "duplicate_catalog_ref", "catalog_ref": catalog_ref}
            )
            continue
        entries_by_ref[catalog_ref] = entry
        for section_id in _entry_section_ids(entry):
            previous = section_owner.get(section_id)
            if previous is not None and previous != catalog_ref:
                digest_errors.append(
                    {
                        "code": "section_mapped_to_multiple_catalog_refs",
                        "section_id": section_id,
                        "catalog_refs": sorted([previous, catalog_ref]),
                    }
                )
            else:
                section_owner[section_id] = catalog_ref

    errors = list(digest_errors)
    preferences_by_ref: dict[str, dict[str, Any]] = {}
    for index, preference in enumerate(preferences):
        if not isinstance(preference, Mapping):
            errors.append({"code": "invalid_preference", "index": index})
            continue
        catalog_ref = _normalize_preserved_text(preference.get("catalog_ref"))
        if not catalog_ref:
            errors.append({"code": "missing_catalog_ref", "index": index})
            continue
        if catalog_ref not in entries_by_ref:
            errors.append(
                {
                    "code": "unknown_catalog_ref",
                    "index": index,
                    "catalog_ref": catalog_ref,
                }
            )
            continue
        if catalog_ref in preferences_by_ref:
            errors.append(
                {
                    "code": "duplicate_advice_catalog_ref",
                    "index": index,
                    "catalog_ref": catalog_ref,
                }
            )
            continue
        preferences_by_ref[catalog_ref] = copy.deepcopy(dict(preference))

    errors.sort(key=_diagnostic_sort_key)
    if errors:
        return {
            "status": "rejected",
            "errors": errors,
            "preferences_by_catalog_ref": {},
            "preferences_by_section_id": {},
        }

    preferences_by_section: dict[str, dict[str, Any]] = {}
    for catalog_ref in sorted(preferences_by_ref):
        preference = preferences_by_ref[catalog_ref]
        for section_id in _entry_section_ids(entries_by_ref[catalog_ref]):
            preferences_by_section[section_id] = copy.deepcopy(preference)
    return {
        "status": "applied",
        "errors": [],
        "preferences_by_catalog_ref": {
            catalog_ref: preferences_by_ref[catalog_ref]
            for catalog_ref in sorted(preferences_by_ref)
        },
        "preferences_by_section_id": {
            section_id: preferences_by_section[section_id]
            for section_id in sorted(
                preferences_by_section, key=lambda item: (_normalize_text(item), item)
            )
        },
    }


map_validated_advice_to_sections = map_advice_to_sections


def _catalog_entry(
    group_key: str,
    grouped_sections: list[tuple[Mapping[str, Any], str]],
) -> dict[str, Any]:
    sections = [course for course, _ in grouped_sections]
    normalized_names = sorted(
        {normalize_course_name(course.get("course_name")) for course in sections}
    )
    normalized_name = normalized_names[0]
    digest = hashlib.sha256(f"{group_key}|{normalized_name}".encode("utf-8")).hexdigest()
    catalog_ref = f"CAT-{digest[:12]}"
    section_ids = _dedupe_identifiers(course.get("id") for course in sections)
    group_kind = min(
        (kind for _, kind in grouped_sections),
        key=("section_group", "base_course_code", "normalized_course_name").index,
    )
    course_names = _dedupe_strings(course.get("course_name") for course in sections)
    course_codes = _dedupe_strings(
        course.get("course_code") or course.get("base_course_code")
        for course in sections
    )
    credits = _dedupe_values(course.get("credits") for course in sections)
    course_types = _dedupe_strings(course.get("course_type") for course in sections)
    return {
        "catalog_ref": catalog_ref,
        "group_kind": group_kind,
        "group_key": group_key,
        "normalized_course_name": normalized_name,
        "course_code": course_codes[0] if course_codes else "",
        "course_name": course_names[0],
        "credits": credits[0] if credits else None,
        "course_type": course_types[0] if course_types else "",
        "teachers": _dedupe_strings(
            item
            for course in sections
            for item in _field_strings(course, "teacher", "teachers")
        ),
        "campuses": _dedupe_strings(
            item
            for course in sections
            for item in _field_strings(course, "campus", "campuses")
        ),
        "semantic_tags": _dedupe_strings(
            item
            for course in sections
            for item in _field_strings(course, "semantic_tags")
        ),
        "section_ids": section_ids,
    }


def _course_group_identity(
    course: Mapping[str, Any], normalized_name: str
) -> tuple[str, str]:
    section_group = _normalize_group_key(course.get("section_group"))
    if section_group:
        return "section_group", section_group
    base_course_code = _normalize_group_code(course.get("base_course_code"))
    if base_course_code:
        return "base_course_code", base_course_code
    return "normalized_course_name", normalized_name


def _best_entry_match(
    entry: Mapping[str, Any], terms: list[str]
) -> dict[str, Any] | None:
    best_category: str | None = None
    best_coverage = 0.0
    matched_terms: list[str] = []
    for term in terms:
        match = _match_term(entry, term)
        if match is None:
            continue
        category, coverage = match
        if (
            best_category is None
            or _MATCH_CATEGORY_RANK[category] < _MATCH_CATEGORY_RANK[best_category]
            or (
                _MATCH_CATEGORY_RANK[category] == _MATCH_CATEGORY_RANK[best_category]
                and coverage > best_coverage
            )
        ):
            best_category = category
            best_coverage = coverage
            matched_terms = [term]
        elif category == best_category and coverage == best_coverage:
            matched_terms.append(term)
    if best_category is None:
        return None
    return {
        "catalog_ref": entry["catalog_ref"],
        "match_category": best_category,
        "coverage": round(best_coverage, 6),
        "matched_terms": _dedupe_strings(matched_terms),
    }


def _match_term(
    entry: Mapping[str, Any], preserved_term: str
) -> tuple[str, float] | None:
    term = _normalize_text(preserved_term)
    if not term:
        return None
    normalized_code = _normalize_code(entry.get("course_code"))
    normalized_name = _normalize_text(entry.get("course_name"))
    if normalized_code and _normalize_code(preserved_term) == normalized_code:
        return "exact_course_code", 1.0
    if normalized_name and term == normalized_name:
        return "exact_course_name", 1.0
    if normalized_name and term in normalized_name:
        return "name_substring", 1.0

    term_tokens = set(_tokens(term))
    name_tokens = set(_tokens(normalized_name))
    if term_tokens and term_tokens.issubset(name_tokens):
        return "complete_token_coverage", 1.0

    semantic_tags = {
        _normalize_text(tag)
        for tag in entry.get("semantic_tags", [])
        if _normalize_text(tag)
    }
    if term in semantic_tags:
        return "semantic_tag", 1.0
    overlap = term_tokens & name_tokens
    if overlap:
        return "token_overlap", len(overlap) / len(term_tokens)
    return None


def _intent_report(
    intent_id: str,
    terms: list[str],
    candidates: list[dict[str, Any]],
    *,
    matched_before_global_limit: bool,
) -> dict[str, Any]:
    if not candidates:
        return {
            "intent_id": intent_id,
            "status": "no_match",
            "diagnostic": "no_match",
            "reason": (
                "global_candidate_limit"
                if matched_before_global_limit
                else "no_catalog_match"
            ),
            "match_terms": terms,
            "candidates": [],
        }
    best = candidates[0]
    tied = [
        candidate
        for candidate in candidates
        if candidate["match_category"] == best["match_category"]
        and candidate["coverage"] == best["coverage"]
    ]
    ambiguous = len(tied) > 1
    return {
        "intent_id": intent_id,
        "status": "ambiguous" if ambiguous else "matched",
        "diagnostic": "ambiguous" if ambiguous else best["match_category"],
        "best_match_category": best["match_category"],
        "match_terms": terms,
        "candidates": candidates,
    }


def _intent_terms(intent: Mapping[str, Any]) -> list[str]:
    raw_terms = intent.get("match_terms")
    if raw_terms is None:
        raw_terms = []
    if not _is_sequence(raw_terms) or not all(isinstance(term, str) for term in raw_terms):
        raise TypeError("intent.match_terms must be a list of strings")
    terms = _dedupe_strings(raw_terms)
    if not terms:
        goal = _normalize_preserved_text(intent.get("goal"))
        if goal:
            terms = [goal]
    return terms


def _catalog_entries(catalog_digest: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if not isinstance(catalog_digest, Mapping):
        raise TypeError("catalog_digest must be an object")
    entries = catalog_digest.get("courses")
    if not _is_sequence(entries) or not all(isinstance(entry, Mapping) for entry in entries):
        raise TypeError("catalog_digest.courses must be a list of objects")
    return sorted(entries, key=lambda entry: str(entry.get("catalog_ref", "")))


def _entry_section_ids(entry: Mapping[str, Any]) -> list[str]:
    section_ids = entry.get("section_ids", [])
    if not _is_sequence(section_ids) or not all(
        isinstance(section_id, str) and section_id.strip()
        for section_id in section_ids
    ):
        raise TypeError("catalog entry section_ids must be non-empty strings")
    return _dedupe_identifiers(section_ids)


def _candidate_sort_key(candidate: Mapping[str, Any]) -> tuple[int, float, str]:
    return (
        _MATCH_CATEGORY_RANK[candidate["match_category"]],
        -float(candidate["coverage"]),
        str(candidate["catalog_ref"]),
    )


def _diagnostic_sort_key(diagnostic: Mapping[str, Any]) -> tuple[str, str, int]:
    return (
        str(diagnostic.get("code", "")),
        str(diagnostic.get("catalog_ref", diagnostic.get("section_id", ""))),
        int(diagnostic.get("index", -1)),
    )


def _field_strings(
    item: Mapping[str, Any], *field_names: str
) -> list[Any]:
    values: list[Any] = []
    for field_name in field_names:
        value = item.get(field_name)
        if _is_sequence(value):
            values.extend(value)
        elif value is not None:
            values.append(value)
    return values


def _dedupe_strings(values: Any) -> list[str]:
    distinct: dict[str, str] = {}
    for value in values:
        preserved = _normalize_preserved_text(value)
        normalized = _normalize_text(preserved)
        if normalized and (
            normalized not in distinct or preserved < distinct[normalized]
        ):
            distinct[normalized] = preserved
    return [
        distinct[key]
        for key in sorted(distinct, key=lambda item: (item, distinct[item]))
    ]


def _dedupe_identifiers(values: Any) -> list[str]:
    distinct = {
        preserved
        for value in values
        if (preserved := _normalize_preserved_text(value))
    }
    return sorted(distinct, key=lambda item: (_normalize_text(item), item))


def _dedupe_values(values: Any) -> list[Any]:
    distinct: dict[str, Any] = {}
    for value in values:
        if value is None or value == "":
            continue
        key = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        distinct[key] = copy.deepcopy(value)
    return [distinct[key] for key in sorted(distinct)]


def _normalize_text(value: Any) -> str:
    preserved = _normalize_preserved_text(value)
    return re.sub(r"\s+", " ", preserved).strip().casefold()


def _normalize_code(value: Any) -> str:
    return re.sub(r"\s+", "", _normalize_text(value))


def _normalize_group_key(value: Any) -> str:
    return re.sub(r"\s+", " ", _normalize_preserved_text(value)).strip()


def _normalize_group_code(value: Any) -> str:
    return re.sub(r"\s+", "", _normalize_preserved_text(value))


def _normalize_preserved_text(value: Any) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def _tokens(value: str) -> list[str]:
    return _TOKEN_RE.findall(value)


def _required_text(value: Any, field: str) -> str:
    preserved = _normalize_preserved_text(value)
    if not preserved:
        raise ValueError(f"{field} must be a non-empty string")
    return preserved


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )

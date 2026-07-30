"""Versioned input contract helpers for the USTC course planner.

The v2 normalizer is intentionally additive: it preserves v1 fields and adds
explicit v2 defaults without inferring training-plan meaning from course names,
tags, or workload settings.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any


SCHEMA_VERSION = "2.0"
CAMPUSES = {"east", "west", "central", "high_tech", "remote", "unknown"}
CONFIDENCE_LEVELS = {"high", "medium", "low"}
REQUIREMENT_TYPES = {"course", "group", "credit_bucket"}
AUDIT_ASSESSMENT_STATUSES = {"not_assessable", "provisional", "assessed"}
AUDIT_ASSESSMENT_FIELDS = (
    "status",
    "training_requirements_present",
    "transcript_provided",
    "needs_confirmation_count",
    "claim_ceiling",
)
AUDIT_CLAIM_CEILING = "planning_aid_not_official_graduation_audit"
REQUIRED_TOP_LEVEL = {
    "student_profile",
    "existing_courses",
    "candidate_courses",
    "training_requirements",
    "substitution_relations",
    "preferences",
    "settings",
    "constraints",
}

DEFAULT_TARGET_CREDITS = {"min": None, "preferred": None, "max": None}
DEFAULT_CONSTRAINTS = {
    "must_include": [],
    "must_exclude": [],
    "allowed_campuses": [],
    "max_conflict_units": None,
    "max_simultaneous_overlaps": None,
    "avoid_time_windows": [],
    "desired_free_days": [],
}


def canonical_course_code(value: Any) -> str:
    """Return the deterministic base-code representation used by v2."""
    compact = re.sub(r"[^0-9A-Za-z.]", "", str(value or "")).upper()
    return compact.split(".", 1)[0]


def normalize_to_v2(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep-copied, deterministic v1/v2-compatible v2 object."""
    if not isinstance(data, Mapping):
        raise TypeError("planner input must be an object")

    normalized = copy.deepcopy(dict(data))
    normalized["schema_version"] = SCHEMA_VERSION
    normalized.setdefault("student_profile", {})
    normalized.setdefault("existing_courses", [])
    normalized.setdefault("candidate_courses", [])
    normalized.setdefault("training_requirements", [])
    normalized.setdefault("substitution_relations", [])
    normalized.setdefault("preferences", {})

    settings = normalized.get("settings")
    if isinstance(settings, Mapping):
        settings = copy.deepcopy(dict(settings))
        if "target_credits" not in settings:
            settings["target_credits"] = copy.deepcopy(DEFAULT_TARGET_CREDITS)
        elif isinstance(settings.get("target_credits"), Mapping):
            target = settings["target_credits"]
            target_credits = {
                key: copy.deepcopy(target.get(key))
                for key in ("min", "preferred", "max")
            }
            settings["target_credits"] = target_credits
        normalized["settings"] = settings

    constraints = normalized.get("constraints")
    if "constraints" not in normalized:
        normalized_constraints = copy.deepcopy(DEFAULT_CONSTRAINTS)
        original_constraint_keys: set[str] = set()
    elif isinstance(constraints, Mapping):
        normalized_constraints = copy.deepcopy(DEFAULT_CONSTRAINTS)
        normalized_constraints.update(copy.deepcopy(dict(constraints)))
        original_constraint_keys = set(constraints)
    else:
        normalized_constraints = constraints
        original_constraint_keys = set()
    if (
        isinstance(normalized_constraints, Mapping)
        and "max_conflict_units" not in original_constraint_keys
        and isinstance(settings, Mapping)
        and settings.get("allow_conflicts") is False
    ):
        normalized_constraints["max_conflict_units"] = 0
    normalized["constraints"] = normalized_constraints

    for collection_name in ("existing_courses", "candidate_courses"):
        courses = normalized.get(collection_name)
        if isinstance(courses, list):
            normalized[collection_name] = [
                normalize_course(course) if isinstance(course, Mapping) else course
                for course in courses
            ]

    requirements = normalized.get("training_requirements")
    if isinstance(requirements, list):
        normalized["training_requirements"] = [
            normalize_training_requirement(requirement)
            if isinstance(requirement, Mapping)
            else requirement
            for requirement in requirements
        ]

    relations = normalized.get("substitution_relations")
    if isinstance(relations, list):
        normalized["substitution_relations"] = [
            normalize_substitution_relation(relation)
            if isinstance(relation, Mapping)
            else relation
            for relation in relations
        ]
    return normalized


def normalize_v1_to_v2(data: Mapping[str, Any]) -> dict[str, Any]:
    """Compatibility alias with an explicit migration-oriented name."""
    return normalize_to_v2(data)


def normalize_planner_data(data: Mapping[str, Any]) -> dict[str, Any]:
    """Compatibility alias for callers that do not know the source version."""
    return normalize_to_v2(data)


def normalize_course(course: Mapping[str, Any]) -> dict[str, Any]:
    normalized = copy.deepcopy(dict(course))
    course_code = normalized.get("course_code") or normalized.get("code") or ""
    base_code = normalized.get("base_course_code") or canonical_course_code(course_code)
    normalized["base_course_code"] = canonical_course_code(base_code)
    normalized.setdefault(
        "section_group",
        normalized["base_course_code"] or str(normalized.get("id", "")),
    )
    normalized.setdefault("prerequisites", [])
    normalized.setdefault("offering_unit", None)
    normalized.setdefault("course_level", None)
    normalized.setdefault("semantic_tags", [])
    source = normalized.get("source") or "unknown"
    normalized["source"] = source
    provenance = normalized.get("provenance")
    if provenance is None:
        normalized["provenance"] = [] if source == "unknown" else [{"source": source}]
    elif isinstance(provenance, Mapping):
        normalized["provenance"] = [copy.deepcopy(dict(provenance))]
    normalized.setdefault("confidence", "low")
    return normalized


def normalize_training_requirement(requirement: Mapping[str, Any]) -> dict[str, Any]:
    normalized = copy.deepcopy(dict(requirement))
    raw_codes = (
        normalized.get("course_codes")
        or normalized.get("eligible_course_codes")
        or normalized.get("courses")
        or []
    )
    if isinstance(raw_codes, str):
        raw_codes = [raw_codes]
    if not isinstance(raw_codes, list):
        raw_codes = []
    if normalized.get("course_code"):
        raw_codes = [normalized["course_code"], *raw_codes]
    course_codes = _unique_nonempty(canonical_course_code(code) for code in raw_codes)

    requirement_type = (
        normalized.get("requirement_type")
        or normalized.get("type")
        or normalized.get("kind")
    )
    if requirement_type is None:
        requirement_type = "course" if normalized.get("course_code") or normalized.get("course_name") else "credit_bucket"
    normalized["requirement_type"] = requirement_type
    if course_codes:
        normalized["course_codes"] = course_codes
        if requirement_type == "course":
            normalized["course_code"] = course_codes[0]
    else:
        normalized.setdefault("course_codes", [])
    normalized.setdefault("required", False)
    normalized["required_credits"] = copy.deepcopy(
        normalized.get("required_credits", normalized.get("credits", 0))
    )

    term_sensitivity = normalized.get("term_sensitivity")
    if term_sensitivity is None:
        term_sensitivity = {}
        if normalized.get("recommended_term") is not None:
            term_sensitivity["recommended_term"] = normalized["recommended_term"]
        if normalized.get("required_by_term") is not None:
            term_sensitivity["required_by_term"] = normalized["required_by_term"]
        if normalized.get("applies_to_terms") is not None:
            term_sensitivity["applies_to_terms"] = copy.deepcopy(normalized["applies_to_terms"])
    normalized["term_sensitivity"] = copy.deepcopy(term_sensitivity)
    return normalized


def normalize_substitution_relation(relation: Mapping[str, Any]) -> dict[str, Any]:
    normalized = copy.deepcopy(dict(relation))
    normalized["source_course_code"] = canonical_course_code(
        normalized.get("source_course_code")
        or normalized.get("requirement_course_code")
        or normalized.get("from_course_code")
    )
    normalized["target_course_code"] = canonical_course_code(
        normalized.get("target_course_code")
        or normalized.get("substitute_course_code")
        or normalized.get("to_course_code")
    )
    normalized.setdefault("source", None)
    normalized.setdefault("confidence", "low")
    normalized["confirmed_by_user"] = bool(normalized.get("confirmed_by_user", False))
    return normalized


def validate_v2(data: Any) -> list[dict[str, str]]:
    """Return stable JSON-friendly validation issues with exact field paths."""
    errors: list[dict[str, str]] = []
    if not isinstance(data, Mapping):
        return [_issue("$", "type", "must be an object")]

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(_issue("schema_version", "value", f"must equal {SCHEMA_VERSION!r}"))
    for field in sorted(REQUIRED_TOP_LEVEL - set(data)):
        errors.append(_issue(field, "required", "is required"))

    for field in ("student_profile", "preferences", "settings", "constraints"):
        if field in data and not isinstance(data.get(field), Mapping):
            errors.append(_issue(field, "type", "must be an object"))
    for field in (
        "existing_courses",
        "candidate_courses",
        "training_requirements",
        "substitution_relations",
    ):
        if field in data and not isinstance(data.get(field), list):
            errors.append(_issue(field, "type", "must be a list"))

    _validate_settings(data.get("settings"), errors)
    _validate_constraints(data.get("constraints"), errors)

    for collection_name in ("existing_courses", "candidate_courses"):
        courses = data.get(collection_name)
        if isinstance(courses, list):
            for index, course in enumerate(courses):
                _validate_course(course, f"{collection_name}[{index}]", errors)

    requirements = data.get("training_requirements")
    if isinstance(requirements, list):
        for index, requirement in enumerate(requirements):
            _validate_requirement(requirement, f"training_requirements[{index}]", errors)

    relations = data.get("substitution_relations")
    if isinstance(relations, list):
        for index, relation in enumerate(relations):
            _validate_relation(relation, f"substitution_relations[{index}]", errors)
    return errors


def normalize_and_validate(data: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    normalized = normalize_to_v2(data)
    return normalized, validate_v2(normalized)


def validate_planner_data(data: Any) -> list[dict[str, str]]:
    """Compatibility alias for callers using a generic validator name."""
    return validate_v2(data)


def format_validation_errors(errors: list[Mapping[str, str]]) -> list[str]:
    """Format structured issues for CLI or legacy list-of-string consumers."""
    return [
        f"{error.get('path', '$')}: {error.get('message', 'is invalid')}"
        for error in errors
    ]


def _validate_settings(settings: Any, errors: list[dict[str, str]]) -> None:
    if not isinstance(settings, Mapping):
        return
    target = settings.get("target_credits")
    if not isinstance(target, Mapping):
        errors.append(_issue("settings.target_credits", "type", "must be an object"))
        return
    for key in ("min", "preferred", "max"):
        path = f"settings.target_credits.{key}"
        if key not in target:
            errors.append(_issue(path, "required", "is required"))
        elif target[key] is not None and not _is_nonnegative_number(target[key]):
            errors.append(_issue(path, "type", "must be a non-negative number or null"))
    numeric = {key: target.get(key) for key in ("min", "preferred", "max")}
    if _is_number(numeric["min"]) and _is_number(numeric["preferred"]) and numeric["min"] > numeric["preferred"]:
        errors.append(_issue("settings.target_credits", "order", "must satisfy min <= preferred"))
    if _is_number(numeric["preferred"]) and _is_number(numeric["max"]) and numeric["preferred"] > numeric["max"]:
        errors.append(_issue("settings.target_credits", "order", "must satisfy preferred <= max"))
    if _is_number(numeric["min"]) and _is_number(numeric["max"]) and numeric["min"] > numeric["max"]:
        errors.append(_issue("settings.target_credits", "order", "must satisfy min <= max"))


def _validate_constraints(constraints: Any, errors: list[dict[str, str]]) -> None:
    if not isinstance(constraints, Mapping):
        return
    for key in DEFAULT_CONSTRAINTS:
        if key not in constraints:
            errors.append(_issue(f"constraints.{key}", "required", "is required"))
    for key in ("must_include", "must_exclude"):
        value = constraints.get(key)
        if not _is_string_list(value):
            errors.append(_issue(f"constraints.{key}", "type", "must be a list of non-empty strings"))
    if _is_string_list(constraints.get("must_include")) and _is_string_list(constraints.get("must_exclude")):
        overlap = sorted(set(constraints["must_include"]) & set(constraints["must_exclude"]))
        if overlap:
            errors.append(
                _issue(
                    "constraints",
                    "conflict",
                    f"must_include and must_exclude overlap: {', '.join(overlap)}",
                )
            )

    campuses = constraints.get("allowed_campuses")
    if not isinstance(campuses, list) or not all(item in CAMPUSES for item in campuses):
        errors.append(
            _issue(
                "constraints.allowed_campuses",
                "value",
                f"must be a list containing only {sorted(CAMPUSES)}",
            )
        )
    for key in ("max_conflict_units", "max_simultaneous_overlaps"):
        value = constraints.get(key)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            errors.append(_issue(f"constraints.{key}", "type", "must be a non-negative integer or null"))

    windows = constraints.get("avoid_time_windows")
    if not isinstance(windows, list):
        errors.append(_issue("constraints.avoid_time_windows", "type", "must be a list"))
    else:
        for index, window in enumerate(windows):
            prefix = f"constraints.avoid_time_windows[{index}]"
            if not isinstance(window, Mapping):
                errors.append(_issue(prefix, "type", "must be an object"))
                continue
            weekday = window.get("weekday")
            if not isinstance(weekday, int) or isinstance(weekday, bool) or not 1 <= weekday <= 7:
                errors.append(_issue(f"{prefix}.weekday", "value", "must be an integer from 1 to 7"))
            periods = window.get("periods")
            if not isinstance(periods, list) or not periods or not all(
                isinstance(period, int) and not isinstance(period, bool) and 1 <= period <= 13
                for period in periods
            ):
                errors.append(_issue(f"{prefix}.periods", "value", "must contain integers from 1 to 13"))

    free_days = constraints.get("desired_free_days")
    if not isinstance(free_days, list) or not all(
        isinstance(day, int) and not isinstance(day, bool) and 1 <= day <= 7
        for day in free_days
    ):
        errors.append(_issue("constraints.desired_free_days", "value", "must contain integers from 1 to 7"))


def _validate_course(course: Any, prefix: str, errors: list[dict[str, str]]) -> None:
    if not isinstance(course, Mapping):
        errors.append(_issue(prefix, "type", "must be an object"))
        return
    for key in ("id", "course_name"):
        if not isinstance(course.get(key), str) or not course.get(key).strip():
            errors.append(_issue(f"{prefix}.{key}", "required", "must be a non-empty string"))
    for key in ("base_course_code", "section_group"):
        if not isinstance(course.get(key), str) or not course.get(key).strip():
            errors.append(_issue(f"{prefix}.{key}", "required", "must be a non-empty string"))
    for key in ("prerequisites", "semantic_tags"):
        if not _is_string_list(course.get(key)):
            errors.append(_issue(f"{prefix}.{key}", "type", "must be a list of non-empty strings"))
    for key in ("offering_unit", "course_level"):
        if course.get(key) is not None and not isinstance(course.get(key), (str, int)):
            errors.append(_issue(f"{prefix}.{key}", "type", "must be a string, integer, or null"))
    if not isinstance(course.get("source"), str) or not course.get("source").strip():
        errors.append(_issue(f"{prefix}.source", "required", "must be a non-empty string"))
    if course.get("confidence") not in CONFIDENCE_LEVELS:
        errors.append(_issue(f"{prefix}.confidence", "value", f"must be one of {sorted(CONFIDENCE_LEVELS)}"))
    provenance = course.get("provenance")
    if not isinstance(provenance, list) or not all(isinstance(item, Mapping) for item in provenance):
        errors.append(_issue(f"{prefix}.provenance", "type", "must be a list of objects"))


def _validate_requirement(requirement: Any, prefix: str, errors: list[dict[str, str]]) -> None:
    if not isinstance(requirement, Mapping):
        errors.append(_issue(prefix, "type", "must be an object"))
        return
    if not isinstance(requirement.get("id"), str) or not requirement.get("id").strip():
        errors.append(_issue(f"{prefix}.id", "required", "must be a non-empty string"))
    requirement_type = requirement.get("requirement_type")
    if requirement_type not in REQUIREMENT_TYPES:
        errors.append(_issue(f"{prefix}.requirement_type", "value", f"must be one of {sorted(REQUIREMENT_TYPES)}"))
    if not isinstance(requirement.get("required"), bool):
        errors.append(_issue(f"{prefix}.required", "type", "must be a boolean"))
    if not _is_nonnegative_number(requirement.get("required_credits")):
        errors.append(_issue(f"{prefix}.required_credits", "type", "must be a non-negative number"))
    codes = requirement.get("course_codes")
    if not _is_string_list(codes):
        errors.append(_issue(f"{prefix}.course_codes", "type", "must be a list of non-empty strings"))
        codes = []
    if requirement_type == "course" and not codes and not requirement.get("course_name"):
        errors.append(_issue(prefix, "identity", "course requirements need course_codes or course_name"))
    if requirement_type in {"group", "credit_bucket"} and not codes:
        errors.append(
            _issue(
                f"{prefix}.course_codes",
                "membership",
                "group and credit_bucket requirements need explicit course_codes",
            )
        )
    term_sensitivity = requirement.get("term_sensitivity")
    if not isinstance(term_sensitivity, Mapping):
        errors.append(_issue(f"{prefix}.term_sensitivity", "type", "must be an object"))
    elif "applies_to_terms" in term_sensitivity and not _is_string_list(term_sensitivity["applies_to_terms"]):
        errors.append(_issue(f"{prefix}.term_sensitivity.applies_to_terms", "type", "must be a list of strings"))


def _validate_relation(relation: Any, prefix: str, errors: list[dict[str, str]]) -> None:
    if not isinstance(relation, Mapping):
        errors.append(_issue(prefix, "type", "must be an object"))
        return
    for key in ("source_course_code", "target_course_code"):
        if not isinstance(relation.get(key), str) or not relation.get(key).strip():
            errors.append(_issue(f"{prefix}.{key}", "required", "must be a non-empty string"))
    if relation.get("confidence") not in CONFIDENCE_LEVELS:
        errors.append(_issue(f"{prefix}.confidence", "value", f"must be one of {sorted(CONFIDENCE_LEVELS)}"))
    if not isinstance(relation.get("confirmed_by_user"), bool):
        errors.append(_issue(f"{prefix}.confirmed_by_user", "type", "must be a boolean"))
    source = relation.get("source")
    if source is not None and not isinstance(source, (str, Mapping, list)):
        errors.append(_issue(f"{prefix}.source", "type", "must be a string, object, list, or null"))


def _issue(path: str, code: str, message: str) -> dict[str, str]:
    return {"path": path, "code": code, "message": message}


def _unique_nonempty(values: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value and value not in seen:
            result.append(value)
            seen.add(value)
    return result


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_nonnegative_number(value: Any) -> bool:
    return _is_number(value) and value >= 0


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, str) and bool(item.strip())
        for item in value
    )

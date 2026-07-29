#!/usr/bin/env python3
"""Assemble planner input from separate, auditable local source files."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import planner_core
from ingest_catalog_excel import CatalogIngestionError, load_catalog_with_report


class PlannerSourceError(ValueError):
    """Raised when source files cannot be assembled without ambiguous ownership."""


REQUEST_FIELDS = ("student_profile", "preferences", "settings", "constraints")
_COURSE_COLLECTION_KEYS = {
    "catalog": ("candidate_courses", "courses"),
    "existing_schedule": ("existing_courses", "courses"),
}
_SUBSTITUTION_KEYS = ("substitution_relations", "substitutions", "relations")
_TRANSCRIPT_KEYS = ("completed_courses", "learned_courses", "courses")
_STRUCTURED_SUFFIXES = {".json", ".yaml", ".yml"}


def load_request(path: str | Path) -> dict[str, Any]:
    """Load and validate the user-owned request portion of planner input."""
    loaded = _load_structured(path, "request")
    if not isinstance(loaded, Mapping):
        raise PlannerSourceError("request must be a JSON/YAML object")

    disallowed = sorted(set(loaded) - set(REQUEST_FIELDS))
    if disallowed:
        field = disallowed[0]
        raise PlannerSourceError(
            f"request.{field} is not allowed; request may only contain "
            "student_profile, preferences, settings, constraints"
        )

    request = copy.deepcopy(dict(loaded))
    for field in REQUEST_FIELDS:
        if field in request and not isinstance(request[field], Mapping):
            raise PlannerSourceError(f"request.{field} must be an object")

    settings = request.get("settings")
    target = settings.get("target_credits") if isinstance(settings, Mapping) else None
    if not isinstance(target, Mapping):
        raise PlannerSourceError("request.settings.target_credits must be an object")
    target_values = [target.get(key) for key in ("min", "preferred", "max")]
    if not any(_is_nonempty(value) for value in target_values):
        raise PlannerSourceError(
            "request.settings.target_credits must contain at least one non-empty "
            "value among min, preferred, max"
        )
    return request


def assemble_planner_input(
    catalog_path: str | Path,
    request_path: str | Path,
    existing_schedule_path: str | Path | None = None,
    substitutions_path: str | Path | None = None,
    transcript_path: str | Path | None = None,
    *,
    catalog_sheet: str | None = None,
    existing_schedule_sheet: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return assembled planner input and a deterministic source report.

    The first five parameters remain positional so a caller can build the new
    source mode without changing the existing normalized-input positional path.
    """
    request = load_request(request_path)
    candidate_courses, catalog_report = _load_course_collection(
        catalog_path,
        "catalog",
        sheet=catalog_sheet,
    )

    if existing_schedule_path is None:
        existing_courses: list[dict[str, Any]] = []
        existing_report = _missing_source_report("existing_schedule")
    else:
        existing_courses, existing_report = _load_course_collection(
            existing_schedule_path,
            "existing_schedule",
            sheet=existing_schedule_sheet,
        )

    if substitutions_path is None:
        substitutions: list[dict[str, Any]] = []
        substitutions_report = _missing_source_report("substitutions")
    else:
        substitutions, substitutions_report = _load_substitutions(substitutions_path)

    transcript_provided = transcript_path is not None
    transcript: Any = None
    if transcript_provided:
        transcript, transcript_report = _load_transcript(transcript_path)
    else:
        transcript_report = _missing_source_report("transcript")

    planner_input: dict[str, Any] = {
        "schema_version": "2.0",
        "student_profile": copy.deepcopy(dict(request.get("student_profile", {}))),
        "existing_courses": existing_courses,
        "candidate_courses": candidate_courses,
        "training_requirements": [],
        "substitution_relations": substitutions,
        "preferences": copy.deepcopy(dict(request.get("preferences", {}))),
        "settings": copy.deepcopy(dict(request["settings"])),
        "constraints": copy.deepcopy(dict(request.get("constraints", {}))),
    }
    if transcript_provided:
        planner_input["transcript"] = transcript

    request_report = _structured_source_report(
        "request",
        request_path,
        count=len(request),
    )
    sources = {
        "request": request_report,
        "catalog": catalog_report,
        "existing_schedule": existing_report,
        "substitutions": substitutions_report,
        "transcript": transcript_report,
    }
    report = {
        "schema_version": "1.0",
        "source_counts": {
            "catalog": len(candidate_courses),
            "existing_schedule": len(existing_courses),
            "substitutions": len(substitutions),
            "transcript": _transcript_count(transcript) if transcript_provided else 0,
        },
        "sources": sources,
        "warnings": _aggregate_warnings(sources),
    }
    return planner_input, report


def _load_course_collection(
    path: str | Path,
    label: str,
    *,
    sheet: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in {".csv", ".xlsx"}:
        try:
            loaded_report = load_catalog_with_report(source, sheet=sheet)
        except (CatalogIngestionError, OSError) as exc:
            raise PlannerSourceError(f"{label}: {exc}") from exc
        courses = _validate_object_list(
            loaded_report["courses"],
            f"{label}.courses",
        )
        report = {
            "path": str(source.resolve()),
            "format": suffix.lstrip("."),
            "provided": True,
            "count": len(courses),
            "available_sheets": list(loaded_report["available_sheets"]),
            "selected_sheet": loaded_report["selected_sheet"],
            "skipped_sheets": copy.deepcopy(loaded_report["skipped_sheets"]),
            "warnings": list(loaded_report["warnings"]),
        }
        return courses, report

    if sheet is not None:
        raise PlannerSourceError(
            f"{label}: worksheet selection is only valid for .xlsx input"
        )
    loaded = _load_structured(source, label)
    courses = _extract_list_collection(
        loaded,
        label,
        _COURSE_COLLECTION_KEYS[label],
    )
    return courses, _structured_source_report(label, source, count=len(courses))


def _load_substitutions(
    path: str | Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    loaded = _load_structured(path, "substitutions")
    substitutions = _extract_list_collection(
        loaded,
        "substitutions",
        _SUBSTITUTION_KEYS,
    )
    return substitutions, _structured_source_report(
        "substitutions",
        path,
        count=len(substitutions),
    )


def _load_transcript(path: str | Path) -> tuple[Any, dict[str, Any]]:
    loaded = _load_structured(path, "transcript")
    if isinstance(loaded, Mapping):
        for key in _TRANSCRIPT_KEYS:
            if key in loaded and not isinstance(loaded[key], list):
                raise PlannerSourceError(f"transcript.{key} must be a list")
        transcript = copy.deepcopy(dict(loaded))
    elif isinstance(loaded, list):
        _validate_object_list(loaded, "transcript")
        transcript = copy.deepcopy(loaded)
    else:
        raise PlannerSourceError(
            "transcript must be an object or a list of course objects"
        )
    return transcript, _structured_source_report(
        "transcript",
        path,
        count=_transcript_count(transcript),
    )


def _load_structured(path: str | Path, label: str) -> Any:
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix not in _STRUCTURED_SUFFIXES:
        expected = ".json, .yaml, or .yml"
        raise PlannerSourceError(
            f"{label}: unsupported format {suffix or '(missing)'}; expected {expected}"
        )
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise PlannerSourceError(f"{label}: cannot read source file: {exc}") from exc

    if suffix == ".json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise PlannerSourceError(
                f"{label}: invalid JSON at line {exc.lineno}, column {exc.colno}"
            ) from exc

    if planner_core.yaml is None:
        raise PlannerSourceError(f"{label}: PyYAML is required to read YAML input")
    try:
        return planner_core.yaml.safe_load(text)
    except planner_core.yaml.YAMLError as exc:
        raise PlannerSourceError(f"{label}: invalid YAML") from exc


def _extract_list_collection(
    loaded: Any,
    label: str,
    keys: Sequence[str],
) -> list[dict[str, Any]]:
    if isinstance(loaded, list):
        return _validate_object_list(loaded, label)
    if not isinstance(loaded, Mapping):
        raise PlannerSourceError(
            f"{label} must be a list or an object containing one course collection"
        )

    present = [key for key in keys if key in loaded]
    if len(present) != 1:
        expected = ", ".join(keys)
        if present:
            found = ", ".join(present)
            raise PlannerSourceError(
                f"{label} contains multiple collection fields: {found}; expected one of {expected}"
            )
        raise PlannerSourceError(
            f"{label} must contain exactly one collection field: {expected}"
        )
    key = present[0]
    value = loaded[key]
    if not isinstance(value, list):
        raise PlannerSourceError(f"{label}.{key} must be a list")
    return _validate_object_list(value, f"{label}.{key}")


def _validate_object_list(value: list[Any], path: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise PlannerSourceError(f"{path}[{index}] must be an object")
        result.append(copy.deepcopy(dict(item)))
    return result


def _structured_source_report(
    label: str,
    path: str | Path,
    *,
    count: int,
) -> dict[str, Any]:
    source = Path(path)
    return {
        "path": str(source.resolve()),
        "format": source.suffix.lower().lstrip("."),
        "provided": True,
        "count": count,
        "available_sheets": [],
        "selected_sheet": None,
        "skipped_sheets": [],
        "warnings": [],
    }


def _missing_source_report(label: str) -> dict[str, Any]:
    return {
        "path": None,
        "format": None,
        "provided": False,
        "count": 0,
        "available_sheets": [],
        "selected_sheet": None,
        "skipped_sheets": [],
        "warnings": [],
    }


def _aggregate_warnings(
    sources: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, str]]:
    warnings: list[dict[str, str]] = []
    for source_name, report in sources.items():
        for message in report.get("warnings", []):
            warnings.append({"source": source_name, "message": str(message)})
    return warnings


def _transcript_count(transcript: Any) -> int:
    if isinstance(transcript, Mapping):
        for key in _TRANSCRIPT_KEYS:
            value = transcript.get(key)
            if isinstance(value, list):
                return len(value)
        return 0
    if isinstance(transcript, list):
        return len(transcript)
    return 0


def _is_nonempty(value: Any) -> bool:
    return value is not None and not (
        isinstance(value, str) and not value.strip()
    )

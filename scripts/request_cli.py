#!/usr/bin/env python3
"""Resolve request-file and direct CLI inputs into one auditable request."""

from __future__ import annotations

import argparse
import copy
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import planner_schema
import planner_sources


TARGET_PATH = "settings.target_credits"
CAMPUS_PATH = "constraints.allowed_campuses"
MUST_INCLUDE_PATH = "constraints.must_include"
MUST_EXCLUDE_PATH = "constraints.must_exclude"
CONFLICT_PATHS = (
    "settings.allow_conflicts",
    "constraints.max_conflict_units",
    "constraints.max_simultaneous_overlaps",
)
_TARGET_KEYS = ("min", "preferred", "max")


class RequestCLIArgumentError(ValueError):
    """Raised when direct request flags form an invalid CLI request."""


@dataclass(frozen=True)
class RequestResolution:
    """Final request plus the source-report entry describing its ownership."""

    request: dict[str, Any]
    source_entry: dict[str, Any]
    overrides: tuple[str, ...]


class _TrackedStoreAction(argparse.Action):
    """Store one scalar flag and remember its JSON ownership path."""

    def __init__(self, *args: Any, override_paths: tuple[str, ...], **kwargs: Any):
        self.override_paths = override_paths
        super().__init__(*args, **kwargs)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        seen = set(getattr(namespace, "_request_seen_scalar_flags", ()))
        if self.dest in seen:
            raise argparse.ArgumentError(
                self,
                f"{option_string or self.dest} may be specified only once",
            )
        seen.add(self.dest)
        setattr(namespace, "_request_seen_scalar_flags", seen)
        setattr(namespace, self.dest, values)
        _record_override_paths(namespace, self.override_paths)


class _TrackedAppendAction(argparse.Action):
    """Append a repeatable flag and remember its JSON ownership path."""

    def __init__(self, *args: Any, override_paths: tuple[str, ...], **kwargs: Any):
        self.override_paths = override_paths
        super().__init__(*args, **kwargs)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        current = list(getattr(namespace, self.dest, None) or [])
        current.append(values)
        setattr(namespace, self.dest, current)
        _record_override_paths(namespace, self.override_paths)


def add_request_arguments(parser: argparse.ArgumentParser) -> None:
    """Add v0.4 direct request arguments to the pipeline parser."""
    parser.add_argument(
        "--target-credits",
        type=_target_number,
        action=_TrackedStoreAction,
        override_paths=(TARGET_PATH,),
        help="Exact target credits (sets min, preferred, and max).",
    )
    parser.add_argument(
        "--target-min",
        type=_target_number,
        action=_TrackedStoreAction,
        override_paths=(TARGET_PATH,),
        help="Minimum target credits.",
    )
    parser.add_argument(
        "--target-preferred",
        type=_target_number,
        action=_TrackedStoreAction,
        override_paths=(TARGET_PATH,),
        help="Preferred target credits.",
    )
    parser.add_argument(
        "--target-max",
        type=_target_number,
        action=_TrackedStoreAction,
        override_paths=(TARGET_PATH,),
        help="Maximum target credits.",
    )
    parser.add_argument(
        "--campus",
        choices=sorted(planner_schema.CAMPUSES),
        action=_TrackedAppendAction,
        override_paths=(CAMPUS_PATH,),
        help="Allowed campus; repeat to allow more than one.",
    )
    parser.add_argument(
        "--must-include",
        action=_TrackedAppendAction,
        override_paths=(MUST_INCLUDE_PATH,),
        help="Required course identifier; repeat for multiple courses.",
    )
    parser.add_argument(
        "--must-exclude",
        action=_TrackedAppendAction,
        override_paths=(MUST_EXCLUDE_PATH,),
        help="Excluded course identifier; repeat for multiple courses.",
    )
    parser.add_argument(
        "--conflict-policy",
        choices=("none", "allow"),
        action=_TrackedStoreAction,
        override_paths=CONFLICT_PATHS,
        help="Direct conflict policy. CLI-only requests default to none.",
    )


def direct_request_flags_present(args: argparse.Namespace) -> bool:
    """Return whether any direct request flag was supplied."""
    return any(
        getattr(args, name, None) is not None
        for name in (
            "target_credits",
            "target_min",
            "target_preferred",
            "target_max",
            "campus",
            "must_include",
            "must_exclude",
            "conflict_policy",
        )
    )


def direct_target_flags_present(args: argparse.Namespace) -> bool:
    """Return whether an exact or ranged target flag was supplied."""
    return any(
        getattr(args, name, None) is not None
        for name in (
            "target_credits",
            "target_min",
            "target_preferred",
            "target_max",
        )
    )


def validate_direct_request_args(args: argparse.Namespace) -> None:
    """Validate direct flags without reading a request file."""
    exact = getattr(args, "target_credits", None)
    range_values = {
        "min": getattr(args, "target_min", None),
        "preferred": getattr(args, "target_preferred", None),
        "max": getattr(args, "target_max", None),
    }
    if exact is not None and any(value is not None for value in range_values.values()):
        raise RequestCLIArgumentError(
            "--target-credits is mutually exclusive with "
            "--target-min, --target-preferred, and --target-max"
        )
    for label, value in (
        ("--target-credits", exact),
        ("--target-min", range_values["min"]),
        ("--target-preferred", range_values["preferred"]),
        ("--target-max", range_values["max"]),
    ):
        if value is not None:
            _validate_direct_number(value, label)
    _validate_present_target_order(range_values, RequestCLIArgumentError)

    for destination, option in (
        ("must_include", "--must-include"),
        ("must_exclude", "--must-exclude"),
    ):
        values = getattr(args, destination, None)
        if values is not None and any(
            not isinstance(value, str) or not value.strip()
            for value in values
        ):
            raise RequestCLIArgumentError(
                f"{option} values must be non-empty strings"
            )
    campuses = getattr(args, "campus", None)
    if campuses is not None and any(
        campus not in planner_schema.CAMPUSES
        for campus in campuses
    ):
        raise RequestCLIArgumentError(
            "--campus values must use a supported campus identifier"
        )
    conflict_policy = getattr(args, "conflict_policy", None)
    if conflict_policy not in (None, "none", "allow"):
        raise RequestCLIArgumentError(
            "--conflict-policy must be none or allow"
        )


def resolve_request(args: argparse.Namespace) -> RequestResolution:
    """Load, overlay, and validate the final request for source mode."""
    validate_direct_request_args(args)
    request_path = getattr(args, "request", None)
    if request_path is None:
        request: dict[str, Any] = {}
    else:
        request = _load_request_base(request_path)

    has_direct_target = direct_target_flags_present(args)
    if has_direct_target:
        settings = _request_group(request, "settings")
        exact = getattr(args, "target_credits", None)
        if exact is not None:
            settings["target_credits"] = {
                "min": exact,
                "preferred": exact,
                "max": exact,
            }
        else:
            settings["target_credits"] = {
                "min": getattr(args, "target_min", None),
                "preferred": getattr(args, "target_preferred", None),
                "max": getattr(args, "target_max", None),
            }

    constraints = None
    for destination, field in (
        ("campus", "allowed_campuses"),
        ("must_include", "must_include"),
        ("must_exclude", "must_exclude"),
    ):
        values = getattr(args, destination, None)
        if values is not None:
            if constraints is None:
                constraints = _request_group(request, "constraints")
            constraints[field] = list(values)

    conflict_policy = getattr(args, "conflict_policy", None)
    if request_path is None and conflict_policy is None:
        conflict_policy = "none"
    if conflict_policy is not None:
        settings = _request_group(request, "settings")
        if constraints is None:
            constraints = _request_group(request, "constraints")
        if conflict_policy == "none":
            settings["allow_conflicts"] = False
            constraints["max_conflict_units"] = 0
            constraints["max_simultaneous_overlaps"] = 0
        else:
            settings["allow_conflicts"] = True
            constraints.pop("max_conflict_units", None)
            constraints.pop("max_simultaneous_overlaps", None)

    _validate_final_target(
        request,
        RequestCLIArgumentError if has_direct_target else planner_sources.PlannerSourceError,
    )
    direct_include_or_exclude = (
        getattr(args, "must_include", None) is not None
        or getattr(args, "must_exclude", None) is not None
    )
    _validate_include_exclude(
        request,
        overlap_error_type=(
            RequestCLIArgumentError
            if direct_include_or_exclude
            else planner_sources.PlannerSourceError
        ),
        reject_overlap=direct_include_or_exclude,
    )
    try:
        json.dumps(request, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise planner_sources.PlannerSourceError(
            f"request contains a value that cannot be written to JSON: {exc}"
        ) from exc

    overrides = tuple(_override_paths(args))
    return RequestResolution(
        request=copy.deepcopy(request),
        source_entry=_request_source_entry(
            request_path,
            request,
            overrides=overrides,
        ),
        overrides=overrides,
    )


def _load_request_base(path: str | Path) -> dict[str, Any]:
    loaded = planner_sources._load_structured(path, "request")
    if not isinstance(loaded, Mapping):
        raise planner_sources.PlannerSourceError(
            "request must be a JSON/YAML object"
        )
    disallowed = sorted(set(loaded) - set(planner_sources.REQUEST_FIELDS))
    if disallowed:
        field = disallowed[0]
        raise planner_sources.PlannerSourceError(
            f"request.{field} is not allowed; request may only contain "
            "student_profile, preferences, settings, constraints"
        )
    request = copy.deepcopy(dict(loaded))
    for field in planner_sources.REQUEST_FIELDS:
        if field in request and not isinstance(request[field], Mapping):
            raise planner_sources.PlannerSourceError(
                f"request.{field} must be an object"
            )
        if field in request:
            request[field] = copy.deepcopy(dict(request[field]))
    return request


def _request_group(request: dict[str, Any], field: str) -> dict[str, Any]:
    value = request.get(field)
    if value is None:
        value = {}
        request[field] = value
    if not isinstance(value, dict):
        raise planner_sources.PlannerSourceError(
            f"request.{field} must be an object"
        )
    return value


def _validate_final_target(
    request: Mapping[str, Any],
    error_type: type[ValueError],
) -> None:
    settings = request.get("settings")
    target = settings.get("target_credits") if isinstance(settings, Mapping) else None
    if not isinstance(target, Mapping):
        raise error_type("request.settings.target_credits must be an object")

    present: dict[str, int | float] = {}
    for key in _TARGET_KEYS:
        value = target.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or value < 0
        ):
            raise error_type(
                f"request.settings.target_credits.{key} must be a finite "
                "non-negative number or null"
            )
        present[key] = value
    if not present:
        raise error_type(
            "request.settings.target_credits must contain at least one valid "
            "value among min, preferred, max"
        )
    _validate_present_target_order(present, error_type)


def _validate_include_exclude(
    request: Mapping[str, Any],
    *,
    overlap_error_type: type[ValueError],
    reject_overlap: bool,
) -> None:
    constraints = request.get("constraints")
    if not isinstance(constraints, Mapping):
        return
    collections: dict[str, list[str]] = {}
    for key in ("must_include", "must_exclude"):
        value = constraints.get(key, [])
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in value
        ):
            raise planner_sources.PlannerSourceError(
                f"request.constraints.{key} must be a list of non-empty strings"
            )
        collections[key] = value
    if not reject_overlap:
        return
    overlap = sorted(
        set(collections["must_include"])
        & set(collections["must_exclude"])
    )
    if overlap:
        raise overlap_error_type(
            "must-include and must-exclude values overlap: "
            + ", ".join(overlap)
        )


def _validate_present_target_order(
    values: Mapping[str, int | float | None],
    error_type: type[ValueError],
) -> None:
    present = {
        key: value
        for key, value in values.items()
        if value is not None
    }
    comparisons = (
        ("min", "preferred"),
        ("preferred", "max"),
        ("min", "max"),
    )
    for left, right in comparisons:
        if (
            left in present
            and right in present
            and present[left] > present[right]
        ):
            raise error_type(
                "target credits must satisfy present values in "
                "min <= preferred <= max order"
            )


def _validate_direct_number(value: Any, label: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or value < 0
    ):
        raise RequestCLIArgumentError(
            f"{label} must be a finite non-negative number"
        )


def _target_number(value: str) -> int | float:
    try:
        numeric = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "must be a finite non-negative number"
        ) from exc
    if not math.isfinite(numeric) or numeric < 0:
        raise argparse.ArgumentTypeError(
            "must be a finite non-negative number"
        )
    return int(numeric) if numeric.is_integer() else numeric


def _record_override_paths(
    namespace: argparse.Namespace,
    paths: tuple[str, ...],
) -> None:
    ordered = list(getattr(namespace, "_request_override_order", ()))
    for path in paths:
        if path not in ordered:
            ordered.append(path)
    setattr(namespace, "_request_override_order", ordered)


def _override_paths(args: argparse.Namespace) -> list[str]:
    ordered = getattr(args, "_request_override_order", None)
    if ordered is not None:
        return list(ordered)
    paths: list[str] = []
    for present, owned_paths in (
        (direct_target_flags_present(args), (TARGET_PATH,)),
        (getattr(args, "campus", None) is not None, (CAMPUS_PATH,)),
        (
            getattr(args, "must_include", None) is not None,
            (MUST_INCLUDE_PATH,),
        ),
        (
            getattr(args, "must_exclude", None) is not None,
            (MUST_EXCLUDE_PATH,),
        ),
        (
            getattr(args, "conflict_policy", None) is not None,
            CONFLICT_PATHS,
        ),
    ):
        if present:
            for path in owned_paths:
                if path not in paths:
                    paths.append(path)
    return paths


def _request_source_entry(
    request_path: str | Path | None,
    request: Mapping[str, Any],
    *,
    overrides: tuple[str, ...],
) -> dict[str, Any]:
    if request_path is None:
        path = None
        source_format = "cli"
    else:
        source = Path(request_path)
        path = str(source.resolve())
        source_format = source.suffix.lower().lstrip(".")
    entry: dict[str, Any] = {
        "path": path,
        "format": source_format,
        "provided": True,
        "count": len(request),
        "available_sheets": [],
        "selected_sheet": None,
        "skipped_sheets": [],
        "warnings": [],
    }
    if request_path is not None and overrides:
        entry["overrides"] = list(overrides)
    return entry

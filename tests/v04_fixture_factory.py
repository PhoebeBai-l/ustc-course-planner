"""Deterministic, standard-library-only anonymous fixtures for v0.4 E2E tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable


WEEKS = [1, 2, 3, 4]


def _course(
    sequence: int,
    *,
    campus: str,
    weekday: int,
    periods: list[int],
) -> dict[str, Any]:
    prefix = "WEST" if campus == "west" else "EAST"
    course_code = f"ANON{sequence:04d}"
    location = f"{prefix}-ROOM-{sequence:02d}"
    return {
        "id": f"{course_code}-01",
        "course_code": course_code,
        "class_code": "01",
        "course_name": f"Anonymous Course {sequence}",
        "teacher": f"Anonymous Instructor {sequence}",
        "credits": 2,
        "hours": 32,
        "campus": campus,
        "location": location,
        "meetings": [
            {
                "weekday": weekday,
                "periods": periods,
                "weeks": WEEKS,
                "campus": campus,
                "location": location,
            }
        ],
        "locked": False,
        "replaceable": False,
        "source": "anonymous-synthetic-fixture",
        "confidence": "high",
    }


def catalog_fixture() -> dict[str, Any]:
    """Return a small catalog with feasible, conflicting, and campus-filtered choices."""
    return {
        "candidate_courses": [
            _course(1, campus="west", weekday=1, periods=[1, 2]),
            _course(2, campus="west", weekday=2, periods=[1, 2]),
            _course(3, campus="west", weekday=3, periods=[1, 2]),
            _course(4, campus="west", weekday=4, periods=[1, 2]),
            _course(5, campus="west", weekday=1, periods=[1, 2]),
            _course(6, campus="east", weekday=5, periods=[1, 2]),
        ]
    }


def _profile() -> dict[str, Any]:
    return {
        "planning_term": "2099-fall",
        "grade": "anonymous-cohort",
        "primary_plan": {
            "year": 2099,
            "department": "Anonymous Department",
            "major": "Anonymous Major",
        },
    }


def _preferences() -> dict[str, list[Any]]:
    return {
        "directions": [],
        "knowledge_points": [],
        "target_courses": [],
        "preferred_teachers": [],
        "avoid": [],
    }


def legacy_request_fixture() -> dict[str, Any]:
    """Return a request valid through the unchanged v0.3 source-file interface."""
    return {
        "student_profile": _profile(),
        "preferences": _preferences(),
        "settings": {
            "target_credits": {"min": 4, "preferred": 4, "max": 6},
            "allow_conflicts": False,
            "solver_candidate_limit": 64,
            "solver_beam_width": 64,
        },
        "constraints": {
            "must_include": [],
            "must_exclude": [],
            "allowed_campuses": ["west"],
            "avoid_time_windows": [],
        },
    }


def override_request_fixture() -> dict[str, Any]:
    """Return file values intentionally replaced by direct v0.4 CLI field groups."""
    return {
        "student_profile": _profile(),
        "preferences": _preferences(),
        "settings": {
            "target_credits": {"min": 2, "preferred": 2, "max": 2},
            "allow_conflicts": True,
            "solver_candidate_limit": 64,
            "solver_beam_width": 64,
        },
        "constraints": {
            "must_include": [],
            "must_exclude": [],
            "allowed_campuses": ["east"],
            "avoid_time_windows": [],
            "max_conflict_units": 8,
            "max_simultaneous_overlaps": 2,
        },
    }


def normalized_fixture() -> dict[str, Any]:
    """Return a self-contained normalized input for positional compatibility."""
    request = legacy_request_fixture()
    return {
        "schema_version": "2.0",
        "student_profile": request["student_profile"],
        "existing_courses": [],
        "candidate_courses": catalog_fixture()["candidate_courses"],
        "training_requirements": [],
        "substitution_relations": [],
        "transcript": {"completed_courses": []},
        "preferences": request["preferences"],
        "settings": request["settings"],
        "constraints": request["constraints"],
        "course_quality_signals": [],
    }


FIXTURE_BUILDERS: dict[str, Callable[[], dict[str, Any]]] = {
    "catalog.json": catalog_fixture,
    "normalized.json": normalized_fixture,
    "request-legacy.json": legacy_request_fixture,
    "request-overrides.json": override_request_fixture,
}


def fixture_bytes() -> dict[str, bytes]:
    """Render every fixture as stable UTF-8 JSON with LF endings and no BOM."""
    return {
        name: (
            json.dumps(builder(), ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        for name, builder in FIXTURE_BUILDERS.items()
    }


def write_fixture_set(output_dir: str | Path) -> list[Path]:
    """Write the complete fixture set inside an existing caller-owned directory."""
    directory = Path(output_dir)
    if not directory.is_dir():
        raise ValueError("output_dir must be an existing caller-provided directory")
    paths = []
    for name, payload in fixture_bytes().items():
        path = directory / name
        path.write_bytes(payload)
        paths.append(path)
    return paths


def deep_copy_fixture(name: str) -> dict[str, Any]:
    """Return a mutable copy without sharing nested state with factory constants."""
    try:
        builder = FIXTURE_BUILDERS[name]
    except KeyError as exc:
        raise ValueError(f"unknown fixture: {name}") from exc
    return copy.deepcopy(builder())

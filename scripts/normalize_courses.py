#!/usr/bin/env python3
"""Normalize imported course data into the USTC course planner contract."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import planner_core
from ingest_catalog_excel import CatalogIngestionError, load_catalog

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Normalize USTC course data into planner JSON.")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sheet", help="XLSX worksheet name. By default, scan for the first valid data sheet.")
    args = parser.parse_args(argv)

    try:
        loaded = load_raw(args.input, sheet=args.sheet)
        if isinstance(loaded, dict) and planner_core.REQUIRED_TOP_LEVEL.issubset(loaded):
            data = loaded
        elif isinstance(loaded, list):
            data = contract_from_course_list(loaded)
        else:
            if isinstance(loaded, dict) and "courses" in loaded and isinstance(loaded["courses"], list):
                data = contract_from_course_list(loaded["courses"])
            else:
                raise ValueError("input must be normalized contract JSON/YAML or a course list")
    except (CatalogIngestionError, KeyError, OSError, TypeError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 1

    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    Path(args.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote normalized data to {args.output}")
    return 0


def load_raw(path: str, sheet: str | None = None) -> Any:
    source = Path(path)
    if source.suffix.lower() in {".csv", ".xlsx"}:
        return load_catalog(source, sheet=sheet)
    if sheet is not None:
        raise ValueError("--sheet is only valid for .xlsx catalog input")
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() in {".yaml", ".yml"}:
        if yaml is None:
            raise RuntimeError("PyYAML is required to read YAML input")
        return yaml.safe_load(text)
    return json.loads(text)


def contract_from_course_list(courses: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "student_profile": {
            "primary_plan": {},
            "additional_plans": [],
        },
        "existing_courses": [],
        "candidate_courses": [normalize_course(course, index) for index, course in enumerate(courses, start=1)],
        "training_requirements": [],
        "substitution_relations": [],
        "preferences": {
            "directions": [],
            "knowledge_points": [],
            "target_courses": [],
            "preferred_teachers": [],
            "avoid": [],
        },
        "settings": {
            "allow_conflicts": True,
            "high_tech_adjacent_transfer": "ban",
            "workload_policy": "warn_only",
            "include_full_courses": True,
            "heavy_credit_threshold": 24,
            "max_rendered_versions": 10,
        },
    }


def normalize_course(course: dict[str, Any], index: int) -> dict[str, Any]:
    location = course.get("location", "")
    campus = course.get("campus") or planner_core.infer_campus(location)
    meetings = course.get("meetings")
    if not meetings:
        if course.get("weekday") is None or not course.get("periods") or not course.get("weeks"):
            raise ValueError(
                f"course {course.get('course_code') or course.get('course_name') or index} "
                "has no parseable meeting; refusing to invent a default time"
            )
        meetings = [
            {
                "weekday": course.get("weekday"),
                "periods": course.get("periods", []),
                "weeks": course.get("weeks", []),
                "location": location,
                "campus": campus,
                "raw_time": course.get("raw_time", ""),
            }
        ]
    normalized_meetings = [
        planner_core.normalize_meeting(meeting, fallback_location=location, fallback_campus=campus)
        for meeting in meetings
    ]
    course_code = course.get("course_code") or course.get("code") or f"COURSE{index:03d}"
    class_code = course.get("class_code") or course.get("section") or ""
    normalized = {
        "id": course.get("id") or "-".join(part for part in [course_code, class_code or str(index)] if part),
        "course_code": course_code,
        "class_code": class_code,
        "course_name": course.get("course_name") or course.get("name") or course_code,
        "teacher": course.get("teacher", ""),
        "credits": course.get("credits", 0),
        "hours": course.get("hours", 0),
        "course_type": course.get("course_type", "unknown"),
        "capacity": course.get("capacity"),
        "selected": course.get("selected"),
        "campus": campus,
        "location": location,
        "meetings": normalized_meetings,
        "locked": bool(course.get("locked", False)),
        "replaceable": bool(course.get("replaceable", False)),
        "source": course.get("source", "manual_import"),
        "confidence": course.get("confidence", "medium"),
    }
    if "source_record" in course:
        normalized["source_record"] = course["source_record"]
    return normalized


if __name__ == "__main__":
    raise SystemExit(main())

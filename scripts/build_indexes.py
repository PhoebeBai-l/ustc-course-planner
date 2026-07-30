#!/usr/bin/env python3
"""Build reusable USTC course-planner indexes from source files."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import ingest_paike
import ingest_training_plan
import normalize_courses
import planner_core


SCHEMA = "ustc-course-planner-indexes/v1"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build cached indexes for USTC course planning.")
    parser.add_argument("--catalog", required=True, help="Normalized planner JSON or course-list JSON for candidate courses.")
    parser.add_argument("--existing-schedule", help="Course-list JSON or normalized planner JSON for existing courses.")
    parser.add_argument("--training-plan", help="JSON/YAML/CSV/XLSX training requirements.")
    parser.add_argument("--training-plan-sheet", help="Training-plan worksheet for XLSX input.")
    parser.add_argument("--substitutions", help="JSON list/object for substitution relations.")
    parser.add_argument("--transcript", help="JSON transcript or learned-course list.")
    parser.add_argument("--paike-data", help="Local paike data.js/JSON file. Overrides download.")
    parser.add_argument("--paike-url", default=ingest_paike.DEFAULT_PAIKE_DATA_URL, help="paike data URL used when --paike-data is omitted.")
    parser.add_argument("--skip-paike", action="store_true", help="Do not download or ingest paike ratings.")
    parser.add_argument("--refresh-paike", action="store_true", help="Refresh downloaded paike_data.js cache.")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)

    if args.training_plan_sheet and not args.training_plan:
        parser.error("--training-plan-sheet requires --training-plan")

    catalog_data = load_catalog_index(args.catalog)
    existing_courses = load_course_collection(args.existing_schedule) if args.existing_schedule else []
    if args.training_plan:
        training_report = ingest_training_plan.load_training_plan_with_report(
            args.training_plan,
            sheet=args.training_plan_sheet,
        )
        training_requirements = training_report["requirements"]
    else:
        training_report = empty_training_report()
        training_requirements = []
    substitutions = load_index_payload(args.substitutions, default=[]) if args.substitutions else []
    transcript = load_index_payload(args.transcript, default={}) if args.transcript else {}

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    quality_items: list[dict[str, Any]] = []
    if not args.skip_paike:
        paike_path = Path(args.paike_data) if args.paike_data else ingest_paike.download_paike_data(args.paike_url, out_dir, refresh=args.refresh_paike)
        records = ingest_paike.load_paike_records(str(paike_path))
        quality_items = ingest_paike.build_quality_items(catalog_data["candidate_courses"], records)

    write_json(out_dir / "catalog_index.json", catalog_data)
    write_json(out_dir / "existing_schedule.json", {"existing_courses": existing_courses})
    write_json(out_dir / "training_plan_index.json", {"training_requirements": training_requirements})
    write_json(out_dir / "substitution_index.json", {"substitution_relations": substitutions})
    write_json(out_dir / "transcript_index.json", normalize_transcript(transcript))
    write_json(
        out_dir / "paike_index.json",
        {
            "source": "paike",
            "source_project": "feixukeji/paike",
            "source_project_url": "https://github.com/feixukeji/paike",
            "items": quality_items,
        },
    )

    manifest = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": {
            "catalog": str(args.catalog),
            "existing_schedule": str(args.existing_schedule or ""),
            "training_plan": str(args.training_plan or ""),
            "substitutions": str(args.substitutions or ""),
            "transcript": str(args.transcript or ""),
            "paike": str(args.paike_data or args.paike_url or ""),
        },
        "counts": {
            "candidate_courses": len(catalog_data["candidate_courses"]),
            "existing_courses": len(existing_courses),
            "training_requirements": len(training_requirements) if isinstance(training_requirements, list) else 0,
            "substitution_relations": len(substitutions) if isinstance(substitutions, list) else 0,
            "paike_quality_signals": len(quality_items),
        },
        "source_diagnostics": {
            "training_plan": training_source_diagnostics(
                args.training_plan,
                training_report,
            ),
        },
    }
    write_json(out_dir / "manifest.json", manifest)
    print(f"Wrote indexes to {out_dir}")
    return 0


def load_catalog_index(path: str) -> dict[str, Any]:
    loaded = normalize_courses.load_raw(path)
    if isinstance(loaded, dict) and planner_core.REQUIRED_TOP_LEVEL.issubset(loaded):
        return {"candidate_courses": [planner_core.normalize_course_meetings(course) for course in loaded.get("candidate_courses", [])]}
    if isinstance(loaded, dict) and "candidate_courses" in loaded and isinstance(loaded["candidate_courses"], list):
        courses = loaded["candidate_courses"]
    elif isinstance(loaded, dict) and "courses" in loaded and isinstance(loaded["courses"], list):
        courses = loaded["courses"]
    elif isinstance(loaded, list):
        courses = loaded
    else:
        raise SystemExit("ERROR: --catalog must be a course list, {courses}, {candidate_courses}, or normalized planner JSON")
    normalized = [normalize_courses.normalize_course(course, index) for index, course in enumerate(courses, start=1)]
    return {"candidate_courses": [planner_core.normalize_course_meetings(course) for course in normalized]}


def load_course_collection(path: str) -> list[dict[str, Any]]:
    loaded = normalize_courses.load_raw(path)
    if isinstance(loaded, dict) and planner_core.REQUIRED_TOP_LEVEL.issubset(loaded):
        courses = loaded.get("existing_courses", [])
    elif isinstance(loaded, dict) and "existing_courses" in loaded:
        courses = loaded.get("existing_courses", [])
    elif isinstance(loaded, dict) and "courses" in loaded:
        courses = loaded.get("courses", [])
    elif isinstance(loaded, list):
        courses = loaded
    else:
        raise SystemExit("ERROR: course collection must be a list or object with courses/existing_courses")
    return [planner_core.normalize_course_meetings(normalize_courses.normalize_course(course, index)) for index, course in enumerate(courses, start=1)]


def load_index_payload(path: str, default: Any) -> Any:
    loaded = normalize_courses.load_raw(path)
    if loaded is None:
        return default
    if isinstance(loaded, dict):
        for key in ("training_requirements", "substitution_relations", "learned_courses", "courses", "items"):
            if key in loaded:
                return loaded[key] if key not in {"learned_courses"} else {"learned_courses": loaded[key]}
    return loaded


def empty_training_report() -> dict[str, Any]:
    return {
        "requirements": [],
        "source_format": None,
        "available_sheets": [],
        "selected_sheet": None,
        "skipped_sheets": [],
        "warnings": [],
        "column_mapping": {},
    }


def training_source_diagnostics(
    path: str | None,
    report: dict[str, Any],
) -> dict[str, Any]:
    return {
        "path": str(Path(path).resolve()) if path else None,
        "format": report["source_format"],
        "provided": path is not None,
        "count": len(report["requirements"]),
        "available_sheets": list(report["available_sheets"]),
        "selected_sheet": report["selected_sheet"],
        "skipped_sheets": list(report["skipped_sheets"]),
        "warnings": list(report["warnings"]),
        "column_mapping": dict(report["column_mapping"]),
    }


def normalize_transcript(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        if "learned_courses" in value:
            return {"learned_courses": value["learned_courses"]}
        if "courses" in value:
            return {"learned_courses": value["courses"]}
    if isinstance(value, list):
        return {"learned_courses": value}
    return {"learned_courses": []}


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())

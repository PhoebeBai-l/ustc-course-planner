#!/usr/bin/env python3
"""Recommend USTC timetables from prebuilt indexes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import degree_audit
import planner_core
import planner_schema
import render_timetable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate recommendations from cached USTC planner indexes.")
    parser.add_argument("--index-dir", required=True)
    parser.add_argument("--request", required=True, help="JSON request with student_profile, preferences, and settings.")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--with-png", action="store_true")
    args = parser.parse_args(argv)

    index_dir = Path(args.index_dir)
    out_dir = Path(args.out_dir)

    try:
        manifest = load_json(index_dir / "manifest.json")
        if not isinstance(manifest, dict):
            raise ValueError("index manifest must be a JSON object")
        loaded = build_planner_input(index_dir, load_json(Path(args.request)))
        data, schema_errors = planner_schema.normalize_and_validate(loaded)
        errors = planner_schema.format_validation_errors(schema_errors)
        errors.extend(planner_core.validate_data(data))
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: {exc}")
        return 1
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    input_report = index_input_report(manifest)
    transcript_explicit = input_report["transcript_explicitly_provided"]
    out_dir.mkdir(parents=True, exist_ok=True)

    normalized_path = out_dir / "normalized_from_indexes.json"
    normalized_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    input_report_path = out_dir / "input-report.json"
    input_report_path.write_text(
        json.dumps(input_report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    audit_data = data if transcript_explicit else without_transcript_fields(data)
    audit = degree_audit.audit_planner_data(audit_data)
    audit_path = out_dir / "degree_audit.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    recommendations = planner_core.generate_recommendation_result(data, limit=args.limit)
    versions = recommendations["versions"]
    recommendations_path = out_dir / "recommendations.json"
    recommendations_path.write_text(json.dumps(recommendations, ensure_ascii=False, indent=2), encoding="utf-8")
    summary_path = out_dir / "recommendation-summary.html"
    summary_path.write_text(
        render_timetable.render_recommendation_summary_html(recommendations, audit),
        encoding="utf-8",
    )

    for index, version in enumerate(versions, start=1):
        schedule = render_timetable.build_schedule(data, version)
        html_path = out_dir / f"version-{index:03d}.html"
        html_path.write_text(render_timetable.render_html(schedule, version, index), encoding="utf-8")
        print(f"Wrote {html_path}")
        if args.with_png:
            png_path = out_dir / f"version-{index:03d}.png"
            render_timetable.render_png(schedule, version, png_path)
            print(f"Wrote {png_path}")
    print(f"Wrote {summary_path}")
    print(f"Wrote {recommendations_path}")
    print(f"Wrote {normalized_path}")
    print(f"Wrote {audit_path}")
    print(f"Wrote {input_report_path}")
    return 0


def build_planner_input(index_dir: Path, request: dict[str, Any]) -> dict[str, Any]:
    catalog = load_json(index_dir / "catalog_index.json")
    existing = load_json(index_dir / "existing_schedule.json")
    training = load_json(index_dir / "training_plan_index.json")
    substitutions = load_json(index_dir / "substitution_index.json")
    transcript = load_json(index_dir / "transcript_index.json")
    paike = load_json(index_dir / "paike_index.json")
    return {
        "student_profile": request.get("student_profile", {}),
        "existing_courses": existing.get("existing_courses", []),
        "candidate_courses": filter_learned_courses(catalog.get("candidate_courses", []), index_dir),
        "training_requirements": training.get("training_requirements", []),
        "substitution_relations": substitutions.get("substitution_relations", []),
        "preferences": request.get(
            "preferences",
            {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
        ),
        "settings": request.get(
            "settings",
            {"allow_conflicts": True, "high_tech_adjacent_transfer": "ban", "heavy_credit_threshold": 24},
        ),
        "constraints": request.get("constraints", {}),
        "course_quality_signals": paike.get("items", []),
        "transcript": transcript,
    }


def filter_learned_courses(courses: list[dict[str, Any]], index_dir: Path) -> list[dict[str, Any]]:
    transcript_path = index_dir / "transcript_index.json"
    if not transcript_path.exists():
        return courses
    transcript = load_json(transcript_path)
    learned_codes = {
        planner_core._base_course_code(str(course.get("course_code", course.get("code", ""))))
        for course in transcript.get("learned_courses", [])
        if isinstance(course, dict)
    }
    if not learned_codes:
        return courses
    return [
        course
        for course in courses
        if planner_core._base_course_code(str(course.get("course_code", ""))) not in learned_codes
    ]


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def index_input_report(manifest: dict[str, Any]) -> dict[str, Any]:
    raw_sources = manifest.get("sources", {})
    raw_counts = manifest.get("counts", {})
    if not isinstance(raw_sources, dict):
        raise ValueError("index manifest sources must be an object")
    if not isinstance(raw_counts, dict):
        raise ValueError("index manifest counts must be an object")
    transcript_source = raw_sources.get("transcript")
    transcript_explicit = bool(
        str(transcript_source).strip()
        if transcript_source is not None
        else False
    )
    return {
        "schema_version": "1.0",
        "run_mode": "indexes",
        "transcript_explicitly_provided": transcript_explicit,
        "source_counts": dict(raw_counts),
        "sources": dict(raw_sources),
        "warnings": manifest_warnings(manifest),
    }


def manifest_warnings(manifest: dict[str, Any]) -> list[dict[str, str]]:
    diagnostics = manifest.get("source_diagnostics", {})
    if not isinstance(diagnostics, dict):
        return []
    warnings = []
    for source_name, report in diagnostics.items():
        if not isinstance(report, dict):
            continue
        for message in report.get("warnings", []):
            warnings.append({"source": source_name, "message": str(message)})
    return warnings


def without_transcript_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in data.items()
        if key not in {"transcript", "completed_courses", "learned_courses"}
    }


if __name__ == "__main__":
    raise SystemExit(main())

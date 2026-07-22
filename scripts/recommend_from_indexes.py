#!/usr/bin/env python3
"""Recommend USTC timetables from prebuilt indexes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import planner_core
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
    out_dir.mkdir(parents=True, exist_ok=True)

    data = build_planner_input(index_dir, load_json(Path(args.request)))
    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    normalized_path = out_dir / "normalized_from_indexes.json"
    normalized_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    versions = planner_core.generate_recommendations(data, limit=args.limit)
    recommendations = {"versions": versions}
    recommendations_path = out_dir / "recommendations.json"
    recommendations_path.write_text(json.dumps(recommendations, ensure_ascii=False, indent=2), encoding="utf-8")

    for index, version in enumerate(versions, start=1):
        schedule = render_timetable.build_schedule(data, version)
        html_path = out_dir / f"version-{index:03d}.html"
        html_path.write_text(render_timetable.render_html(schedule, version, index), encoding="utf-8")
        print(f"Wrote {html_path}")
        if args.with_png:
            png_path = out_dir / f"version-{index:03d}.png"
            render_timetable.render_png(schedule, version, png_path)
            print(f"Wrote {png_path}")
    print(f"Wrote {recommendations_path}")
    print(f"Wrote {normalized_path}")
    return 0


def build_planner_input(index_dir: Path, request: dict[str, Any]) -> dict[str, Any]:
    catalog = load_json(index_dir / "catalog_index.json")
    existing = load_json(index_dir / "existing_schedule.json")
    training = load_json(index_dir / "training_plan_index.json")
    substitutions = load_json(index_dir / "substitution_index.json")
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
        "course_quality_signals": paike.get("items", []),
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


if __name__ == "__main__":
    raise SystemExit(main())

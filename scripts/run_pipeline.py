#!/usr/bin/env python3
"""Run the USTC planner from normalized input to rendered timetable HTML."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import ingest_paike
import planner_core
import render_timetable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run USTC course planning end to end.")
    parser.add_argument("input", help="Normalized planner JSON/YAML input.")
    parser.add_argument("--out-dir", required=True, help="Directory for intermediate files and rendered HTML.")
    parser.add_argument("--limit", type=int, default=3, help="Number of recommendation versions to render.")
    parser.add_argument("--skip-paike", action="store_true", help="Do not download or ingest paike ratings.")
    parser.add_argument("--paike-data", help="Local paike data.js/JSON file. Overrides download.")
    parser.add_argument("--paike-url", default=ingest_paike.DEFAULT_PAIKE_DATA_URL, help="paike data URL used when --paike-data is omitted.")
    parser.add_argument("--refresh-paike", action="store_true", help="Refresh downloaded paike_data.js cache.")
    parser.add_argument("--with-png", action="store_true", help="Also render PNG overview files.")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    data = planner_core.load_data(args.input)
    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    normalized_path = out_dir / "normalized_with_paike.json"
    if not args.skip_paike:
        data = merge_paike_quality(
            data,
            paike_data=args.paike_data,
            paike_url=args.paike_url,
            out_dir=out_dir,
            refresh=args.refresh_paike,
        )
    normalized_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    versions = planner_core.generate_recommendations(data, limit=args.limit)
    recommendations_path = out_dir / "recommendations.json"
    recommendations = {"versions": versions}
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


def merge_paike_quality(
    data: dict[str, Any],
    *,
    paike_data: str | None,
    paike_url: str,
    out_dir: Path,
    refresh: bool,
) -> dict[str, Any]:
    paike_path = Path(paike_data) if paike_data else ingest_paike.download_paike_data(paike_url, out_dir, refresh=refresh)
    records = ingest_paike.load_paike_records(str(paike_path))
    items = ingest_paike.build_quality_items(data.get("candidate_courses", []), records)

    quality_path = out_dir / "paike_quality.json"
    quality_path.write_text(
        json.dumps(
            {
                "source": "paike",
                "source_url": "" if paike_data else paike_url,
                "source_project": "feixukeji/paike",
                "source_project_url": "https://github.com/feixukeji/paike",
                "generated_by": "ustc-course-planner/scripts/run_pipeline.py",
                "items": items,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    merged = json.loads(json.dumps(data, ensure_ascii=False))
    existing = [item for item in merged.get("course_quality_signals", []) if isinstance(item, dict) and item.get("source") != "paike"]
    merged["course_quality_signals"] = existing + items
    return merged


if __name__ == "__main__":
    raise SystemExit(main())

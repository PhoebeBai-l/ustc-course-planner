#!/usr/bin/env python3
"""Generate ranked USTC timetable recommendations."""

from __future__ import annotations

import argparse
import json

import planner_core


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate ranked USTC timetable recommendations.")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    data = planner_core.load_data(args.input)
    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    versions = planner_core.generate_recommendations(data, limit=args.limit)
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump({"versions": versions}, handle, ensure_ascii=False, indent=2)
    print(f"Wrote {len(versions)} recommendation versions to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

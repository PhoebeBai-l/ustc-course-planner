#!/usr/bin/env python3
"""Read-only adapter for saved USTC catalog HTML."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

import normalize_courses


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect saved USTC catalog data in read-only mode.")
    parser.add_argument("--source", choices=["lesson", "plan", "substitute"], required=True)
    parser.add_argument("--html", required=True, help="Saved HTML file from catalog.ustc.edu.cn")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    text = Path(args.html).read_text(encoding="utf-8")
    if args.source != "lesson":
        print(f"ERROR: {args.source} HTML parsing is not implemented in the first adapter; provide normalized import data.", file=sys.stderr)
        return 2
    courses = parse_lesson_html(text)
    if not courses:
        print("ERROR: lesson page structure not recognized; export/copy table data and run normalize_courses.py", file=sys.stderr)
        return 2
    data = normalize_courses.contract_from_course_list(courses)
    Path(args.output).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print("read-only: no enrollment actions performed")
    print(f"Wrote {len(courses)} candidate courses to {args.output}")
    return 0


def parse_lesson_html(text: str) -> list[dict[str, Any]]:
    plain = _html_to_text(text)
    course_blocks = re.split(r"\n(?=[A-Z]{0,8}\d{3,}|\d{6}\.\d{2})", plain)
    courses: list[dict[str, Any]] = []
    for block in course_blocks:
        course = parse_lesson_block(block)
        if course:
            courses.append(course)
    return courses


def parse_lesson_block(block: str) -> dict[str, Any] | None:
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    joined = " ".join(lines)
    code_match = re.search(r"([A-Z]{0,8}\d{3,}(?:\.\d{2})?)", joined)
    if not code_match:
        return None
    name = ""
    for line in lines:
        if line != code_match.group(1) and re.search(r"[\u4e00-\u9fff]", line):
            name = line
            break
    if not name:
        return None
    teacher_match = re.search(r"[•·]\s*([\u4e00-\u9fffA-Za-z]{2,12})", joined)
    capacity_match = re.search(r"(\d+)\s*/\s*(\d+)", joined)
    location_match = re.search(r"(\d+[A-Z]?\d{2,}|[东西中]区[^\s]+|高新区[^\s]+)", joined, re.IGNORECASE)
    course = {
        "course_code": code_match.group(1),
        "course_name": name,
        "teacher": teacher_match.group(1) if teacher_match else "",
        "location": location_match.group(1) if location_match else "",
        "source": "catalog",
        "confidence": "low",
        "credits": 0,
        "hours": 0,
        "meetings": [
            {"weekday": 1, "periods": [1], "weeks": [1], "raw_time": joined[:120]}
        ],
    }
    if capacity_match:
        course["selected"] = int(capacity_match.group(1))
        course["capacity"] = int(capacity_match.group(2))
    return course


def _html_to_text(text: str) -> str:
    cleaned = re.sub(r"<(script|style).*?</\1>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</(div|tr|li|p|td|th|h\d)>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n\s+", "\n", cleaned)
    return cleaned


if __name__ == "__main__":
    raise SystemExit(main())

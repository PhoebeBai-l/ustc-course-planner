#!/usr/bin/env python3
"""Convert paike rating data into USTC planner course_quality_signals."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, url2pathname, urlopen


DEFAULT_PAIKE_DATA_URL = "https://raw.githubusercontent.com/feixukeji/paike/main/data.js"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest paike course ratings for USTC candidate courses.")
    parser.add_argument("--candidates", required=True, help="Planner JSON or JSON list with candidate courses.")
    parser.add_argument("--paike-data", help="Local paike JSON/data.js rating file. If omitted, download from --paike-url.")
    parser.add_argument("--paike-url", default=DEFAULT_PAIKE_DATA_URL, help="paike data.js URL to download when --paike-data is omitted.")
    parser.add_argument("--cache-dir", default="work", help="Directory used for downloaded paike_data.js.")
    parser.add_argument("--refresh", action="store_true", help="Download paike data even if the cache file already exists.")
    parser.add_argument("--out", required=True, help="Output JSON path.")
    args = parser.parse_args(argv)

    candidates = load_candidates(args.candidates)
    paike_data_path = Path(args.paike_data) if args.paike_data else download_paike_data(args.paike_url, args.cache_dir, refresh=args.refresh)
    paike_records = load_paike_records(str(paike_data_path))
    items = build_quality_items(candidates, paike_records)
    output = {
        "source": "paike",
        "source_url": args.paike_url if not args.paike_data else "",
        "source_project": "feixukeji/paike",
        "source_project_url": "https://github.com/feixukeji/paike",
        "generated_by": "ustc-course-planner/scripts/ingest_paike.py",
        "items": items,
    }
    Path(args.out).write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote paike quality signals for {len(items)} candidates to {args.out}")
    return 0


def download_paike_data(url: str = DEFAULT_PAIKE_DATA_URL, cache_dir: str | Path = "work", refresh: bool = False) -> Path:
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    target = cache_path / "paike_data.js"
    if target.exists() and not refresh:
        return target
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == "file":
        source = file_url_to_path(url)
        target.write_bytes(source.read_bytes())
        return target
    if scheme not in {"http", "https"}:
        raise ValueError(f"unsupported paike URL scheme: {parsed.scheme or '(missing)'}")
    request = Request(url, headers={"User-Agent": "ustc-course-planner/1.0"})
    with urlopen(request, timeout=30) as response:
        target.write_bytes(response.read())
    return target


def file_url_to_path(url: str) -> Path:
    """Convert a local or UNC file URL to a platform-native path."""
    parsed = urlparse(url)
    if parsed.scheme.lower() != "file":
        raise ValueError(f"not a file URL: {url}")
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        url_path = f"//{parsed.netloc}{parsed.path}"
    else:
        url_path = parsed.path
    return Path(url2pathname(url_path))


def load_candidates(path: str) -> list[dict[str, Any]]:
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(loaded, dict):
        courses = loaded.get("candidate_courses", loaded.get("courses"))
    else:
        courses = loaded
    if not isinstance(courses, list):
        raise SystemExit("ERROR: candidates must be a JSON list or object with candidate_courses")
    return [course for course in courses if isinstance(course, dict)]


def load_paike_records(path: str) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    loaded = parse_jsonish(text)
    if isinstance(loaded, dict):
        for key in ("items", "ratings", "courses", "course_ratings", "courseRating", "allLesson"):
            value = loaded.get(key)
            if isinstance(value, list):
                return [normalize_paike_record(record) for record in value if isinstance(record, dict)]
        return [normalize_paike_record(value) for value in loaded.values() if isinstance(value, dict)]
    if isinstance(loaded, list):
        return [normalize_paike_record(record) for record in loaded if isinstance(record, dict)]
    raise SystemExit("ERROR: paike data must contain a JSON object or list")


def parse_jsonish(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    snippet = extract_assignment_payload(stripped)
    normalized = quote_unquoted_keys(snippet)
    normalized = normalized.replace("'", '"')
    normalized = re.sub(r",\s*([}\]])", r"\1", normalized)
    try:
        return json.loads(normalized)
    except json.JSONDecodeError:
        try:
            return ast.literal_eval(snippet)
        except (SyntaxError, ValueError) as exc:
            raise SystemExit(f"ERROR: cannot parse paike data: {exc}") from exc


def extract_assignment_payload(text: str) -> str:
    all_lesson = re.search(r"\ballLesson\s*=\s*(\[.*?\])\s*;?\s*$", text, flags=re.DOTALL)
    if all_lesson:
        return all_lesson.group(1).strip()
    text = re.sub(r"^\s*(?:window\.)?[A-Za-z_$][\w$.\[\]'\"]*\s*=\s*", "", text, count=1)
    text = re.sub(r";\s*$", "", text)
    first_array = text.find("[")
    first_object = text.find("{")
    starts = [index for index in (first_array, first_object) if index >= 0]
    if starts:
        text = text[min(starts) :]
    return text.strip()


def quote_unquoted_keys(text: str) -> str:
    return re.sub(r"([{,]\s*)([A-Za-z_][\w$]*)\s*:", r'\1"\2":', text)


def normalize_paike_record(record: dict[str, Any]) -> dict[str, Any]:
    teachers = record.get("teachers", record.get("teacher", record.get("instructors", "")))
    if isinstance(teachers, list):
        teacher_text = " ".join(str(item) for item in teachers)
    else:
        teacher_text = str(teachers or "")
    return {
        "course_code": normalize_course_code(first_present(record, ["course_code", "code", "lesson_code", "courseNo", "id"])),
        "course_name": str(first_present(record, ["course_name", "courseName", "name", "lesson_name", "title"]) or ""),
        "teachers": split_names(teacher_text),
        "rating": numeric_or_none(first_present(record, ["rating", "icourseRating", "score", "avg_score", "average", "rate"])),
        "review_count": int_or_none(first_present(record, ["review_count", "comment_count", "reviews", "count", "ratings_count"])),
        "source_url": str(first_present(record, ["url", "icourse_url", "link"]) or ""),
    }


def build_quality_items(candidates: list[dict[str, Any]], paike_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_records = [normalize_paike_record(record) for record in paike_records]
    return [quality_item_for_candidate(candidate, normalized_records) for candidate in candidates]


def quality_item_for_candidate(candidate: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    matches = ranked_matches(candidate, records)
    if not matches:
        return empty_item(candidate, "no_paike_match")
    best_score, best = matches[0]
    tied = [record for score, record in matches if score == best_score]
    if len(tied) > 1 and best_score < 90:
        return empty_item(candidate, "ambiguous_name_match")

    method = match_method(best_score, candidate, best)
    confidence = confidence_for_match(method, best)
    return {
        "candidate_id": candidate.get("id", ""),
        "course_code": normalize_course_code(str(candidate.get("course_code") or best.get("course_code", ""))),
        "course_name": str(candidate.get("course_name") or best.get("course_name", "")),
        "teachers": split_names(str(candidate.get("teacher", ""))) or best.get("teachers", []),
        "source": "paike",
        "source_url": best.get("source_url", ""),
        "rating": best.get("rating"),
        "review_count": best.get("review_count"),
        "difficulty": "",
        "workload": "",
        "grading": "",
        "learning_value": "",
        "content_summary": "",
        "teacher_summary": "",
        "confidence": confidence,
        "match_method": method,
    }


def ranked_matches(candidate: dict[str, Any], records: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    scored: list[tuple[int, dict[str, Any]]] = []
    for record in records:
        score = match_score(candidate, record)
        if score:
            scored.append((score, record))
    return sorted(scored, key=lambda item: item[0], reverse=True)


def match_score(candidate: dict[str, Any], record: dict[str, Any]) -> int:
    score = 0
    candidate_code = normalize_course_code(str(candidate.get("course_code", "")))
    candidate_name = str(candidate.get("course_name", "")).strip()
    candidate_teachers = split_names(str(candidate.get("teacher", "")))
    record_code = normalize_course_code(str(record.get("course_code", "")))
    record_name = str(record.get("course_name", "")).strip()
    record_teachers = record.get("teachers", [])

    if candidate_code and record_code and candidate_code == record_code:
        score += 70
    if candidate_name and record_name and candidate_name == record_name:
        score += 40
    elif candidate_name and record_name and (candidate_name in record_name or record_name in candidate_name):
        score += 25
    if candidate_teachers and record_teachers and set(candidate_teachers) & set(record_teachers):
        score += 30
    return score


def match_method(score: int, candidate: dict[str, Any], record: dict[str, Any]) -> str:
    candidate_code = normalize_course_code(str(candidate.get("course_code", "")))
    record_code = normalize_course_code(str(record.get("course_code", "")))
    candidate_teachers = split_names(str(candidate.get("teacher", "")))
    record_teachers = record.get("teachers", [])
    if candidate_code and record_code and candidate_code == record_code and set(candidate_teachers) & set(record_teachers):
        return "course_code_teacher"
    if candidate_code and record_code and candidate_code == record_code:
        return "course_code"
    if set(candidate_teachers) & set(record_teachers):
        return "course_name_teacher"
    return "course_name"


def confidence_for_match(method: str, record: dict[str, Any]) -> str:
    if method == "course_code_teacher":
        return "high"
    if method in {"course_code", "course_name_teacher"}:
        return "medium" if record.get("rating") is not None else "low"
    return "low"


def empty_item(candidate: dict[str, Any], method: str) -> dict[str, Any]:
    return {
        "candidate_id": candidate.get("id", ""),
        "course_code": normalize_course_code(str(candidate.get("course_code", ""))),
        "course_name": str(candidate.get("course_name", "")),
        "teachers": split_names(str(candidate.get("teacher", ""))),
        "source": "paike",
        "source_url": "",
        "rating": None,
        "review_count": None,
        "difficulty": "",
        "workload": "",
        "grading": "",
        "learning_value": "",
        "content_summary": "",
        "teacher_summary": "",
        "confidence": "low",
        "match_method": method,
    }


def first_present(record: dict[str, Any], keys: list[str]) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    return None


def normalize_course_code(value: str | None) -> str:
    compact = re.sub(r"[^0-9A-Za-z.]", "", value or "").upper()
    if "." in compact:
        compact = compact.split(".", 1)[0]
    return compact


def split_names(value: str) -> list[str]:
    names = [part.strip() for part in re.split(r"[,，、/;；\s]+", value or "") if part.strip()]
    return list(dict.fromkeys(names))


def numeric_or_none(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def int_or_none(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())

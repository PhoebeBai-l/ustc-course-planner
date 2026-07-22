#!/usr/bin/env python3
"""Collect advisory course-quality signals from icourse.club."""

from __future__ import annotations

import argparse
import json
import re
import time
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin
from urllib.request import Request, urlopen


ICOURSE_BASE_URL = "https://icourse.club"
DEFAULT_SEARCH_TEMPLATE = "https://icourse.club/search/?q={query}"
QUALITY_LABELS = {
    "difficulty": ["课程难度", "难度"],
    "workload": ["作业多少", "作业量"],
    "grading": ["给分好坏", "给分"],
    "learning_value": ["收获大小", "收获"],
}


class TextAndLinkParser(HTMLParser):
    """Small dependency-free HTML text/link extractor."""

    def __init__(self) -> None:
        super().__init__()
        self.text_parts: list[str] = []
        self.links: list[dict[str, str]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attrs_dict = {key: value or "" for key, value in attrs}
            self._current_href = attrs_dict.get("href")
            self._current_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href:
            text = normalize_space("".join(self._current_text))
            if text:
                self.links.append({"href": self._current_href, "text": text})
            self._current_href = None
            self._current_text = []

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)
        if self._current_href is not None:
            self._current_text.append(data)

    @property
    def text(self) -> str:
        return normalize_space(" ".join(self.text_parts))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest iCourse quality signals for USTC candidate courses.")
    parser.add_argument("--candidates", required=True, help="Normalized planner JSON or JSON list of candidate courses.")
    parser.add_argument("--out", required=True, help="Output JSON path.")
    parser.add_argument("--detail-map", help="Optional JSON map from course code/name to saved iCourse detail HTML.")
    parser.add_argument("--no-network", action="store_true", help="Only use --detail-map; do not request icourse.club.")
    parser.add_argument("--base-url", default=ICOURSE_BASE_URL)
    parser.add_argument("--search-url-template", default=DEFAULT_SEARCH_TEMPLATE)
    parser.add_argument("--sleep", type=float, default=1.0, help="Seconds to sleep between network requests.")
    args = parser.parse_args(argv)

    candidates = load_candidates(args.candidates)
    detail_map = load_detail_map(args.detail_map) if args.detail_map else {}
    items = [
        collect_quality(candidate, detail_map, args)
        for candidate in candidates
    ]
    output = {
        "source": "icourse.club",
        "generated_by": "ustc-course-planner/scripts/ingest_icourse.py",
        "items": items,
    }
    Path(args.out).write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote iCourse quality signals for {len(items)} candidates to {args.out}")
    return 0


def load_candidates(path: str) -> list[dict[str, Any]]:
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(loaded, dict):
        courses = loaded.get("candidate_courses", loaded.get("courses"))
    else:
        courses = loaded
    if not isinstance(courses, list):
        raise SystemExit("ERROR: candidates must be a JSON list or object with candidate_courses")
    return [course for course in courses if isinstance(course, dict)]


def load_detail_map(path: str) -> dict[str, dict[str, str]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SystemExit("ERROR: detail map must be a JSON object")
    normalized: dict[str, dict[str, str]] = {}
    for key, value in raw.items():
        if isinstance(value, str):
            entry = {"html": value, "url": ""}
        elif isinstance(value, dict):
            entry = {"html": str(value.get("html", "")), "url": str(value.get("url", ""))}
        else:
            continue
        normalized[str(key)] = entry
        normalized[normalize_course_code(str(key))] = entry
    return normalized


def collect_quality(candidate: dict[str, Any], detail_map: dict[str, dict[str, str]], args: argparse.Namespace) -> dict[str, Any]:
    detail = find_local_detail(candidate, detail_map)
    if detail:
        item = parse_course_detail(detail["html"], detail.get("url", ""), candidate)
        item["match_method"] = "local_detail_map"
        return item

    if args.no_network:
        return empty_quality(candidate, "no_detail_map_match")

    try:
        detail_url, html = fetch_best_detail_page(candidate, args)
    except Exception as exc:  # pragma: no cover - network varies by environment
        item = empty_quality(candidate, "network_error")
        item["error"] = str(exc)
        return item
    if not html:
        return empty_quality(candidate, "no_icourse_match")
    item = parse_course_detail(html, detail_url, candidate)
    item["match_method"] = "icourse_search"
    time.sleep(max(args.sleep, 0))
    return item


def find_local_detail(candidate: dict[str, Any], detail_map: dict[str, dict[str, str]]) -> dict[str, str] | None:
    keys = candidate_keys(candidate)
    for key in keys:
        if key in detail_map:
            return detail_map[key]
    return None


def candidate_keys(candidate: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for field in ("id", "course_code", "course_name"):
        value = str(candidate.get(field, "")).strip()
        if value:
            keys.append(value)
            normalized = normalize_course_code(value)
            if normalized:
                keys.append(normalized)
    return list(dict.fromkeys(keys))


def fetch_best_detail_page(candidate: dict[str, Any], args: argparse.Namespace) -> tuple[str, str]:  # pragma: no cover
    query = str(candidate.get("course_name") or candidate.get("course_code") or "").strip()
    if not query:
        return "", ""
    search_url = args.search_url_template.format(query=quote_plus(query))
    search_html = http_get(search_url)
    result = choose_search_result(search_html, candidate, args.base_url)
    if not result:
        return "", ""
    detail_url = result["url"]
    time.sleep(max(args.sleep, 0))
    return detail_url, http_get(detail_url)


def http_get(url: str) -> str:  # pragma: no cover
    request = Request(url, headers={"User-Agent": "ustc-course-planner/0.1 read-only course-quality ingestion"})
    with urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", errors="replace")


def choose_search_result(search_html: str, candidate: dict[str, Any], base_url: str = ICOURSE_BASE_URL) -> dict[str, str] | None:
    parser = TextAndLinkParser()
    parser.feed(search_html)
    course_links = [
        {"url": urljoin(base_url, link["href"]), "text": link["text"]}
        for link in parser.links
        if "/course/" in link["href"]
    ]
    if not course_links:
        return None
    course_name = str(candidate.get("course_name", "")).strip()
    teacher = str(candidate.get("teacher", "")).strip()
    code = normalize_course_code(str(candidate.get("course_code", "")))

    def score(link: dict[str, str]) -> int:
        text = link["text"]
        value = 0
        if course_name and course_name in text:
            value += 100
        if teacher and any(name and name in text for name in split_names(teacher)):
            value += 40
        if code and code in normalize_course_code(text):
            value += 30
        return value

    ranked = sorted(course_links, key=score, reverse=True)
    return ranked[0] if score(ranked[0]) > 0 else ranked[0]


def parse_course_detail(html: str, url: str, candidate: dict[str, Any] | None = None) -> dict[str, Any]:
    candidate = candidate or {}
    parser = TextAndLinkParser()
    parser.feed(html)
    text = parser.text
    course_code = normalize_course_code(extract_after_label(text, ["课程号", "课程编号"]) or str(candidate.get("course_code", "")))
    signals = {field: extract_quality_signal(text, labels) for field, labels in QUALITY_LABELS.items()}
    rating = extract_float(text, [r"(?:评分|平均分)\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)"])
    review_count = extract_int(text, [r"([0-9]+)\s*条?\s*(?:点评|评论|评价)"])
    content_summary = summarize_content(text)
    quality = {
        "candidate_id": candidate.get("id", ""),
        "course_code": course_code,
        "course_name": str(candidate.get("course_name") or extract_title(text) or ""),
        "teachers": split_names(str(candidate.get("teacher") or extract_after_label(text, ["教师", "授课教师"]))),
        "icourse_url": url,
        "rating": rating,
        "review_count": review_count,
        "difficulty": signals["difficulty"],
        "workload": signals["workload"],
        "grading": signals["grading"],
        "learning_value": signals["learning_value"],
        "content_summary": content_summary,
        "teacher_summary": "",
        "confidence": quality_confidence(rating, review_count, signals, content_summary),
    }
    return quality


def empty_quality(candidate: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "candidate_id": candidate.get("id", ""),
        "course_code": normalize_course_code(str(candidate.get("course_code", ""))),
        "course_name": str(candidate.get("course_name", "")),
        "teachers": split_names(str(candidate.get("teacher", ""))),
        "icourse_url": "",
        "rating": None,
        "review_count": None,
        "difficulty": "",
        "workload": "",
        "grading": "",
        "learning_value": "",
        "content_summary": "",
        "teacher_summary": "",
        "confidence": "low",
        "match_method": reason,
    }


def normalize_course_code(value: str) -> str:
    compact = re.sub(r"[^0-9A-Za-z.]", "", value or "").upper()
    if "." in compact:
        compact = compact.split(".", 1)[0]
    return compact


def split_names(value: str) -> list[str]:
    names = [part.strip() for part in re.split(r"[,，、/;；\s]+", value or "") if part.strip()]
    return list(dict.fromkeys(names))


def extract_title(text: str) -> str:
    match = re.search(r"([^|\-—]+?)\s*(?:-|—|\|)?\s*评课社区", text)
    return normalize_space(match.group(1)) if match else ""


def extract_after_label(text: str, labels: list[str]) -> str:
    all_labels = sorted({label for labels_ in QUALITY_LABELS.values() for label in labels_} | {"课程号", "课程编号", "教师", "授课教师"}, key=len, reverse=True)
    for label in labels:
        start = text.find(label)
        if start < 0:
            continue
        value_start = start + len(label)
        while value_start < len(text) and text[value_start] in " ：:-\t":
            value_start += 1
        end = len(text)
        for next_label in all_labels:
            next_start = text.find(next_label, value_start)
            if next_start >= 0:
                end = min(end, next_start)
        value = normalize_space(text[value_start:end]).strip("：: -")
        value = re.split(r"\s{2,}|[。；;，,]", value)[0].strip()
        if value:
            return value[:60]
    return ""


def extract_quality_signal(text: str, labels: list[str]) -> str:
    value = extract_after_label(text, labels)
    if not value:
        return ""
    return re.split(r"\s+", value, maxsplit=1)[0].strip()


def extract_float(text: str, patterns: list[str]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return float(match.group(1))
    return None


def extract_int(text: str, patterns: list[str]) -> int | None:
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return int(match.group(1))
    return None


def summarize_content(text: str, limit: int = 120) -> str:
    cleaned = text
    for label_group in QUALITY_LABELS.values():
        for label in label_group:
            cleaned = cleaned.replace(label, " ")
    cleaned = re.sub(r"(课程号|课程编号|教师|授课教师|评分|平均分|[0-9]+ 条?点评)", " ", cleaned)
    sentences = [normalize_space(part) for part in re.split(r"[。！？!?]", cleaned) if normalize_space(part)]
    useful = [sentence for sentence in sentences if len(sentence) >= 8]
    if not useful:
        return ""
    return useful[-1][:limit]


def quality_confidence(
    rating: float | None,
    review_count: int | None,
    signals: dict[str, str],
    content_summary: str,
) -> str:
    signal_count = sum(1 for value in signals.values() if value)
    if rating is not None and review_count and signal_count >= 2:
        return "high"
    if rating is not None or review_count or signal_count or content_summary:
        return "medium"
    return "low"


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", unescape(value or "")).strip()


if __name__ == "__main__":
    raise SystemExit(main())

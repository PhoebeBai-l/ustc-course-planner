#!/usr/bin/env python3
"""Render USTC timetable recommendation versions as HTML and PNG."""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFont
except ModuleNotFoundError:
    bundled_python = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"
    if __name__ == "__main__" and os.environ.get("USTC_PLANNER_RENDER_REEXEC") != "1" and bundled_python.exists():
        env = os.environ.copy()
        env["USTC_PLANNER_RENDER_REEXEC"] = "1"
        os.execve(str(bundled_python), [str(bundled_python), *sys.argv], env)
    Image = ImageDraw = ImageFont = None

import planner_core


DAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
BANDS = {"上午": range(1, 6), "下午": range(6, 11), "晚上": range(11, 14)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Render USTC timetable recommendation versions.")
    parser.add_argument("input")
    parser.add_argument("recommendations")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--with-png", action="store_true", help="Also render PNG overview files.")
    args = parser.parse_args()

    data = planner_core.load_data(args.input)
    errors = planner_core.validate_data(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    recommendations = json.loads(Path(args.recommendations).read_text(encoding="utf-8"))
    versions = recommendations.get("versions", [])
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for index, version in enumerate(versions, start=1):
        html_path = out_dir / f"version-{index:03d}.html"
        png_path = out_dir / f"version-{index:03d}.png"
        schedule = build_schedule(data, version)
        html_path.write_text(render_html(schedule, version, index), encoding="utf-8")
        print(f"Wrote {html_path}")
        if args.with_png:
            render_png(schedule, version, png_path)
            print(f"Wrote {png_path}")
    return 0


def build_schedule(data: dict[str, Any], version: dict[str, Any]) -> list[dict[str, Any]]:
    existing = [{**course, "_kind": "locked"} for course in data.get("existing_courses", [])]
    recommended = [{**course, "_kind": "recommended"} for course in version.get("courses", [])]
    conflict_ids = {
        conflict.get("left_course_id")
        for conflict in version.get("conflicts", [])
    } | {
        conflict.get("right_course_id")
        for conflict in version.get("conflicts", [])
    }
    substitution_ids = {reason.get("course_id") for reason in version.get("explanations", []) if reason.get("type") == "substitution"}
    interest_ids = {reason.get("course_id") for reason in version.get("explanations", []) if reason.get("type") == "interest"}
    campus_warning_ids = {
        warning.get("left_course_id")
        for warning in version.get("campus_warnings", [])
    } | {
        warning.get("right_course_id")
        for warning in version.get("campus_warnings", [])
    }
    blocks: list[dict[str, Any]] = []
    for course in existing + recommended:
        for meeting in course.get("meetings", []):
            blocks.append(
                {
                    "course": course,
                    "meeting": meeting,
                    "conflict": course.get("id") in conflict_ids,
                    "substitution": course.get("id") in substitution_ids,
                    "interest": course.get("id") in interest_ids,
                    "campus_warning": course.get("id") in campus_warning_ids,
                }
            )
    return blocks


def render_html(schedule: list[dict[str, Any]], version: dict[str, Any], index: int) -> str:
    cells = []
    for day_index, day_name in enumerate(DAYS, start=1):
        for period in range(1, 14):
            cells.append(f'<div class="cell" style="grid-column:{day_index + 2};grid-row:{period + 2};"></div>')
    band_labels = []
    for label, periods in BANDS.items():
        period_list = list(periods)
        band_labels.append(
            f'<div class="band" style="grid-column:1;grid-row:{period_list[0] + 2}/{period_list[-1] + 3};">{label}</div>'
        )
    period_labels = [
        f'<div class="period" style="grid-column:2;grid-row:{period + 2};">第{period}节</div>'
        for period in range(1, 14)
    ]
    day_headers = [
        f'<div class="day" style="grid-column:{day_index + 2};grid-row:1;">{day_name}</div>'
        for day_index, day_name in enumerate(DAYS, start=1)
    ]
    blocks = [render_html_block(block) for block in schedule]
    detail_rows = render_course_detail_rows(schedule)
    first_detail = first_course_detail(schedule)
    conflict_items = "\n".join(
        f"<li><strong>{html.escape(conflict.get('left_course_name', ''))} / {html.escape(conflict.get('right_course_name', ''))}</strong><span>星期{conflict.get('weekday')} · 周{conflict.get('weeks')} · 第{conflict.get('periods')}节</span></li>"
        for conflict in version.get("conflicts", [])
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>USTC 推荐课表 {index}</title>
<style>
body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: #1f2933; background: #f6f8fb; }}
main {{ max-width: 1480px; margin: 24px auto; padding: 0 16px; }}
h1 {{ font-size: 24px; margin: 0 0 12px; }}
.summary {{ margin-bottom: 16px; padding: 12px 0; border-bottom: 1px solid #d7dee8; }}
.grid {{ position: relative; display: grid; grid-template-columns: 64px 64px repeat(7, minmax(132px, 1fr)); grid-template-rows: 42px repeat(13, 82px); border: 1px solid #cfd8e3; background: white; overflow-x: auto; }}
.day, .period, .band {{ display: flex; align-items: center; justify-content: center; font-weight: 700; border-right: 1px solid #d8dee8; border-bottom: 1px solid #d8dee8; }}
.band {{ writing-mode: vertical-rl; font-size: 22px; }}
.band:nth-of-type(1) {{ background: #fff9c9; }}
.period {{ color: #4b5563; }}
.day {{ font-size: 20px; background: #f8fafc; }}
.cell {{ border-right: 1px solid #e5eaf0; border-bottom: 1px solid #e5eaf0; }}
.course {{ appearance: none; text-align: left; margin: 4px; padding: 7px 8px; border-radius: 6px; overflow: hidden; font: inherit; font-size: 12px; line-height: 1.2; box-shadow: 0 1px 4px rgba(15, 23, 42, 0.16); border: 2px solid transparent; cursor: pointer; display: flex; flex-direction: column; gap: 4px; min-width: 0; min-height: 0; }}
.course.locked {{ background: #dff1ff; }}
.course.recommended {{ background: #dff8e7; }}
.course:hover {{ filter: brightness(.98); }}
.course:focus-visible {{ outline: 3px solid #2563eb; outline-offset: 2px; }}
.course.selected {{ z-index: 20; border-color: #2563eb; box-shadow: 0 0 0 3px rgba(37, 99, 235, .2), 0 10px 24px rgba(15, 23, 42, .22); transform: scale(1.02); overflow: visible; min-height: max-content; }}
.course.conflict {{ border-color: #e11d48; background-image: linear-gradient(135deg, rgba(225, 29, 72, .18), rgba(255,255,255,0) 40%); }}
.course.substitution {{ box-shadow: inset 4px 0 #7c3aed, 0 1px 4px rgba(15, 23, 42, 0.16); }}
.course.interest-match {{ outline: 2px dashed #0f766e; outline-offset: -4px; }}
.course.campus-warning {{ background-image: linear-gradient(135deg, rgba(245, 158, 11, .28), rgba(255,255,255,0) 36%); }}
.course-title {{ font-weight: 850; color: #075985; font-size: 14px; line-height: 1.15; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }}
.course-teacher {{ color: #334155; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.course-meta-row {{ display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }}
.course-chip {{ display: inline-flex; align-items: center; max-width: 100%; height: 18px; padding: 0 5px; border-radius: 999px; background: rgba(255, 255, 255, .72); color: #334155; font-size: 11px; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.course-location {{ margin-top: auto; color: #475569; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.course.selected .course-title {{ color: #0f172a; display: block; overflow: visible; }}
.course.selected .course-teacher, .course.selected .course-location {{ white-space: normal; overflow: visible; }}
.selected-course-panel {{ margin-top: 18px; border: 1px solid #cfd8e3; background: #fff; padding: 14px 16px; }}
.selected-course-panel h2 {{ margin: 0 0 8px; font-size: 18px; }}
.selected-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px 14px; }}
.selected-grid dt {{ color: #64748b; font-size: 12px; }}
.selected-grid dd {{ margin: 2px 0 0; font-weight: 650; }}
.detail-table-wrap {{ margin-top: 18px; overflow-x: auto; border: 1px solid #d8dee8; background: white; }}
.course-detail-table {{ width: 100%; border-collapse: collapse; min-width: 980px; font-size: 13px; }}
.course-detail-table th, .course-detail-table td {{ border: 1px solid #e5eaf0; padding: 10px 8px; vertical-align: top; text-align: left; }}
.course-detail-table th {{ background: #f8fafc; color: #374151; font-weight: 750; white-space: nowrap; }}
.course-detail-table tr.is-selected {{ background: #eff6ff; box-shadow: inset 4px 0 #2563eb; }}
.course-detail-table a {{ color: #1d5fbf; text-decoration: none; }}
.time-conflict-list {{ margin: 10px 0 0; padding: 0; list-style: none; display: grid; gap: 8px; }}
.time-conflict-list li {{ display: flex; justify-content: space-between; gap: 14px; padding: 10px 12px; border: 1px solid #fecdd3; background: #fff1f2; border-radius: 6px; }}
.time-conflict-list span {{ color: #9f1239; font-weight: 650; white-space: nowrap; }}
.muted {{ color: #64748b; }}
section {{ margin-top: 18px; }}
li {{ margin: 4px 0; }}
</style>
</head>
<body>
<main>
<h1>推荐课表 Version {index}</h1>
<div class="summary">总分：{version.get("score", 0)} · 课程数：{len(version.get("courses", []))}</div>
<div class="grid">
{''.join(day_headers)}
{''.join(band_labels)}
{''.join(period_labels)}
{''.join(cells)}
{''.join(blocks)}
</div>
<section class="selected-course-panel" id="selected-course-panel" aria-live="polite">
  <h2 id="selected-course-title">{first_detail["title"]}</h2>
  <dl class="selected-grid">
    <div><dt>课堂号</dt><dd id="selected-course-id">{first_detail["course_id"]}</dd></div>
    <div><dt>学分</dt><dd id="selected-course-credits">{first_detail["credits"]}</dd></div>
    <div><dt>授课老师</dt><dd id="selected-course-teacher">{first_detail["teacher"]}</dd></div>
    <div><dt>日期时间地点</dt><dd id="selected-course-time">{first_detail["time"]}</dd></div>
  </dl>
</section>
<section>
  <h2>课程明细</h2>
  <div class="detail-table-wrap">
    <table class="course-detail-table">
      <thead>
        <tr>
          <th>序号</th>
          <th>课程名称</th>
          <th>学分</th>
          <th>授课老师</th>
          <th>日期时间地点</th>
          <th>已排学时</th>
          <th>课堂号</th>
        </tr>
      </thead>
      <tbody>
        {detail_rows}
      </tbody>
    </table>
  </div>
</section>
<section><h2>叠课情况</h2><ul class="time-conflict-list">{conflict_items or "<li><strong>无叠课</strong><span>当前版本没有显式时间重叠</span></li>"}</ul></section>
</main>
<script>
function selectCourse(courseId) {{
  document.querySelectorAll('.course.selected').forEach((node) => node.classList.remove('selected'));
  document.querySelectorAll('.course-detail-table tr.is-selected').forEach((node) => node.classList.remove('is-selected'));
  document.querySelectorAll('[data-course-id="' + CSS.escape(courseId) + '"]').forEach((node) => node.classList.add('selected'));
  const row = document.querySelector('.course-detail-table tr[data-course-id="' + CSS.escape(courseId) + '"]');
  if (!row) return;
  row.classList.add('is-selected');
  document.getElementById('selected-course-title').textContent = row.dataset.courseName || '';
  document.getElementById('selected-course-id').textContent = row.dataset.classroomId || '';
  document.getElementById('selected-course-credits').textContent = row.dataset.credits || '';
  document.getElementById('selected-course-teacher').textContent = row.dataset.teacher || '';
  document.getElementById('selected-course-time').textContent = row.dataset.time || '';
  row.scrollIntoView({{ block: 'nearest', behavior: 'smooth' }});
}}
document.addEventListener('DOMContentLoaded', () => {{
  const first = document.querySelector('.course[data-course-id]');
  if (first) selectCourse(first.dataset.courseId);
}});
</script>
</body>
</html>
"""


def render_html_block(block: dict[str, Any]) -> str:
    course = block["course"]
    meeting = block["meeting"]
    weekday = int(meeting["weekday"])
    periods = list(meeting["periods"])
    row_start = min(periods) + 2
    row_end = max(periods) + 3
    classes = ["course", course.get("_kind", "recommended")]
    if block["conflict"]:
        classes.append("conflict")
    if block["substitution"]:
        classes.append("substitution")
    if block["interest"]:
        classes.append("interest-match")
    if block["campus_warning"]:
        classes.append("campus-warning")
    course_id = str(course.get("id", ""))
    teacher = str(course.get("teacher", ""))
    weeks = weeks_label(meeting.get("weeks", []))
    period_text = ",".join(map(str, periods))
    location = display_location(meeting, course)
    return f"""
<button type="button" class="{html.escape(' '.join(classes))}" data-course-id="{html.escape(course_id)}" onclick="selectCourse('{js_escape(course_id)}')" style="grid-column:{weekday + 2};grid-row:{row_start}/{row_end};" title="{html.escape(course_title(course))}" aria-label="{html.escape(course_title(course))}">
  <div class="course-title">{html.escape(str(course.get("course_name", "")))}</div>
  <div class="course-teacher">{html.escape(teacher)}</div>
  <div class="course-meta-row">
    <span class="course-chip">{html.escape(weeks)}周</span>
    <span class="course-chip">{html.escape(period_text)}节</span>
  </div>
  <div class="course-location">{html.escape(location)}</div>
</button>
"""


def render_course_detail_rows(schedule: list[dict[str, Any]]) -> str:
    rows = []
    seen: set[str] = set()
    for block in schedule:
        course = block["course"]
        course_id = str(course.get("id", ""))
        if course_id in seen:
            continue
        seen.add(course_id)
        rows.append(render_course_detail_row(len(rows) + 1, course))
    return "\n".join(rows)


def render_course_detail_row(index: int, course: dict[str, Any]) -> str:
    course_id = str(course.get("id", ""))
    classroom_id = classroom_label(course)
    course_name = str(course.get("course_name", ""))
    teacher = str(course.get("teacher", ""))
    time_text = course_time_text(course)
    credits = str(course.get("credits", ""))
    cells = [
        str(index),
        course_name,
        credits,
        teacher,
        time_text,
        str(course.get("scheduled_hours", course.get("hours", ""))),
        classroom_id,
    ]
    attrs = {
        "data-course-id": course_id,
        "data-classroom-id": classroom_id,
        "data-course-name": course_name,
        "data-credits": credits,
        "data-teacher": teacher,
        "data-time": time_text,
    }
    attr_text = " ".join(f'{name}="{html.escape(value)}"' for name, value in attrs.items())
    td_text = "".join(f"<td>{html.escape(value)}</td>" for value in cells)
    return f"<tr {attr_text} onclick=\"selectCourse('{js_escape(course_id)}')\">{td_text}</tr>"


def first_course_detail(schedule: list[dict[str, Any]]) -> dict[str, str]:
    if not schedule:
        return {"title": "未选择课程", "course_id": "", "credits": "", "teacher": "", "time": ""}
    course = schedule[0]["course"]
    return {
        "title": html.escape(str(course.get("course_name", ""))),
        "course_id": html.escape(classroom_label(course)),
        "credits": html.escape(str(course.get("credits", ""))),
        "teacher": html.escape(str(course.get("teacher", ""))),
        "time": html.escape(course_time_text(course)),
    }


def course_title(course: dict[str, Any]) -> str:
    return f"{course.get('course_name', '')} {course.get('teacher', '')} {course_time_text(course)}"


def classroom_label(course: dict[str, Any]) -> str:
    course_code = str(course.get("course_code", ""))
    class_code = str(course.get("class_code", ""))
    if course_code and class_code:
        return f"{course_code}.{class_code}"
    return str(course.get("id", ""))


def course_time_text(course: dict[str, Any]) -> str:
    parts = []
    for meeting in course.get("meetings", []):
        weekday = int(meeting.get("weekday", 0))
        day = DAYS[weekday - 1] if 1 <= weekday <= 7 else f"星期{weekday}"
        periods = ",".join(map(str, meeting.get("periods", [])))
        location = display_location(meeting, course)
        parts.append(f"{weeks_label(meeting.get('weeks', []))}周 {location} :{day}({periods}) {course.get('teacher', '')}")
    return "；".join(parts)


def display_location(meeting: dict[str, Any], course: dict[str, Any]) -> str:
    raw_location = str(meeting.get("location") or course.get("location", "")).strip()
    campus = str(meeting.get("campus") or course.get("campus") or "unknown")
    campus_label = {
        "east": "东区",
        "west": "西区",
        "central": "中区",
        "high_tech": "高新区",
        "remote": "远端",
        "unknown": "",
    }.get(campus, "")
    if not campus_label:
        return raw_location
    if raw_location.startswith(campus_label):
        return raw_location
    return f"{campus_label} {raw_location}".strip()


def js_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def render_png(schedule: list[dict[str, Any]], version: dict[str, Any], path: Path) -> None:
    if Image is None or ImageDraw is None or ImageFont is None:
        raise RuntimeError("Pillow is required to render PNG outputs")
    left_band = 70
    period_w = 62
    day_w = 150
    header_h = 54
    row_h = 76
    width = left_band + period_w + day_w * 7
    height = header_h + row_h * 13
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()

    for day_index, day_name in enumerate(DAYS):
        x0 = left_band + period_w + day_index * day_w
        draw.rectangle((x0, 0, x0 + day_w, header_h), fill="#f8fafc", outline="#cfd8e3")
        draw.text((x0 + 34, 18), day_name, fill="#1f2937", font=font)
    for period in range(1, 14):
        y0 = header_h + (period - 1) * row_h
        draw.rectangle((left_band, y0, left_band + period_w, y0 + row_h), fill="#ffffff", outline="#d8dee8")
        draw.text((left_band + 18, y0 + 28), str(period), fill="#374151", font=font)
        for day_index in range(7):
            x0 = left_band + period_w + day_index * day_w
            draw.rectangle((x0, y0, x0 + day_w, y0 + row_h), outline="#e5eaf0")
    for label, periods in BANDS.items():
        period_list = list(periods)
        y0 = header_h + (period_list[0] - 1) * row_h
        y1 = header_h + period_list[-1] * row_h
        fill = {"上午": "#fff9c9", "下午": "#dcfce7", "晚上": "#ffe4e6"}[label]
        draw.rectangle((0, y0, left_band, y1), fill=fill, outline="#d8dee8")
        draw.text((24, y0 + (y1 - y0) // 2 - 10), label, fill="#1f2937", font=font)

    for block in schedule:
        draw_png_block(draw, font, block, left_band, period_w, day_w, header_h, row_h)
    image.save(path)


def draw_png_block(draw: ImageDraw.ImageDraw, font: ImageFont.ImageFont, block: dict[str, Any], left_band: int, period_w: int, day_w: int, header_h: int, row_h: int) -> None:
    course = block["course"]
    meeting = block["meeting"]
    weekday = int(meeting["weekday"])
    periods = list(meeting["periods"])
    x0 = left_band + period_w + (weekday - 1) * day_w + 4
    y0 = header_h + (min(periods) - 1) * row_h + 4
    x1 = left_band + period_w + weekday * day_w - 4
    y1 = header_h + max(periods) * row_h - 4
    fill = "#dff1ff" if course.get("_kind") == "locked" else "#dff8e7"
    outline = "#e11d48" if block["conflict"] else "#9ca3af"
    draw.rounded_rectangle((x0, y0, x1, y1), radius=6, fill=fill, outline=outline, width=2)
    if block["substitution"]:
        draw.rectangle((x0, y0, x0 + 5, y1), fill="#7c3aed")
    if block["campus_warning"]:
        draw.polygon([(x0, y0), (x0 + 22, y0), (x0, y0 + 22)], fill="#f97316")
    lines = [
        str(course.get("course_name", "")),
        str(course.get("teacher", "")),
        f"{weeks_label(meeting.get('weeks', []))}周",
        f"{','.join(map(str, periods))}节",
        display_location(meeting, course),
    ]
    y = y0 + 8
    for line in lines:
        draw.text((x0 + 8, y), truncate(line, 14), fill="#075985" if y == y0 + 8 else "#111827", font=font)
        y += 13
        if y > y1 - 12:
            break


def weeks_label(weeks: list[int]) -> str:
    if not weeks:
        return ""
    ordered = sorted(weeks)
    ranges: list[str] = []
    start = prev = ordered[0]
    for week in ordered[1:]:
        if week == prev + 1:
            prev = week
            continue
        ranges.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = week
    ranges.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(ranges)


def truncate(text: str, length: int) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


if __name__ == "__main__":
    raise SystemExit(main())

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
CAMPUS_LABELS = {
    "east": "东区",
    "west": "西区",
    "central": "中区",
    "high_tech": "高新区",
    "remote": "远端",
    "unknown": "未知校区",
}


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
    versions = recommendation_versions(recommendations)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "recommendation-summary.html"
    summary_path.write_text(
        render_recommendation_summary_html(recommendations, data=data),
        encoding="utf-8",
    )
    print(f"Wrote {summary_path}")
    for index, version in enumerate(versions, start=1):
        html_path = out_dir / f"version-{index:03d}.html"
        png_path = out_dir / f"version-{index:03d}.png"
        schedule = build_schedule(data, version)
        html_path.write_text(
            render_html(
                schedule,
                version,
                index,
                llm_advisory=recommendations.get("llm_advisory"),
            ),
            encoding="utf-8",
        )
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


def recommendation_versions(recommendations: dict[str, Any]) -> list[dict[str, Any]]:
    raw_versions = recommendations.get("versions", [])
    if not isinstance(raw_versions, list):
        return []
    return [version for version in raw_versions if isinstance(version, dict)]


def course_identity(course: dict[str, Any]) -> str:
    course_id = str(course.get("id") or "").strip()
    if course_id:
        return f"id:{course_id}"
    course_code = str(course.get("course_code") or "").strip()
    class_code = str(course.get("class_code") or "").strip()
    if course_code or class_code:
        return f"class:{course_code}:{class_code}"
    return (
        "display:"
        + str(course.get("course_name") or "").strip()
        + ":"
        + str(course.get("teacher") or "").strip()
    )


def version_courses(version: dict[str, Any]) -> list[dict[str, Any]]:
    raw_courses = version.get("courses", [])
    if not isinstance(raw_courses, list):
        return []
    return deduplicate_courses(
        course for course in raw_courses if isinstance(course, dict)
    )


def deduplicate_courses(courses: Any) -> list[dict[str, Any]]:
    deduplicated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for course in courses:
        if not isinstance(course, dict):
            continue
        identity = course_identity(course)
        if identity in seen:
            continue
        seen.add(identity)
        deduplicated.append(course)
    return deduplicated


def schedule_courses(schedule: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return deduplicate_courses(
        block.get("course")
        for block in schedule
        if isinstance(block, dict)
    )


def version_total_credits(
    version: dict[str, Any],
    courses: list[dict[str, Any]],
) -> float:
    """Return explicit total credits or deterministically sum unique courses."""
    if version.get("total_credits") is not None:
        return planner_core._numeric(version.get("total_credits"))
    return sum(
        planner_core._numeric(course.get("credits"))
        for course in deduplicate_courses(courses)
    )


def version_added_credits(version: dict[str, Any]) -> float:
    """Return credits contributed by this version's newly selected courses."""
    return sum(
        planner_core._numeric(course.get("credits"))
        for course in version_courses(version)
    )


def version_comparison_metrics(
    version: dict[str, Any],
    existing_courses: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    existing = deduplicate_courses(existing_courses or [])
    added = version_courses(version)
    all_courses = deduplicate_courses([*existing, *added])

    conflicts = version.get("conflicts")
    if not isinstance(conflicts, list):
        conflicts = planner_core.introduced_conflicts(existing, added)
    conflicts = [conflict for conflict in conflicts if isinstance(conflict, dict)]

    if version.get("conflict_units") is None:
        conflict_units = sum(
            planner_core._numeric(conflict.get("week_period_units"))
            for conflict in conflicts
        )
    else:
        conflict_units = planner_core._numeric(version.get("conflict_units"))

    if version.get("max_simultaneous_overlaps") is None:
        max_simultaneous_overlaps = fallback_max_simultaneous_overlaps(
            existing,
            added,
        )
    else:
        max_simultaneous_overlaps = max(
            0,
            int(planner_core._numeric(version.get("max_simultaneous_overlaps"))),
        )

    teaching_days = sorted(course_weekdays(all_courses))
    free_days = [weekday for weekday in range(1, 8) if weekday not in teaching_days]
    campuses = course_campuses(all_courses)
    return {
        "total_credits": version_total_credits(version, all_courses),
        "added_credits": version_added_credits(version),
        "added_course_count": len(added),
        "score": planner_core._numeric(version.get("score")),
        "conflict_units": conflict_units,
        "max_simultaneous_overlaps": max_simultaneous_overlaps,
        "campuses": campuses,
        "teaching_days": teaching_days,
        "free_days": free_days,
        "courses": added,
        "workload_warning": (
            version.get("workload_warning")
            if isinstance(version.get("workload_warning"), dict)
            else None
        ),
        "campus_warnings": [
            warning
            for warning in (
                version.get("campus_warnings")
                if isinstance(version.get("campus_warnings"), list)
                else []
            )
            if isinstance(warning, dict)
        ],
    }


def fallback_max_simultaneous_overlaps(
    existing_courses: list[dict[str, Any]],
    selected_courses: list[dict[str, Any]],
) -> int:
    existing_slots = course_slots(existing_courses)
    selected_slots = course_slots(selected_courses)
    maximum = 0
    for slot, selected_ids in selected_slots.items():
        fixed_ids = existing_slots.get(slot, set())
        total_count = len(fixed_ids | selected_ids)
        introduced = max(0, total_count - max(1, len(fixed_ids)))
        maximum = max(maximum, introduced)
    return maximum


def course_slots(
    courses: list[dict[str, Any]],
) -> dict[tuple[int, int, int], set[str]]:
    slots: dict[tuple[int, int, int], set[str]] = {}
    for course in courses:
        identity = course_identity(course)
        meetings = course.get("meetings", [])
        if not isinstance(meetings, list):
            continue
        for meeting in meetings:
            if not isinstance(meeting, dict):
                continue
            try:
                weekday = int(meeting.get("weekday", 0))
            except (TypeError, ValueError):
                continue
            weeks = meeting.get("weeks", [])
            periods = meeting.get("periods", [])
            if not isinstance(weeks, list) or not isinstance(periods, list):
                continue
            for week in weeks:
                for period in periods:
                    try:
                        slot = (weekday, int(week), int(period))
                    except (TypeError, ValueError):
                        continue
                    slots.setdefault(slot, set()).add(identity)
    return slots


def course_weekdays(courses: list[dict[str, Any]]) -> set[int]:
    weekdays: set[int] = set()
    for course in courses:
        meetings = course.get("meetings", [])
        if not isinstance(meetings, list):
            continue
        for meeting in meetings:
            if not isinstance(meeting, dict):
                continue
            try:
                weekday = int(meeting.get("weekday", 0))
            except (TypeError, ValueError):
                continue
            if 1 <= weekday <= 7:
                weekdays.add(weekday)
    return weekdays


def course_campuses(courses: list[dict[str, Any]]) -> list[str]:
    campuses: set[str] = set()
    for course in courses:
        raw_course_campus = str(course.get("campus") or "").strip()
        if raw_course_campus:
            campuses.add(raw_course_campus)
        meetings = course.get("meetings", [])
        if not isinstance(meetings, list):
            continue
        for meeting in meetings:
            if not isinstance(meeting, dict):
                continue
            raw_meeting_campus = str(meeting.get("campus") or "").strip()
            if raw_meeting_campus:
                campuses.add(raw_meeting_campus)
    campus_order = {campus: index for index, campus in enumerate(CAMPUS_LABELS)}
    return sorted(
        campuses,
        key=lambda campus: (campus_order.get(campus, len(campus_order)), campus),
    )


def render_version_summary(schedule: list[dict[str, Any]], version: dict[str, Any]) -> str:
    total_credits = version_total_credits(version, schedule_courses(schedule))
    added_credits = version_added_credits(version)

    parts = [
        f"总学分：{format_number(total_credits)}",
        f"新增课程学分：{format_number(added_credits)}",
        f"新增课程：{len(version.get('courses', []))} 门",
        f"确定性基础分（越高越优）：{format_number(version.get('score', 0))}",
    ]
    constraints = version.get("constraints_summary")
    if isinstance(constraints, dict):
        target = constraints.get("target_credits")
        if isinstance(target, dict) and target.get("min") is not None and target.get("max") is not None:
            parts.append(
                "目标总学分（含已有课程）："
                f"{format_number(target.get('min'))}–{format_number(target.get('max'))}"
            )
        if isinstance(constraints.get("satisfied"), dict):
            parts.append("硬约束：已满足")

    boundary = version.get("search_boundary")
    if isinstance(boundary, dict):
        if boundary.get("optimality_guaranteed") is True:
            parts.append("搜索边界：声明范围内最优")
        elif boundary.get("search_truncated") is True:
            parts.append("搜索边界：已截断，结果不保证全局最优")
        else:
            parts.append("搜索边界：有界搜索")
    else:
        parts.append("兼容推荐模式")
    ranking = version.get("ranking_breakdown")
    if isinstance(ranking, dict):
        parts.extend(
            [
                "LLM must_consider_count："
                f"{format_number(ranking.get('must_consider_count', 0))}",
                f"LLM prefer_count：{format_number(ranking.get('prefer_count', 0))}",
                f"LLM utility_sum：{format_number(ranking.get('utility_sum', 0))}",
                "LLM preferred_credit_distance："
                f"{format_number(ranking.get('preferred_credit_distance', 0))}",
                f"排序策略：{str(version.get('ranking_policy') or '')}",
                "版本顺序由完整排序元组决定；确定性基础分只是后置指标。",
            ]
        )
    return " · ".join(html.escape(part) for part in parts)


def format_number(value: Any) -> str:
    numeric = planner_core._numeric(value)
    return str(int(numeric)) if numeric.is_integer() else f"{numeric:g}"


def format_weekdays(weekdays: list[int]) -> str:
    return "、".join(
        DAYS[weekday - 1]
        for weekday in weekdays
        if 1 <= weekday <= len(DAYS)
    ) or "无"


def format_campuses(campuses: list[str]) -> str:
    return "、".join(
        CAMPUS_LABELS.get(campus, campus)
        for campus in campuses
    ) or "未提供"


def render_compact_course_list(courses: list[dict[str, Any]]) -> str:
    if not courses:
        return '<p class="empty">无</p>'
    items = []
    for course in courses:
        course_name = str(
            course.get("course_name")
            or course.get("course_code")
            or course.get("id")
            or "未命名课程"
        )
        teacher = str(course.get("teacher") or "教师未提供")
        items.append(
            '<li class="course-list-item">'
            f'<span class="course-list-name">{html.escape(course_name)}</span>'
            f'<span class="course-list-teacher">{html.escape(teacher)}</span>'
            "</li>"
        )
    return '<ul class="course-list">' + "".join(items) + "</ul>"


def version_search_truncated(
    version: dict[str, Any],
    global_search_truncated: bool,
) -> bool:
    for field in ("search_boundary", "truncation"):
        value = version.get(field)
        if isinstance(value, dict) and value.get("search_truncated") is not None:
            return bool(value.get("search_truncated"))
    return global_search_truncated


def render_version_warnings(
    metrics: dict[str, Any],
    *,
    search_truncated: bool,
) -> str:
    warning_items: list[str] = []
    workload = metrics.get("workload_warning")
    if isinstance(workload, dict):
        message = str(workload.get("message") or "总学分较高，请人工评估课业负担。")
        warning_items.append(
            "<li><strong>工作量：</strong>"
            + html.escape(message)
            + "</li>"
        )
    for warning in metrics.get("campus_warnings", []):
        message = str(warning.get("message") or "存在需要人工确认的校区衔接提醒。")
        warning_items.append(
            "<li><strong>校区：</strong>"
            + html.escape(message)
            + "</li>"
        )
    if search_truncated:
        warning_items.append(
            "<li><strong>搜索：</strong>搜索已截断，本版不保证全局最优。</li>"
        )
    if not warning_items:
        return '<p class="empty">无工作量、校区或搜索截断警告。</p>'
    return '<ul class="warning-list">' + "".join(warning_items) + "</ul>"


def render_version_comparison(
    versions: list[dict[str, Any]],
    *,
    existing_courses: list[dict[str, Any]],
    global_search_truncated: bool,
) -> tuple[str, str]:
    if not versions:
        return (
            '<p class="empty">无。当前没有可行课表版本。</p>',
            (
                '<section class="card diagnostic-only">'
                "<h2>版本对比</h2>"
                "<p>当前没有可链接的课表版本；请依据上方诊断原因和放宽建议人工调整输入。</p>"
                "</section>"
            ),
        )

    course_lists = [version_courses(version) for version in versions]
    course_maps = [
        {course_identity(course): course for course in courses}
        for courses in course_lists
    ]
    course_id_sets = [set(course_map) for course_map in course_maps]
    common_ids = set.intersection(*course_id_sets)
    common_courses = [
        course
        for course in course_lists[0]
        if course_identity(course) in common_ids
    ]
    common_html = render_compact_course_list(common_courses)

    base_ids = course_id_sets[0]
    base_map = course_maps[0]
    cards: list[str] = []
    for index, (version, courses, course_map, course_ids) in enumerate(
        zip(versions, course_lists, course_maps, course_id_sets),
        start=1,
    ):
        other_ids: set[str] = set()
        for other_index, other_set in enumerate(course_id_sets):
            if other_index != index - 1:
                other_ids.update(other_set)
        unique_courses = [
            course
            for course in courses
            if course_identity(course) not in other_ids
        ]
        if index == 1:
            added_relative = []
            removed_relative = []
            relative_note = '<p class="empty">基准版本</p>'
        else:
            added_relative = [
                course
                for course in courses
                if course_identity(course) not in base_ids
            ]
            removed_relative = [
                course
                for identity, course in base_map.items()
                if identity not in course_ids
            ]
            relative_note = ""

        metrics = version_comparison_metrics(version, existing_courses)
        metric_values = [
            ("总学分", format_number(metrics["total_credits"])),
            ("新增课程学分", format_number(metrics["added_credits"])),
            ("新增课程数", f'{metrics["added_course_count"]} 门'),
            ("确定性基础分（越高越优）", format_number(metrics["score"])),
            ("冲突单元", format_number(metrics["conflict_units"])),
            ("最大同时重叠", str(metrics["max_simultaneous_overlaps"])),
            ("校区", format_campuses(metrics["campuses"])),
            ("上课日", format_weekdays(metrics["teaching_days"])),
            ("空闲日", format_weekdays(metrics["free_days"])),
        ]
        ranking = version.get("ranking_breakdown")
        ranking_note = ""
        if isinstance(ranking, dict):
            metric_values.extend(
                [
                    (
                        "LLM must_consider_count",
                        format_number(ranking.get("must_consider_count", 0)),
                    ),
                    (
                        "LLM prefer_count",
                        format_number(ranking.get("prefer_count", 0)),
                    ),
                    (
                        "LLM utility_sum",
                        format_number(ranking.get("utility_sum", 0)),
                    ),
                    (
                        "LLM preferred_credit_distance",
                        format_number(ranking.get("preferred_credit_distance", 0)),
                    ),
                    (
                        "排序策略",
                        str(version.get("ranking_policy") or ""),
                    ),
                ]
            )
            ranking_note = (
                '<p class="ranking-note">'
                "LLM 模式下，版本顺序由完整排序元组决定；"
                "确定性基础分只是后置指标。"
                "</p>"
            )
        metric_html = "".join(
            "<div>"
            f"<dt>{html.escape(label)}</dt>"
            f"<dd>{html.escape(value)}</dd>"
            "</div>"
            for label, value in metric_values
        )
        link_name = f"version-{index:03d}.html"
        cards.append(
            f"""
<article class="version-card" data-version-index="{index:03d}">
  <div class="version-heading">
    <h3>版本 {index:03d}</h3>
    <a href="{link_name}">打开详细交互课表</a>
  </div>
  <dl class="metric-grid">{metric_html}</dl>
  {ranking_note}
  <h4>本版全部新增课程</h4>
  {render_compact_course_list(courses)}
  <h4>本版独有课程</h4>
  {render_compact_course_list(unique_courses)}
  <div class="diff-grid">
    <div><h4>相对版本 001 增加</h4>{relative_note or render_compact_course_list(added_relative)}</div>
    <div><h4>相对版本 001 移除</h4>{relative_note or render_compact_course_list(removed_relative)}</div>
  </div>
  <h4>工作量、校区与搜索警告</h4>
  {render_version_warnings(metrics, search_truncated=version_search_truncated(version, global_search_truncated))}
</article>
"""
        )
    return common_html, "".join(cards)


def render_llm_advisory_html(
    advisory: Any,
    *,
    version: dict[str, Any] | None = None,
) -> str:
    """Render attempted advisory metadata and strictly mapped course advice."""
    if not isinstance(advisory, dict):
        return ""

    application_state = "applied" if advisory.get("applied") is True else "degraded"
    application_label = "已应用" if application_state == "applied" else "已降级"
    status = str(advisory.get("status") or application_state)
    provider = str(
        advisory.get("provider")
        or advisory.get("provider_alias")
        or ""
    )
    model = str(
        advisory.get("model")
        or advisory.get("model_alias")
        or ""
    )
    ranking_policy = str(
        advisory.get("ranking_policy")
        or (
            version.get("ranking_policy")
            if isinstance(version, dict)
            else ""
        )
        or ""
    )
    raw_reason_codes = advisory.get("reason_codes", [])
    reason_codes = raw_reason_codes if isinstance(raw_reason_codes, list) else []
    reason_code_items = "".join(
        f"<li><code>{html.escape(str(reason_code))}</code></li>"
        for reason_code in reason_codes
    )
    course_advice_html = render_selected_course_advice(version, advisory)
    return (
        '<section class="card llm-advisory" '
        f'data-llm-advisory-state="{html.escape(application_state)}" '
        'style="margin-top:18px;padding:18px;border:1px solid #cbd5e1;'
        'border-radius:10px;background:#fff">'
        "<h2>LLM 建议</h2>"
        '<dl class="summary-grid" style="display:grid;grid-template-columns:180px 1fr;gap:8px 14px">'
        f"<dt>应用状态</dt><dd>{html.escape(application_label)}"
        f"（<code>{html.escape(status)}</code>）</dd>"
        f"<dt>Provider 别名</dt><dd><code>{html.escape(provider)}</code></dd>"
        f"<dt>Model 别名</dt><dd><code>{html.escape(model)}</code></dd>"
        f"<dt>排序策略</dt><dd><code>{html.escape(ranking_policy)}</code></dd>"
        "</dl>"
        "<h3>原因码</h3>"
        '<ul class="diagnostic-list">'
        f'{reason_code_items or "<li><span>无</span></li>"}'
        "</ul>"
        f"{course_advice_html}"
        "</section>"
    )


def render_selected_course_advice(
    version: dict[str, Any] | None,
    advisory: dict[str, Any],
) -> str:
    """Render selected-course advice, or every mapped item on the summary."""
    raw_mapping = advisory.get("advice_by_course_id")
    if not isinstance(raw_mapping, dict):
        return ""

    courses = (
        version_courses(version)
        if isinstance(version, dict)
        else [
            {"id": course_id, "course_name": course_id}
            for course_id in sorted(raw_mapping)
        ]
    )
    cards: list[str] = []
    for course in courses:
        course_id = str(course.get("id") or "")
        advice = raw_mapping.get(course_id)
        if not isinstance(advice, dict):
            continue
        course_name = str(
            course.get("course_name")
            or course.get("course_code")
            or course_id
            or "未命名课程"
        )
        priority = str(advice.get("priority") or "")
        raw_utility_score = advice.get("utility_score")
        utility_score = (
            ""
            if raw_utility_score is None
            else str(raw_utility_score)
        )
        confidence = str(advice.get("confidence") or "")
        raw_reasons = advice.get("reasons", [])
        reasons = raw_reasons if isinstance(raw_reasons, list) else []
        reason_items: list[str] = []
        for reason in reasons:
            if not isinstance(reason, dict):
                continue
            reason_type = html.escape(str(reason.get("type") or ""))
            message = html.escape(str(reason.get("message") or ""))
            raw_evidence_refs = reason.get("evidence_refs", [])
            evidence_refs = (
                raw_evidence_refs
                if isinstance(raw_evidence_refs, list)
                else []
            )
            evidence_html = "、".join(
                f"<code>{html.escape(str(reference))}</code>"
                for reference in evidence_refs
            ) or "无"
            reason_items.append(
                "<li>"
                f"<div><code>{reason_type}</code> <span>{message}</span></div>"
                f"<div><strong>证据：</strong>{evidence_html}</div>"
                "</li>"
            )
        cards.append(
            '<article class="llm-course-advice" '
            f'data-course-id="{html.escape(course_id)}" '
            'style="margin-top:12px;padding:12px;border:1px solid #dbe4ee;'
            'border-radius:8px;background:#f8fafc">'
            f"<h4>{html.escape(course_name)} "
            f"<code>{html.escape(course_id)}</code></h4>"
            '<dl class="summary-grid" style="display:grid;grid-template-columns:180px 1fr;gap:8px 14px">'
            f"<dt>优先级</dt><dd><code>{html.escape(priority)}</code></dd>"
            f"<dt>效用分</dt><dd>{html.escape(utility_score)}</dd>"
            f"<dt>置信度</dt><dd><code>{html.escape(confidence)}</code></dd>"
            "</dl>"
            "<h5>建议理由</h5>"
            '<ul class="diagnostic-list">'
            f'{("".join(reason_items)) or "<li><span>无</span></li>"}'
            "</ul>"
            "</article>"
        )
    if not cards:
        return ""
    return "<h3>入选课程建议</h3>" + "".join(cards)


def render_recommendation_summary_html(
    recommendations: dict[str, Any],
    audit: dict[str, Any] | None = None,
    *,
    data: dict[str, Any] | None = None,
) -> str:
    versions = recommendation_versions(recommendations)
    feasibility = recommendations.get("feasibility", {})
    if not isinstance(feasibility, dict):
        feasibility = {}
    status = str(
        feasibility.get("status")
        or ("feasible" if versions else "unknown_due_to_truncation")
    )
    status_labels = {
        "feasible": "可行",
        "infeasible": "不可行",
        "unknown_due_to_truncation": "搜索已截断，尚不能判断可行性",
    }
    status_label = status_labels.get(status, status)

    reason_labels = {
        "search_truncated_before_feasibility_proven": "搜索在证明可行性前已截断",
        "must_include_exclude_conflict": "同一课程同时出现在必选和排除约束中",
        "must_exclude_fixed_existing_course": "排除约束指向固定的已有课程",
        "must_include_unavailable": "必选课程在当前候选范围内不可用",
        "allowed_campuses_filtered_candidates": "允许校区过滤掉了候选课程",
        "avoid_time_windows_filtered_candidates": "避开时段过滤掉了候选课程",
        "conflict_limit_pruned_combinations": "冲突上限淘汰了候选组合",
        "same_course_section_exclusion": "同课不同课堂互斥淘汰了候选组合",
        "target_credits_unreachable": "已有课程与当前候选无法达到最终学期总学分目标",
        "no_feasible_schedule_found": "声明的搜索范围内没有找到可行课表",
        "no_legacy_recommendation": "兼容推荐模式没有生成候选版本",
    }
    reason_codes = feasibility.get("reason_codes", [])
    if not isinstance(reason_codes, list):
        reason_codes = []
    reason_items = "".join(
        "<li><code>"
        + html.escape(str(code))
        + "</code><span>"
        + html.escape(reason_labels.get(str(code), str(code)))
        + "</span></li>"
        for code in reason_codes
    )

    suggestions = feasibility.get("relaxation_suggestions", [])
    if not isinstance(suggestions, list):
        suggestions = []
    suggestion_items = ""
    for suggestion in suggestions:
        if not isinstance(suggestion, dict):
            continue
        constraint = html.escape(str(suggestion.get("constraint", "")))
        message = html.escape(str(suggestion.get("message", "")))
        suggestion_items += f"<li><code>{constraint}</code><span>{message}</span></li>"

    assessment = audit.get("assessment", {}) if isinstance(audit, dict) else {}
    if not isinstance(assessment, dict):
        assessment = {}
    assessment_status = str(assessment.get("status") or "not_provided")
    assessment_labels = {
        "not_assessable": "不可评估：缺少有效培养要求",
        "provisional": "暂定：有培养要求，但未提供成绩或已修课程",
        "assessed": "已评估：已明确提供成绩或已修课程输入",
        "not_provided": "本次渲染未提供培养方案审计文件",
    }
    needs_confirmation_count = assessment.get("needs_confirmation_count")
    confirmation_text = (
        "未提供"
        if needs_confirmation_count is None
        else str(needs_confirmation_count)
    )
    claim_ceiling = str(
        assessment.get("claim_ceiling")
        or "planning_aid_not_official_graduation_audit"
    )

    search_summary = recommendations.get("search_summary", {})
    if not isinstance(search_summary, dict):
        search_summary = {}
    raw_truncated = search_summary.get("search_truncated")
    truncated = raw_truncated is True
    truncated_text = (
        "是"
        if raw_truncated is True
        else "否"
        if raw_truncated is False
        else "未知"
    )
    compatibility_mode = bool(search_summary.get("compatibility_mode"))
    existing_courses = (
        [
            course
            for course in data.get("existing_courses", [])
            if isinstance(course, dict)
        ]
        if isinstance(data, dict) and isinstance(data.get("existing_courses"), list)
        else []
    )
    common_courses_html, version_cards_html = render_version_comparison(
        versions,
        existing_courses=existing_courses,
        global_search_truncated=truncated,
    )
    boundary_warnings = []
    if truncated:
        boundary_warnings.append(
            "<li><strong>搜索截断：</strong>候选预筛或搜索剪枝可能遗漏更高分课表，不能据此声称全局最优。</li>"
        )
    if compatibility_mode:
        boundary_warnings.append(
            "<li><strong>兼容推荐：</strong>当前结果来自旧兼容推荐路径，缺失指标由课程对象确定性计算。</li>"
        )
    boundary_warning_html = (
        '<ul class="warning-list">' + "".join(boundary_warnings) + "</ul>"
        if boundary_warnings
        else '<p class="empty">无搜索截断或兼容模式警告。</p>'
    )
    advisory_html = render_llm_advisory_html(
        recommendations.get("llm_advisory")
    )
    version_count = len(versions)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>USTC 课表版本对比总览</title>
<style>
body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: #1f2937; background: #f5f7fb; }}
main {{ max-width: 1180px; margin: 32px auto; padding: 0 18px 32px; }}
h1 {{ margin-bottom: 8px; }}
.lead {{ color: #475569; }}
.card {{ margin-top: 18px; padding: 18px; border: 1px solid #d8e0ea; border-radius: 10px; background: white; }}
.status {{ font-size: 22px; font-weight: 800; }}
.summary-grid {{ display: grid; grid-template-columns: 180px 1fr; gap: 8px 14px; }}
dt {{ color: #64748b; font-size: 13px; }}
dd {{ margin: 3px 0 0; font-weight: 700; overflow-wrap: anywhere; }}
ul {{ padding: 0; list-style: none; }}
.diagnostic-list li {{ display: grid; grid-template-columns: minmax(220px, auto) 1fr; gap: 12px; margin-top: 8px; padding: 10px; background: #f8fafc; border-radius: 6px; }}
code {{ overflow-wrap: anywhere; color: #0f4c81; }}
.boundary {{ color: #9f1239; font-weight: 650; }}
.version-card {{ margin-top: 18px; padding: 18px; border: 1px solid #cbd5e1; border-radius: 10px; background: #fff; box-shadow: 0 2px 8px rgba(15, 23, 42, .05); }}
.version-heading {{ display: flex; align-items: center; justify-content: space-between; gap: 16px; }}
.version-heading h3 {{ margin: 0; }}
.version-heading a {{ display: inline-flex; padding: 8px 12px; border-radius: 6px; background: #1d4ed8; color: #fff; font-weight: 750; text-decoration: none; }}
.metric-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 16px 0; }}
.metric-grid > div {{ min-width: 0; padding: 10px; border-radius: 7px; background: #f8fafc; }}
.course-list {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 16px; }}
.course-list-item {{ display: inline-flex; gap: 6px; align-items: baseline; max-width: 100%; padding: 7px 9px; border: 1px solid #dbe4ee; border-radius: 999px; background: #f8fafc; }}
.course-list-name {{ font-weight: 750; overflow-wrap: anywhere; }}
.course-list-teacher {{ color: #64748b; font-size: 13px; overflow-wrap: anywhere; }}
.course-list-teacher::before {{ content: "· "; }}
.diff-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
.warning-list {{ display: grid; gap: 8px; margin: 8px 0 0; }}
.warning-list li {{ padding: 10px 12px; border: 1px solid #fed7aa; border-radius: 7px; background: #fff7ed; overflow-wrap: anywhere; }}
.empty {{ color: #64748b; }}
.diagnostic-only {{ border-color: #fda4af; }}
@media (max-width: 820px) {{
  .metric-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .diff-grid {{ grid-template-columns: 1fr; }}
  .diagnostic-list li {{ grid-template-columns: 1fr; }}
}}
</style>
</head>
<body>
<main>
<h1>课表版本对比总览</h1>
<p class="lead">这是规划辅助结果，不是学校官方毕业审核，也不会自动修改或提交选课请求。</p>
<section class="card">
  <div class="status" data-feasibility-status="{html.escape(status)}">{html.escape(status_label)}</div>
  <dl class="summary-grid">
    <dt>课表版本数</dt><dd>{version_count}</dd>
    <dt>搜索是否截断</dt><dd>{truncated_text}</dd>
  </dl>
  <h2>搜索边界警告</h2>
  {boundary_warning_html}
  <h2>诊断原因</h2>
  <ul class="diagnostic-list">{reason_items or '<li><span>无</span><span>已找到满足声明约束的课表版本。</span></li>'}</ul>
  <h2>可考虑放宽的已声明约束</h2>
  <ul class="diagnostic-list">{suggestion_items or '<li><span>无</span><span>系统不会自动更改用户约束。</span></li>'}</ul>
</section>{advisory_html}
<section class="card">
  <h2>培养方案审计可信度</h2>
  <dl class="summary-grid">
    <dt>状态</dt><dd data-assessment-status="{html.escape(assessment_status)}">{html.escape(assessment_labels.get(assessment_status, assessment_status))}</dd>
    <dt>待确认项</dt><dd>{html.escape(confirmation_text)}</dd>
    <dt>结论上限</dt><dd><code>{html.escape(claim_ceiling)}</code></dd>
  </dl>
  <p class="boundary">培养要求之间的学分按独立要求计算；跨要求复用仍需学校规则或人工确认。</p>
</section>
<section class="card">
  <h2>所有版本共有课程</h2>
  {common_courses_html}
</section>
<section class="card">
  <h2>版本指标与课程差异</h2>
  {version_cards_html}
</section>
</main>
</body>
</html>
"""


def render_html(
    schedule: list[dict[str, Any]],
    version: dict[str, Any],
    index: int,
    llm_advisory: dict[str, Any] | None = None,
) -> str:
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
    advisory_html = render_llm_advisory_html(
        llm_advisory,
        version=version,
    )
    conflict_items = "\n".join(
        "<li><strong>"
        + html.escape(str(conflict.get("left_course_name", "")))
        + " / "
        + html.escape(str(conflict.get("right_course_name", "")))
        + "</strong><span>"
        + html.escape(
            f"星期{conflict.get('weekday')} · 周{conflict.get('weeks')} · 第{conflict.get('periods')}节"
        )
        + "</span></li>"
        for conflict in version.get("conflicts", [])
        if isinstance(conflict, dict)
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
<div class="summary">{render_version_summary(schedule, version)}</div>{advisory_html}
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
<button type="button" class="{html.escape(' '.join(classes))}" data-course-id="{html.escape(course_id)}" onclick="selectCourse(this.dataset.courseId)" style="grid-column:{weekday + 2};grid-row:{row_start}/{row_end};" title="{html.escape(course_title(course))}" aria-label="{html.escape(course_title(course))}">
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
    return f'<tr {attr_text} onclick="selectCourse(this.dataset.courseId)">{td_text}</tr>'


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

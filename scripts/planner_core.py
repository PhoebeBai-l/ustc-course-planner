"""Core data helpers for the USTC course planner skill."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None


REQUIRED_TOP_LEVEL = {
    "student_profile",
    "existing_courses",
    "candidate_courses",
    "training_requirements",
    "substitution_relations",
    "preferences",
    "settings",
}

CAMPUSES = {"east", "west", "central", "high_tech", "remote", "unknown"}
MAIN_CAMPUSES = {"east", "west", "central"}
REMOTE_CAMPUSES = {"high_tech", "remote"}

SCORE_TRAINING_REQUIRED = 1000
SCORE_TRAINING_ELECTIVE = 500
SCORE_SUBSTITUTION = 350
SCORE_INTEREST_DIRECTION = 120
SCORE_INTEREST_COURSE = 180
PENALTY_CONFLICT_PER_WEEK_PERIOD = 40
PENALTY_WORKLOAD_HEAVY = 120
SCORE_QUALITY_EXCELLENT = 140
SCORE_QUALITY_GOOD = 90
SCORE_QUALITY_OK = 40
SCORE_QUALITY_LEARNING_VALUE = 60
PENALTY_QUALITY_POOR = 120
PENALTY_QUALITY_HEAVY_WORKLOAD = 40


def load_data(path: str) -> dict[str, Any]:
    """Load normalized planner data from JSON or YAML."""
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() in {".yaml", ".yml"}:
        if yaml is None:
            raise RuntimeError("PyYAML is required to read YAML input")
        loaded = yaml.safe_load(text)
    else:
        loaded = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError("normalized input must be a JSON/YAML object")
    return loaded


def validate_data(data: dict[str, Any]) -> list[str]:
    """Return validation errors for normalized planner data."""
    errors: list[str] = []
    missing = sorted(REQUIRED_TOP_LEVEL - set(data))
    errors.extend(f"missing top-level field: {field}" for field in missing)
    if missing:
        return errors

    for field in ("existing_courses", "candidate_courses", "training_requirements", "substitution_relations"):
        if not isinstance(data.get(field), list):
            errors.append(f"{field} must be a list")

    if not isinstance(data.get("student_profile"), dict):
        errors.append("student_profile must be an object")
    if not isinstance(data.get("preferences"), dict):
        errors.append("preferences must be an object")
    if not isinstance(data.get("settings"), dict):
        errors.append("settings must be an object")
    else:
        errors.extend(_validate_target_credits(data["settings"].get("target_credits")))

    constraints = data.get("constraints")
    if constraints is not None:
        errors.extend(_validate_solver_constraints(constraints))

    for collection_name in ("existing_courses", "candidate_courses"):
        courses = data.get(collection_name, [])
        if not isinstance(courses, list):
            continue
        for index, course in enumerate(courses):
            prefix = f"{collection_name}[{index}]"
            if not isinstance(course, dict):
                errors.append(f"{prefix} must be an object")
                continue
            if not course.get("id"):
                errors.append(f"{prefix}.id is required")
            if not course.get("course_name"):
                errors.append(f"{prefix}.course_name is required")
            campus = course.get("campus", "unknown")
            if campus not in CAMPUSES:
                errors.append(f"{prefix}.campus must be one of {sorted(CAMPUSES)}")
            meetings = course.get("meetings")
            if not isinstance(meetings, list) or not meetings:
                errors.append(f"{prefix}.meetings must be a non-empty list")
                continue
            for meeting_index, meeting in enumerate(meetings):
                errors.extend(_validate_meeting(meeting, f"{prefix}.meetings[{meeting_index}]"))
    return errors


def _validate_target_credits(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, dict):
        return ["settings.target_credits must be an object"]
    errors: list[str] = []
    numeric: dict[str, float | None] = {}
    for key in ("min", "preferred", "max"):
        if key not in value:
            errors.append(f"settings.target_credits.{key} is required")
        item = value.get(key)
        if item is None:
            numeric[key] = None
        elif isinstance(item, (int, float)) and not isinstance(item, bool) and item >= 0:
            numeric[key] = float(item)
        else:
            numeric[key] = None
            errors.append(
                f"settings.target_credits.{key} must be a non-negative number or null"
            )
    minimum = numeric["min"]
    preferred = numeric["preferred"]
    maximum = numeric["max"]
    if minimum is not None and preferred is not None and minimum > preferred:
        errors.append("settings.target_credits must satisfy min <= preferred")
    if preferred is not None and maximum is not None and preferred > maximum:
        errors.append("settings.target_credits must satisfy preferred <= max")
    if minimum is not None and maximum is not None and minimum > maximum:
        errors.append("settings.target_credits must satisfy min <= max")
    return errors


def _validate_solver_constraints(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return ["constraints must be an object"]
    errors: list[str] = []
    for key in ("must_include", "must_exclude"):
        items = value.get(key)
        if items is not None and (
            not isinstance(items, list)
            or not all(isinstance(item, str) and item.strip() for item in items)
        ):
            errors.append(f"constraints.{key} must be a list of non-empty strings")
    campuses = value.get("allowed_campuses")
    if campuses is not None and (
        not isinstance(campuses, list)
        or not all(campus in CAMPUSES for campus in campuses)
    ):
        errors.append(
            f"constraints.allowed_campuses must contain only {sorted(CAMPUSES)}"
        )
    for key in ("max_conflict_units", "max_simultaneous_overlaps"):
        item = value.get(key)
        if item is not None and (
            not isinstance(item, int)
            or isinstance(item, bool)
            or item < 0
        ):
            errors.append(f"constraints.{key} must be a non-negative integer or null")
    windows = value.get("avoid_time_windows")
    if windows is not None:
        if not isinstance(windows, list):
            errors.append("constraints.avoid_time_windows must be a list")
        else:
            for index, window in enumerate(windows):
                if not isinstance(window, dict):
                    errors.append(
                        f"constraints.avoid_time_windows[{index}] must be an object"
                    )
                    continue
                weekday = window.get("weekday")
                periods = window.get("periods")
                if (
                    not isinstance(weekday, int)
                    or isinstance(weekday, bool)
                    or not 1 <= weekday <= 7
                ):
                    errors.append(
                        f"constraints.avoid_time_windows[{index}].weekday must be an integer from 1 to 7"
                    )
                if (
                    not isinstance(periods, list)
                    or not periods
                    or not all(
                        isinstance(period, int)
                        and not isinstance(period, bool)
                        and 1 <= period <= 13
                        for period in periods
                    )
                ):
                    errors.append(
                        f"constraints.avoid_time_windows[{index}].periods must contain integers from 1 to 13"
                    )
    free_days = value.get("desired_free_days")
    if free_days is not None and (
        not isinstance(free_days, list)
        or not all(
            isinstance(day, int)
            and not isinstance(day, bool)
            and 1 <= day <= 7
            for day in free_days
        )
    ):
        errors.append("constraints.desired_free_days must contain integers from 1 to 7")
    return errors


def _validate_meeting(meeting: Any, prefix: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(meeting, dict):
        return [f"{prefix} must be an object"]
    weekday = meeting.get("weekday")
    if not isinstance(weekday, int) or weekday < 1 or weekday > 7:
        errors.append(f"{prefix}.weekday must be an integer from 1 to 7")
    periods = meeting.get("periods")
    if not isinstance(periods, list) or not periods or not all(isinstance(item, int) and 1 <= item <= 13 for item in periods):
        errors.append(f"{prefix}.periods must be non-empty integers from 1 to 13")
    weeks = meeting.get("weeks")
    if not isinstance(weeks, list) or not weeks or not all(isinstance(item, int) and item > 0 for item in weeks):
        errors.append(f"{prefix}.weeks must be non-empty positive integers")
    campus = meeting.get("campus", "unknown")
    if campus not in CAMPUSES:
        errors.append(f"{prefix}.campus must be one of {sorted(CAMPUSES)}")
    return errors


def infer_campus(location: str) -> str:
    """Infer a normalized USTC campus from a raw location string."""
    text = (location or "").strip().lower()
    if not text:
        return "unknown"
    if (
        "高新" in text
        or "高新区" in text
        or "高新园区" in text
        or "高新校区" in text
        or "高新" in location
        or text.startswith("g")
        or re.search(r"\bgt\s*[-_]?\s*[a-z]?\d*", text, re.IGNORECASE)
        or re.search(r"\bgb\s*[-_]?\s*[a-z]?\d*", text, re.IGNORECASE)
        or "图书馆教学中心" in location
        or "师生活动中心" in location
        or "信智楼" in location
    ):
        return "high_tech"
    if "国金院" in location or "国际金融研究院" in location or "国际金融" in location:
        return "remote"
    if "西区" in text or "west" in text or re.search(r"\b3\s*[abc]\b", text, re.IGNORECASE) or re.search(r"\b3[abc]\d*", text, re.IGNORECASE):
        return "west"
    if "东区" in text or "east" in text:
        return "east"
    if "中区" in text or "central" in text:
        return "central"
    return "unknown"


def parse_weeks(value: str | list[int]) -> set[int]:
    """Parse week strings such as '1-3,5,7-8' into a set of week numbers."""
    if isinstance(value, list):
        return {int(item) for item in value}
    weeks: set[int] = set()
    for part in re.split(r"[,，]\s*", value.strip()):
        if not part:
            continue
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            weeks.update(range(min(start, end), max(start, end) + 1))
        elif part.isdigit():
            weeks.add(int(part))
    return weeks


def normalize_meeting(meeting: dict[str, Any], fallback_location: str = "", fallback_campus: str = "unknown") -> dict[str, Any]:
    """Return a meeting with parsed weeks and inferred campus defaults."""
    location = meeting.get("location") or fallback_location
    explicit_campus = meeting.get("campus")
    if explicit_campus in CAMPUSES and explicit_campus != "unknown":
        campus = explicit_campus
    elif fallback_campus in CAMPUSES and fallback_campus != "unknown":
        campus = fallback_campus
    else:
        campus = infer_campus(location)
    weeks = sorted(parse_weeks(meeting.get("weeks", [])))
    periods = [int(period) for period in meeting.get("periods", [])]
    return {
        **meeting,
        "weekday": int(meeting["weekday"]),
        "periods": periods,
        "weeks": weeks,
        "location": location,
        "campus": campus if campus in CAMPUSES else "unknown",
    }


def normalize_course_meetings(course: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow course copy with normalized meeting defaults."""
    location = course.get("location", "")
    explicit_campus = course.get("campus")
    campus = explicit_campus if explicit_campus in CAMPUSES and explicit_campus != "unknown" else infer_campus(location)
    normalized = dict(course)
    normalized["campus"] = campus if campus in CAMPUSES else "unknown"
    normalized["meetings"] = [
        normalize_meeting(meeting, fallback_location=location, fallback_campus=normalized["campus"])
        for meeting in course.get("meetings", [])
    ]
    return normalized


def meetings_conflict(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | None:
    """Return conflict details when two meetings overlap by weekday, week, and period."""
    if left.get("weekday") != right.get("weekday"):
        return None
    weeks = sorted(set(left.get("weeks", [])) & set(right.get("weeks", [])))
    periods = sorted(set(left.get("periods", [])) & set(right.get("periods", [])))
    if not weeks or not periods:
        return None
    return {
        "weekday": left["weekday"],
        "weeks": weeks,
        "periods": periods,
        "week_period_units": len(weeks) * len(periods),
    }


def generate_recommendations(
    data: dict[str, Any],
    limit: int | None = None,
    *,
    beam_width: int | None = None,
    candidate_limit: int | None = None,
    validated_advice_by_course_id: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Generate deterministic ranked timetable recommendation versions."""
    return generate_recommendation_result(
        data,
        limit=limit,
        beam_width=beam_width,
        candidate_limit=candidate_limit,
        validated_advice_by_course_id=validated_advice_by_course_id,
    )["versions"]


def generate_recommendation_result(
    data: dict[str, Any],
    limit: int | None = None,
    *,
    beam_width: int | None = None,
    candidate_limit: int | None = None,
    validated_advice_by_course_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return versions and the applicable search/constraint boundary."""
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    target_credits = settings.get("target_credits")
    target_is_v2_default = isinstance(target_credits, dict) and all(
        target_credits.get(key) is None for key in ("min", "preferred", "max")
    )
    if "target_credits" in settings and not target_is_v2_default:
        from schedule_solver import solve_schedules

        return solve_schedules(
            data,
            limit=limit,
            beam_width=beam_width,
            candidate_limit=candidate_limit,
            validated_advice_by_course_id=validated_advice_by_course_id,
        )

    versions = _generate_legacy_recommendations(data, limit=limit)
    return {
        "versions": versions,
        "search_summary": {
            "algorithm": "legacy_single_pair_enumeration",
            "compatibility_mode": True,
            "candidate_count_input": len(data.get("candidate_courses", [])),
            "search_truncated": limit is not None and len(versions) >= limit,
            "optimality_guaranteed": False,
            "optimality_scope": "legacy one-or-two-candidate schedules only",
            "optimality_reason": "settings.target_credits is absent, so legacy behavior is preserved",
        },
        "constraints_summary": {
            "target_credits": None,
            "compatibility_mode": True,
        },
        "feasibility": {
            "status": "feasible" if versions else "infeasible",
            "reason_codes": [] if versions else ["no_legacy_recommendation"],
            "relaxation_suggestions": [],
        },
    }


def _generate_legacy_recommendations(data: dict[str, Any], limit: int | None = None) -> list[dict[str, Any]]:
    """Preserve the v0.1 one-or-two-candidate behavior when no credit target exists."""
    existing = [normalize_course_meetings(course) for course in data.get("existing_courses", [])]
    candidates = [normalize_course_meetings(course) for course in data.get("candidate_courses", [])]
    scored_candidates: list[dict[str, Any]] = []
    for candidate in candidates:
        hard_violations = campus_hard_violations(existing, [candidate])
        if hard_violations:
            continue
        score, explanations = score_course(candidate, data)
        conflicts = introduced_conflicts(existing, [candidate])
        workload = workload_warning(existing, [candidate], data.get("settings", {}))
        score -= sum(conflict["week_period_units"] * PENALTY_CONFLICT_PER_WEEK_PERIOD for conflict in conflicts)
        if workload:
            score -= PENALTY_WORKLOAD_HEAVY
        scored_candidates.append(
            {
                "candidate": candidate,
                "score": score,
                "explanations": explanations,
                "conflicts": conflicts,
                "workload_warning": workload,
            }
        )

    versions: list[dict[str, Any]] = []
    for item in scored_candidates:
        versions.append(_version_from_items([item], existing, data))

    for left_index, left in enumerate(scored_candidates):
        for right in scored_candidates[left_index + 1 :]:
            selected = [left["candidate"], right["candidate"]]
            hard_violations = campus_hard_violations(existing, selected)
            if hard_violations:
                continue
            versions.append(_version_from_items([left, right], existing, data))

    deduped: dict[tuple[str, ...], dict[str, Any]] = {}
    for version in versions:
        key = tuple(sorted(course["id"] for course in version["courses"]))
        if key not in deduped or version["score"] > deduped[key]["score"]:
            deduped[key] = version
    ranked = sorted(deduped.values(), key=lambda item: item["score"], reverse=True)
    if limit is not None:
        return ranked[:limit]
    return ranked


def score_course(course: dict[str, Any], data: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    training_score, training_reasons = course_training_plan_score(
        course,
        data.get("training_requirements", []),
        data.get("substitution_relations", []),
    )
    interest_score = course_interest_score(course, data.get("preferences", {}))
    quality_score, quality_reasons = course_quality_score(course, data.get("course_quality_signals", []))
    explanations = training_reasons
    if interest_score:
        explanations.append({"type": "interest", "course_id": course["id"], "message": "课程匹配方向、知识点、目标课程或偏好教师。"})
    explanations.extend(quality_reasons)
    return training_score + interest_score + quality_score, explanations


def course_interest_score(course: dict[str, Any], preferences: dict[str, Any]) -> int:
    haystack = " ".join(
        str(course.get(field, ""))
        for field in ("course_name", "course_code", "teacher", "course_type")
    ).lower()
    score = 0
    for direction in preferences.get("directions", []):
        if str(direction).lower() in haystack:
            score += SCORE_INTEREST_DIRECTION
    for point in preferences.get("knowledge_points", []):
        if str(point).lower() in haystack:
            score += SCORE_INTEREST_DIRECTION
    for target in preferences.get("target_courses", []):
        if str(target).lower() in haystack:
            score += SCORE_INTEREST_COURSE
    for teacher in preferences.get("preferred_teachers", []):
        if str(teacher).lower() in haystack:
            score += SCORE_INTEREST_COURSE
    return score


def course_training_plan_score(
    course: dict[str, Any],
    requirements: list[dict[str, Any]],
    substitutions: list[dict[str, Any]],
) -> tuple[int, list[dict[str, Any]]]:
    score = 0
    reasons: list[dict[str, Any]] = []
    course_code = course.get("course_code")
    course_name = course.get("course_name")
    for requirement in requirements:
        if course_code == requirement.get("course_code") or course_name == requirement.get("course_name"):
            if requirement.get("required"):
                score += SCORE_TRAINING_REQUIRED
                reason_type = "training_plan"
                message = "直接满足培养方案必修要求。"
            else:
                score += SCORE_TRAINING_ELECTIVE
                reason_type = "training_plan"
                message = "满足培养方案选修或方向要求。"
            reasons.append({"type": reason_type, "course_id": course["id"], "requirement_id": requirement.get("id"), "message": message})
    for relation in substitutions:
        if course_code == relation.get("target_course_code") or course_name == relation.get("target_course_name"):
            score += SCORE_SUBSTITUTION
            reasons.append(
                {
                    "type": "substitution",
                    "course_id": course["id"],
                    "source_course_code": relation.get("source_course_code"),
                    "message": "可作为培养方案课程的替代选择。",
                }
            )
    return score, reasons


def course_quality_score(course: dict[str, Any], signals: list[dict[str, Any]]) -> tuple[int, list[dict[str, Any]]]:
    """Return advisory score from iCourse/course-quality evidence."""
    signal = _quality_signal_for_course(course, signals)
    if not signal:
        return 0, []
    score = 0
    reasons: list[dict[str, Any]] = []
    rating = _numeric_or_none(signal.get("rating"))
    if rating is not None:
        if rating >= 9:
            score += SCORE_QUALITY_EXCELLENT
        elif rating >= 8:
            score += SCORE_QUALITY_GOOD
        elif rating >= 7:
            score += SCORE_QUALITY_OK
        elif rating < 5:
            score -= PENALTY_QUALITY_POOR
        elif rating < 6:
            score -= PENALTY_QUALITY_POOR // 2
    learning_value = str(signal.get("learning_value", ""))
    if any(word in learning_value for word in ("很大", "较大", "大", "高", "好")):
        score += SCORE_QUALITY_LEARNING_VALUE
    elif any(word in learning_value for word in ("很小", "较小", "小", "低", "差")):
        score -= SCORE_QUALITY_LEARNING_VALUE
    workload = str(signal.get("workload", ""))
    if any(word in workload for word in ("很多", "较多", "偏多", "繁重", "很大")):
        score -= PENALTY_QUALITY_HEAVY_WORKLOAD
    if signal.get("confidence") == "low":
        score = int(score * 0.5)
    if score:
        reasons.append(
            {
                "type": "course_quality",
                "course_id": course["id"],
                "rating": rating,
                "review_count": signal.get("review_count"),
                "message": "评课社区或课程质量信号影响了推荐排序。",
            }
        )
    return score, reasons


def _quality_signal_for_course(course: dict[str, Any], signals: list[dict[str, Any]]) -> dict[str, Any] | None:
    course_id = course.get("id")
    course_code = _base_course_code(str(course.get("course_code", "")))
    course_name = course.get("course_name")
    teacher_names = _split_teacher_names(str(course.get("teacher", "")))
    best: dict[str, Any] | None = None
    best_score = 0
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        score = 0
        if course_id and signal.get("candidate_id") == course_id:
            score += 100
        signal_code = _base_course_code(str(signal.get("course_code", "")))
        if course_code and signal_code and course_code == signal_code:
            score += 60
        if course_name and signal.get("course_name") == course_name:
            score += 30
        signal_teachers = _split_teacher_names(" ".join(str(item) for item in signal.get("teachers", [])))
        if teacher_names and signal_teachers and set(teacher_names) & set(signal_teachers):
            score += 20
        if score > best_score:
            best = signal
            best_score = score
    return best if best_score >= 30 else None


def _base_course_code(value: str) -> str:
    compact = re.sub(r"[^0-9A-Za-z.]", "", value or "").upper()
    if "." in compact:
        compact = compact.split(".", 1)[0]
    return compact


def _split_teacher_names(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,，、/;；\s]+", value or "") if part.strip()]


def schedule_conflicts(existing_courses: list[dict[str, Any]], selected_courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    all_left = existing_courses + selected_courses
    for left_index, left in enumerate(all_left):
        for right in all_left[left_index + 1 :]:
            if left.get("id") == right.get("id"):
                continue
            for left_meeting in left.get("meetings", []):
                for right_meeting in right.get("meetings", []):
                    conflict = meetings_conflict(left_meeting, right_meeting)
                    if conflict:
                        conflicts.append(
                            {
                                **conflict,
                                "left_course_id": left.get("id"),
                                "left_course_name": left.get("course_name"),
                                "right_course_id": right.get("id"),
                                "right_course_name": right.get("course_name"),
                            }
                        )
    return conflicts


def introduced_conflicts(existing_courses: list[dict[str, Any]], selected_courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only conflicts involving at least one selected course."""
    conflicts: list[dict[str, Any]] = []
    for selected in selected_courses:
        for existing in existing_courses:
            conflicts.extend(_course_pair_conflicts(existing, selected))
    for left_index, left in enumerate(selected_courses):
        for right in selected_courses[left_index + 1 :]:
            conflicts.extend(_course_pair_conflicts(left, right))
    return conflicts


def _course_pair_conflicts(left: dict[str, Any], right: dict[str, Any]) -> list[dict[str, Any]]:
    conflicts: list[dict[str, Any]] = []
    if left.get("id") == right.get("id"):
        return conflicts
    for left_meeting in left.get("meetings", []):
        for right_meeting in right.get("meetings", []):
            conflict = meetings_conflict(left_meeting, right_meeting)
            if conflict:
                conflicts.append(
                    {
                        **conflict,
                        "left_course_id": left.get("id"),
                        "left_course_name": left.get("course_name"),
                        "right_course_id": right.get("id"),
                        "right_course_name": right.get("course_name"),
                    }
                )
    return conflicts


def campus_hard_violations(existing_courses: list[dict[str, Any]], selected_courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    all_courses = existing_courses + selected_courses
    for left_index, left in enumerate(all_courses):
        for right in all_courses[left_index + 1 :]:
            for left_meeting in left.get("meetings", []):
                for right_meeting in right.get("meetings", []):
                    if _is_high_tech_adjacent_violation(left_meeting, right_meeting):
                        violations.append(
                            {
                                "type": "remote_adjacent_transfer",
                                "left_course_id": left.get("id"),
                                "right_course_id": right.get("id"),
                                "weekday": left_meeting.get("weekday"),
                                "message": "高新区、国金院等远端地点与东/西/中区相邻节次硬禁止。",
                            }
                        )
    return violations


def campus_soft_warnings(existing_courses: list[dict[str, Any]], selected_courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    all_courses = existing_courses + selected_courses
    for left_index, left in enumerate(all_courses):
        for right in all_courses[left_index + 1 :]:
            for left_meeting in left.get("meetings", []):
                for right_meeting in right.get("meetings", []):
                    warning = _campus_soft_warning(left, left_meeting, right, right_meeting)
                    if warning:
                        warnings.append(warning)
    return warnings


def _campus_soft_warning(left_course: dict[str, Any], left: dict[str, Any], right_course: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | None:
    if left.get("weekday") != right.get("weekday"):
        return None
    if not (set(left.get("weeks", [])) & set(right.get("weeks", []))):
        return None
    left_periods = left.get("periods", [])
    right_periods = right.get("periods", [])
    if not left_periods or not right_periods:
        return None
    if min(abs(a - b) for a in left_periods for b in right_periods) != 1:
        return None
    campuses = {left.get("campus", "unknown"), right.get("campus", "unknown")}
    if "high_tech" in campuses:
        return None
    if "unknown" in campuses or len(campuses - {"unknown"}) > 1:
        return {
            "type": "campus_transition_warning",
            "left_course_id": left_course.get("id"),
            "right_course_id": right_course.get("id"),
            "weekday": left.get("weekday"),
            "campuses": sorted(campuses),
            "message": "相邻节次存在跨校区或未知校区转换风险。",
        }
    return None


def _is_high_tech_adjacent_violation(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left.get("weekday") != right.get("weekday"):
        return False
    if not (set(left.get("weeks", [])) & set(right.get("weeks", []))):
        return False
    campuses = {left.get("campus", "unknown"), right.get("campus", "unknown")}
    if not (campuses & REMOTE_CAMPUSES):
        return False
    if not (campuses & MAIN_CAMPUSES):
        return False
    left_periods = left.get("periods", [])
    right_periods = right.get("periods", [])
    if not left_periods or not right_periods:
        return False
    return min(abs(a - b) for a in left_periods for b in right_periods) == 1


def workload_warning(existing_courses: list[dict[str, Any]], selected_courses: list[dict[str, Any]], settings: dict[str, Any]) -> dict[str, Any] | None:
    threshold = settings.get("heavy_credit_threshold", 24)
    credits = sum(_numeric(course.get("credits")) for course in existing_courses + selected_courses)
    if credits > threshold:
        return {
            "type": "heavy_workload",
            "credits": credits,
            "threshold": threshold,
            "message": "总学分较高，作为课业负担风险提示。",
        }
    return None


def _version_from_items(items: list[dict[str, Any]], existing_courses: list[dict[str, Any]], data: dict[str, Any]) -> dict[str, Any]:
    selected = [item["candidate"] for item in items]
    conflicts = introduced_conflicts(existing_courses, selected)
    explanations = [reason for item in items for reason in item["explanations"]]
    workload = workload_warning(existing_courses, selected, data.get("settings", {}))
    score = sum(item["score"] for item in items)
    score -= sum(conflict["week_period_units"] * PENALTY_CONFLICT_PER_WEEK_PERIOD for conflict in _selected_pair_conflicts(selected))
    if workload:
        score -= PENALTY_WORKLOAD_HEAVY
    return {
        "id": "version-" + "-".join(course["id"] for course in selected),
        "score": score,
        "courses": selected,
        "explanations": explanations,
        "conflicts": conflicts,
        "campus_warnings": campus_soft_warnings(existing_courses, selected),
        "campus_hard_violations": campus_hard_violations(existing_courses, selected),
        "workload_warning": workload,
    }


def _selected_pair_conflicts(selected_courses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return introduced_conflicts([], selected_courses)


def _numeric(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _numeric_or_none(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

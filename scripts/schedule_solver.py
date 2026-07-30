"""Deterministic bounded search for complete, diverse timetable versions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import planner_core


DEFAULT_BEAM_WIDTH = 256
DEFAULT_CANDIDATE_LIMIT = 64
DEFAULT_TOP_K = 10
DEFAULT_MIN_COURSE_DIFFERENCE = 2
TARGET_DEVIATION_PENALTY = 100
DESIRED_FREE_DAY_BONUS = 20
EPSILON = 1e-9
LLM_RANKING_POLICY = "llm_advisory_v1"
LLM_ADVICE_PRIORITIES = {
    "must_consider",
    "prefer",
    "neutral",
    "avoid",
}

FEASIBILITY_STATUSES = {
    "feasible",
    "infeasible",
    "unknown_due_to_truncation",
}
REASON_CODE_ORDER = (
    "search_truncated_before_feasibility_proven",
    "must_include_exclude_conflict",
    "must_exclude_fixed_existing_course",
    "must_include_unavailable",
    "allowed_campuses_filtered_candidates",
    "avoid_time_windows_filtered_candidates",
    "conflict_limit_pruned_combinations",
    "same_course_section_exclusion",
    "target_credits_unreachable",
    "no_feasible_schedule_found",
)


@dataclass(frozen=True)
class CandidateInfo:
    course: dict[str, Any]
    course_id: str
    credits: float
    score: int
    explanations: tuple[dict[str, Any], ...]
    section_keys: frozenset[tuple[str, str]]


@dataclass(frozen=True)
class SearchState:
    selected_indexes: tuple[int, ...]
    selected_credits: float
    score_before_workload: int


def solve_schedules(
    data: dict[str, Any],
    *,
    limit: int | None = None,
    beam_width: int | None = None,
    candidate_limit: int | None = None,
    validated_advice_by_course_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return complete timetable versions plus an explicit bounded-search summary."""
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    constraints = _merged_constraints(data, settings)
    existing = [planner_core.normalize_course_meetings(course) for course in data.get("existing_courses", [])]
    candidates = [planner_core.normalize_course_meetings(course) for course in data.get("candidate_courses", [])]
    existing_credits = sum(planner_core._numeric(course.get("credits")) for course in existing)
    target, target_errors = _parse_target_credits(settings.get("target_credits"))

    top_k = _positive_int(limit if limit is not None else settings.get("solver_top_k"), DEFAULT_TOP_K)
    configured_beam_width = _positive_int(
        beam_width if beam_width is not None else settings.get("solver_beam_width", settings.get("beam_width")),
        DEFAULT_BEAM_WIDTH,
    )
    configured_candidate_limit = _positive_int(
        candidate_limit
        if candidate_limit is not None
        else settings.get("solver_candidate_limit", settings.get("candidate_limit")),
        DEFAULT_CANDIDATE_LIMIT,
    )
    min_course_difference = _nonnegative_int(
        settings.get("solver_min_course_difference"),
        DEFAULT_MIN_COURSE_DIFFERENCE,
    )

    must_include = _string_set(constraints.get("must_include"))
    must_exclude = _string_set(constraints.get("must_exclude"))
    allowed_campuses = _string_set(constraints.get("allowed_campuses"))
    allowed_campuses_declared = bool(allowed_campuses)
    avoid_windows, ignored_avoid_windows = _valid_avoid_windows(constraints.get("avoid_time_windows"))
    desired_free_days = _weekday_set(constraints.get("desired_free_days"))
    allow_conflicts = settings.get("allow_conflicts", True) is not False
    declared_max_conflict_units = _nonnegative_number_or_none(constraints.get("max_conflict_units"))
    declared_max_simultaneous = _nonnegative_int_or_none(constraints.get("max_simultaneous_overlaps"))
    effective_max_conflict_units = 0.0 if not allow_conflicts else declared_max_conflict_units
    effective_max_simultaneous = 0 if not allow_conflicts else declared_max_simultaneous

    constraints_summary = {
        "target_credits": target,
        "total_credits_include_existing_courses": True,
        "existing_course_credits": _clean_number(existing_credits),
        "must_include": sorted(must_include),
        "must_exclude": sorted(must_exclude),
        "allowed_campuses": sorted(allowed_campuses) if allowed_campuses_declared else None,
        "max_conflict_units": _clean_number(effective_max_conflict_units)
        if effective_max_conflict_units is not None
        else None,
        "max_simultaneous_overlaps": effective_max_simultaneous,
        "simultaneous_overlap_definition": "maximum introduced concurrent courses beyond the pre-existing schedule",
        "avoid_time_windows_count": len(avoid_windows),
        "ignored_avoid_time_windows_count": ignored_avoid_windows,
        "desired_free_days": sorted(desired_free_days),
    }

    input_ids: set[str] = set()
    unique_candidates: list[dict[str, Any]] = []
    duplicate_candidate_ids: list[str] = []
    for candidate in candidates:
        course_id = str(candidate.get("id", ""))
        if course_id in input_ids:
            duplicate_candidate_ids.append(course_id)
            continue
        input_ids.add(course_id)
        unique_candidates.append(candidate)
    advice_by_course_id = _validated_advice_mapping(
        validated_advice_by_course_id,
        input_ids,
    )

    existing_satisfied_tokens = {
        token
        for token in must_include
        if any(_matches_constraint_identifier(course, token) for course in existing)
    }
    candidate_matches = {
        token: {
            str(candidate.get("id", ""))
            for candidate in unique_candidates
            if _matches_constraint_identifier(candidate, token)
        }
        for token in must_include
    }
    unresolved_must_include = sorted(
        token
        for token in must_include
        if token not in existing_satisfied_tokens and not candidate_matches[token]
    )
    excluded_existing = sorted(
        token
        for token in must_exclude
        if any(_matches_constraint_identifier(course, token) for course in existing)
    )
    contradictory_ids = sorted(must_include & must_exclude)
    validation_errors = list(target_errors)
    if unresolved_must_include:
        validation_errors.append("must_include contains identifiers absent from existing_courses and candidate_courses")
    if excluded_existing:
        validation_errors.append("must_exclude contains courses already fixed in existing_courses")
    if contradictory_ids:
        validation_errors.append("the same identifier appears in must_include and must_exclude")
    if target["min"] > target["max"] + EPSILON:
        validation_errors.append("target_credits.min must not exceed target_credits.max")
    if not (target["min"] - EPSILON <= target["preferred"] <= target["max"] + EPSILON):
        validation_errors.append("target_credits.preferred must be between min and max")
    if existing_credits > target["max"] + EPSILON:
        validation_errors.append(
            "existing course credits already exceed final-term target_credits.max; "
            "target totals include existing_courses"
        )

    filter_counts = {
        "must_exclude": 0,
        "allowed_campuses": 0,
        "avoid_time_windows": 0,
        "campus_hard_rule": 0,
        "same_section_as_existing": 0,
        "target_credit_upper_bound": 0,
    }
    eligible_infos: list[CandidateInfo] = []
    for candidate in unique_candidates:
        course_id = str(candidate.get("id", ""))
        credits = planner_core._numeric(candidate.get("credits"))
        filter_reason: str | None = None
        if any(_matches_constraint_identifier(candidate, token) for token in must_exclude):
            filter_reason = "must_exclude"
        elif allowed_campuses_declared and not _course_allowed_on_campuses(candidate, allowed_campuses):
            filter_reason = "allowed_campuses"
        elif _course_hits_avoid_window(candidate, avoid_windows):
            filter_reason = "avoid_time_windows"
        elif _introduced_campus_hard_violations(existing, [candidate]):
            filter_reason = "campus_hard_rule"
        elif any(_same_section(candidate, fixed) for fixed in existing):
            filter_reason = "same_section_as_existing"
        elif existing_credits + credits > target["max"] + EPSILON:
            filter_reason = "target_credit_upper_bound"

        if filter_reason is not None:
            filter_counts[filter_reason] += 1
            continue

        score, explanations = planner_core.score_course(candidate, data)
        eligible_infos.append(
            CandidateInfo(
                course=candidate,
                course_id=course_id,
                credits=credits,
                score=score,
                explanations=tuple(explanations),
                section_keys=frozenset(_section_keys(candidate)),
            )
        )

    eligible_by_id = {info.course_id: info for info in eligible_infos}
    required_tokens = sorted(must_include - existing_satisfied_tokens)
    eligible_required_matches = {
        token: {
            info.course_id
            for info in eligible_infos
            if _matches_constraint_identifier(info.course, token)
        }
        for token in required_tokens
    }
    unavailable_required_tokens = sorted(
        token for token, matches in eligible_required_matches.items() if not matches
    )
    if unavailable_required_tokens:
        validation_errors.append("one or more must_include identifiers violate another hard constraint")
    constraints_summary["must_include_resolution"] = {
        token: {
            "satisfied_by_existing_course_ids": sorted(
                str(course.get("id", ""))
                for course in existing
                if _matches_constraint_identifier(course, token)
            ),
            "eligible_candidate_ids": sorted(eligible_required_matches.get(token, set())),
        }
        for token in sorted(must_include)
    }
    required_groups = [
        frozenset(eligible_required_matches[token])
        for token in required_tokens
        if eligible_required_matches[token]
    ]
    forced_candidate_ids = {
        next(iter(group)) for group in required_groups if len(group) == 1
    }
    forced_infos = [
        eligible_by_id[course_id] for course_id in sorted(forced_candidate_ids)
    ]
    forced_section_conflict = False
    for left_index, left in enumerate(forced_infos):
        for right in forced_infos[left_index + 1 :]:
            if _same_section(left.course, right.course):
                forced_section_conflict = True
                validation_errors.append("must_include selects mutually exclusive sections of the same course")
                break

    all_eligible_credit_upper_bound = existing_credits + sum(
        max(0.0, info.credits) for info in eligible_infos
    )
    target_credit_shortfall_proven = (
        all_eligible_credit_upper_bound < target["min"] - EPSILON
    )
    ranked_eligible = sorted(eligible_infos, key=_candidate_sort_key)
    protected_ids = set().union(*required_groups) if required_groups else set()
    protected_infos = [info for info in ranked_eligible if info.course_id in protected_ids]
    optional_infos = [info for info in ranked_eligible if info.course_id not in protected_ids]
    optional_slots = max(0, configured_candidate_limit - len(protected_infos))
    considered_infos = protected_infos + optional_infos[:optional_slots]
    considered_infos = sorted(considered_infos, key=_candidate_sort_key)
    candidate_truncated = len(considered_infos) < len(eligible_infos)
    candidate_limit_raised_for_must_include = len(protected_infos) > configured_candidate_limit
    prune_counts = {
        "target_credit_shortfall": 0,
        "target_credit_upper_bound": 0,
        "campus_hard_rule": 0,
        "conflict_limit": 0,
        "same_course_section": 0,
    }
    diagnostics = {
        "must_include_exclude_conflict": bool(contradictory_ids),
        "must_exclude_fixed_existing_course": bool(excluded_existing),
        "must_include_unavailable": bool(
            unresolved_must_include
            or unavailable_required_tokens
        ),
        "forced_section_conflict": forced_section_conflict,
        "target_credit_shortfall_proven": target_credit_shortfall_proven,
    }

    boundary: dict[str, Any] = {
        "algorithm": "deterministic_beam_search",
        "beam_width": configured_beam_width,
        "candidate_limit": configured_candidate_limit,
        "candidate_limit_raised_for_must_include": candidate_limit_raised_for_must_include,
        "candidate_count_input": len(candidates),
        "duplicate_candidate_ids_ignored": sorted(duplicate_candidate_ids),
        "candidate_count_eligible": len(eligible_infos),
        "candidate_count_considered": len(considered_infos),
        "candidate_filter_counts": filter_counts,
        "search_prune_counts": prune_counts,
        "all_eligible_credit_upper_bound": _clean_number(
            all_eligible_credit_upper_bound
        ),
        "candidate_truncated": candidate_truncated,
        "beam_truncated": False,
        "states_expanded": 0,
        "complete_state_count": 0,
        "search_truncated": candidate_truncated,
        "optimality_guaranteed": False,
        "optimality_scope": "all feasible combinations after declared hard constraints",
        "validation_errors": validation_errors,
    }
    if advice_by_course_id is not None:
        boundary["ranking_policy"] = LLM_RANKING_POLICY

    if validation_errors:
        boundary["search_truncated"] = False
        boundary["feasibility_proven_before_bounded_search"] = True
        boundary["optimality_reason"] = "input constraints are infeasible or internally inconsistent"
        return _result_with_feasibility(
            [],
            boundary,
            constraints_summary,
            settings,
            constraints,
            diagnostics,
        )

    if target_credit_shortfall_proven:
        boundary["search_truncated"] = False
        boundary["feasibility_proven_before_bounded_search"] = True
        boundary["optimality_reason"] = (
            "all eligible candidate credits are insufficient to reach target_credits.min"
        )
        return _result_with_feasibility(
            [],
            boundary,
            constraints_summary,
            settings,
            constraints,
            diagnostics,
        )

    states = [SearchState(selected_indexes=(), selected_credits=0.0, score_before_workload=0)]
    beam_truncated = False
    for candidate_index, info in enumerate(considered_infos):
        remaining_credit_upper_bound = sum(
            max(0.0, remaining.credits) for remaining in considered_infos[candidate_index + 1 :]
        )
        remaining_ids = {
            remaining.course_id for remaining in considered_infos[candidate_index + 1 :]
        }
        expanded: list[SearchState] = []
        for state in states:
            selected_ids = {
                considered_infos[index].course_id for index in state.selected_indexes
            }
            last_required_option = any(
                not (group & selected_ids)
                and info.course_id in group
                and not (group & remaining_ids)
                for group in required_groups
            )
            force_include = info.course_id in forced_candidate_ids or last_required_option
            if not force_include:
                boundary["states_expanded"] += 1
                if (
                    existing_credits
                    + state.selected_credits
                    + remaining_credit_upper_bound
                    >= target["min"] - EPSILON
                ):
                    expanded.append(state)
                else:
                    prune_counts["target_credit_shortfall"] += 1

            boundary["states_expanded"] += 1
            selected_courses = [considered_infos[index].course for index in state.selected_indexes]
            if any(_same_section(info.course, selected) for selected in selected_courses):
                prune_counts["same_course_section"] += 1
                continue
            new_selected_credits = state.selected_credits + info.credits
            total_credits = existing_credits + new_selected_credits
            if total_credits > target["max"] + EPSILON:
                prune_counts["target_credit_upper_bound"] += 1
                continue
            new_selected_courses = selected_courses + [info.course]
            if _introduced_campus_hard_violations(existing, new_selected_courses):
                prune_counts["campus_hard_rule"] += 1
                continue
            conflicts = planner_core.introduced_conflicts(existing, new_selected_courses)
            conflict_units = _conflict_units(conflicts)
            if effective_max_conflict_units is not None and conflict_units > effective_max_conflict_units + EPSILON:
                prune_counts["conflict_limit"] += 1
                continue
            simultaneous_overlaps = _max_simultaneous_overlaps(existing, new_selected_courses)
            if effective_max_simultaneous is not None and simultaneous_overlaps > effective_max_simultaneous:
                prune_counts["conflict_limit"] += 1
                continue
            if total_credits + remaining_credit_upper_bound < target["min"] - EPSILON:
                prune_counts["target_credit_shortfall"] += 1
                continue
            raw_score = sum(
                considered_infos[index].score for index in state.selected_indexes
            ) + info.score
            expanded.append(
                SearchState(
                    selected_indexes=state.selected_indexes + (candidate_index,),
                    selected_credits=new_selected_credits,
                    score_before_workload=raw_score
                    - int(conflict_units * planner_core.PENALTY_CONFLICT_PER_WEEK_PERIOD),
                )
            )

        if len(expanded) > configured_beam_width:
            beam_truncated = True
            expanded = sorted(
                expanded,
                key=lambda state: _state_sort_key(
                    state,
                    considered_infos,
                    existing_credits,
                    target["preferred"],
                    remaining_credit_upper_bound,
                ),
            )[:configured_beam_width]
        else:
            expanded = sorted(
                expanded,
                key=lambda state: _state_sort_key(
                    state,
                    considered_infos,
                    existing_credits,
                    target["preferred"],
                    remaining_credit_upper_bound,
                ),
            )
        states = expanded
        if not states:
            break

    complete_states = [
        state
        for state in states
        if target["min"] - EPSILON
        <= existing_credits + state.selected_credits
        <= target["max"] + EPSILON
        and all(
            group
            & {
                considered_infos[index].course_id
                for index in state.selected_indexes
            }
            for group in required_groups
        )
    ]
    boundary["complete_state_count"] = len(complete_states)
    boundary["beam_truncated"] = beam_truncated
    boundary["search_truncated"] = candidate_truncated or beam_truncated
    boundary["optimality_guaranteed"] = not boundary["search_truncated"]
    boundary["optimality_reason"] = (
        "all eligible combinations were enumerated within the declared hard constraints"
        if boundary["optimality_guaranteed"]
        else "candidate prefiltering or beam pruning may have omitted a higher-ranked feasible schedule"
    )

    all_versions = [
        _version_from_state(
            state,
            considered_infos,
            existing,
            data,
            constraints_summary,
            boundary,
            desired_free_days,
            target["preferred"],
            advice_by_course_id,
        )
        for state in complete_states
    ]
    all_versions = sorted(all_versions, key=_version_sort_key)
    diverse_versions, diversity_backfill_used = _select_diverse_versions(
        all_versions,
        top_k,
        min_course_difference,
    )
    boundary["requested_top_k"] = top_k
    boundary["returned_top_k"] = len(diverse_versions)
    boundary["minimum_course_difference"] = min_course_difference
    boundary["diversity_backfill_used"] = diversity_backfill_used
    for index, version in enumerate(diverse_versions):
        higher_ranked = diverse_versions[:index]
        version["rank"] = index + 1
        version["diversity"] = {
            "minimum_symmetric_difference_from_higher_ranked_versions": min(
                (
                    len(
                        set(version["selected_course_ids"])
                        ^ set(other["selected_course_ids"])
                    )
                    for other in higher_ranked
                ),
                default=None,
            ),
            "configured_minimum_course_difference": min_course_difference,
        }
        version["search_boundary"] = dict(boundary)
        version["truncation"] = {
            "candidate_truncated": candidate_truncated,
            "beam_truncated": beam_truncated,
            "search_truncated": boundary["search_truncated"],
        }
        version["optimality"] = {
            "guaranteed": boundary["optimality_guaranteed"],
            "scope": boundary["optimality_scope"],
            "reason": boundary["optimality_reason"],
        }

    return _result_with_feasibility(
        diverse_versions,
        boundary,
        constraints_summary,
        settings,
        constraints,
        diagnostics,
    )


def _result_with_feasibility(
    versions: list[dict[str, Any]],
    boundary: dict[str, Any],
    constraints_summary: dict[str, Any],
    settings: dict[str, Any],
    constraints: dict[str, Any],
    diagnostics: dict[str, bool],
) -> dict[str, Any]:
    if versions:
        status = "feasible"
        reason_codes: list[str] = []
        relaxation_suggestions: list[dict[str, str]] = []
    else:
        search_truncated = bool(boundary.get("search_truncated"))
        status = (
            "unknown_due_to_truncation"
            if search_truncated
            else "infeasible"
        )
        filter_counts = boundary.get("candidate_filter_counts", {})
        prune_counts = boundary.get("search_prune_counts", {})
        present_codes: set[str] = set()
        if search_truncated:
            present_codes.add("search_truncated_before_feasibility_proven")
        if diagnostics.get("must_include_exclude_conflict"):
            present_codes.add("must_include_exclude_conflict")
        if diagnostics.get("must_exclude_fixed_existing_course"):
            present_codes.add("must_exclude_fixed_existing_course")
        if diagnostics.get("must_include_unavailable"):
            present_codes.add("must_include_unavailable")
        if filter_counts.get("allowed_campuses", 0):
            present_codes.add("allowed_campuses_filtered_candidates")
        if filter_counts.get("avoid_time_windows", 0):
            present_codes.add("avoid_time_windows_filtered_candidates")
        if prune_counts.get("conflict_limit", 0):
            present_codes.add("conflict_limit_pruned_combinations")
        if (
            diagnostics.get("forced_section_conflict")
            or filter_counts.get("same_section_as_existing", 0)
            or prune_counts.get("same_course_section", 0)
        ):
            present_codes.add("same_course_section_exclusion")
        if (
            diagnostics.get("target_credit_shortfall_proven")
            or (
                not search_truncated
                and (
                    prune_counts.get("target_credit_shortfall", 0)
                    or filter_counts.get("target_credit_upper_bound", 0)
                )
            )
        ):
            present_codes.add("target_credits_unreachable")
        if not present_codes:
            present_codes.add("no_feasible_schedule_found")
        reason_codes = [
            code for code in REASON_CODE_ORDER if code in present_codes
        ]
        relaxation_suggestions = _relaxation_suggestions(
            reason_codes,
            settings,
            constraints,
            diagnostics,
        )

    assert status in FEASIBILITY_STATUSES
    return {
        "versions": versions,
        "search_summary": boundary,
        "constraints_summary": constraints_summary,
        "feasibility": {
            "status": status,
            "reason_codes": reason_codes,
            "relaxation_suggestions": relaxation_suggestions,
        },
    }


def _relaxation_suggestions(
    reason_codes: list[str],
    settings: dict[str, Any],
    constraints: dict[str, Any],
    diagnostics: dict[str, bool],
) -> list[dict[str, str]]:
    suggestions: list[dict[str, str]] = []
    seen_constraints: set[str] = set()

    def add(constraint: str, action: str, message: str) -> None:
        if constraint in seen_constraints:
            return
        seen_constraints.add(constraint)
        suggestions.append(
            {
                "constraint": constraint,
                "action": action,
                "message": message,
            }
        )

    for code in reason_codes:
        if code == "search_truncated_before_feasibility_proven":
            if (
                "solver_candidate_limit" in settings
                or "candidate_limit" in settings
            ):
                add(
                    "settings.solver_candidate_limit",
                    "consider_increasing",
                    "可考虑提高已声明的候选上限后重新运行；当前结果未证明不可行。",
                )
            if "solver_beam_width" in settings or "beam_width" in settings:
                add(
                    "settings.solver_beam_width",
                    "consider_increasing",
                    "可考虑提高已声明的 beam 宽度后重新运行；不会自动重跑。",
                )
        elif code == "must_include_exclude_conflict":
            add(
                "constraints.must_include / constraints.must_exclude",
                "remove_overlap",
                "可从 must_include 或 must_exclude 中移除重叠标识；不会自动选择放宽哪一侧。",
            )
        elif (
            code == "must_exclude_fixed_existing_course"
            and constraints.get("must_exclude")
        ):
            add(
                "constraints.must_exclude",
                "remove_fixed_course_identifier",
                "可移除指向 existing_courses 固定课程的排除标识。",
            )
        elif code == "must_include_unavailable" and constraints.get("must_include"):
            add(
                "constraints.must_include",
                "remove_or_replace_identifier",
                "可移除或替换无法满足的必选标识。",
            )
        elif (
            code == "allowed_campuses_filtered_candidates"
            and constraints.get("allowed_campuses")
        ):
            add(
                "constraints.allowed_campuses",
                "consider_expanding",
                "可考虑增加允许校区，但应先确认通勤和授课地点要求。",
            )
        elif (
            code == "avoid_time_windows_filtered_candidates"
            and constraints.get("avoid_time_windows")
        ):
            add(
                "constraints.avoid_time_windows",
                "consider_narrowing",
                "可考虑缩小或移除已声明的避让时间窗。",
            )
        elif code == "conflict_limit_pruned_combinations":
            if constraints.get("max_conflict_units") is not None:
                add(
                    "constraints.max_conflict_units",
                    "consider_increasing",
                    "可考虑提高冲突单位上限，并人工复核产生的具体冲突。",
                )
            if constraints.get("max_simultaneous_overlaps") is not None:
                add(
                    "constraints.max_simultaneous_overlaps",
                    "consider_increasing",
                    "可考虑提高同时重叠上限，并人工复核具体时段。",
                )
            if settings.get("allow_conflicts") is False:
                add(
                    "settings.allow_conflicts",
                    "consider_enabling",
                    "可考虑允许冲突候选进入结果，但冲突仍会显式列出。",
                )
        elif (
            code == "same_course_section_exclusion"
            and diagnostics.get("forced_section_conflict")
            and constraints.get("must_include")
        ):
            add(
                "constraints.must_include",
                "choose_one_section",
                "可调整必选标识，只保留同一课程的一个课堂。",
            )
        elif (
            code == "target_credits_unreachable"
            and isinstance(settings.get("target_credits"), dict)
        ):
            add(
                "settings.target_credits",
                "consider_widening_range",
                "可考虑降低 min 或扩大最终学期总学分区间（含已有课程）；不会自动更改目标。",
            )
    return suggestions


def _merged_constraints(data: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    nested = settings.get("constraints") if isinstance(settings.get("constraints"), dict) else {}
    top_level = data.get("constraints") if isinstance(data.get("constraints"), dict) else {}
    return {**nested, **top_level}


def _parse_target_credits(value: Any) -> tuple[dict[str, float], list[str]]:
    errors: list[str] = []
    if isinstance(value, (int, float)):
        numeric = float(value)
        return {"min": numeric, "preferred": numeric, "max": numeric}, errors
    if not isinstance(value, dict):
        return {"min": 0.0, "preferred": 0.0, "max": 0.0}, ["settings.target_credits must be an object"]

    minimum = _number_or_none(value.get("min"))
    preferred = _number_or_none(value.get("preferred"))
    maximum = _number_or_none(value.get("max"))
    if minimum is None and preferred is None and maximum is None:
        errors.append("settings.target_credits must contain at least one numeric boundary")
        return {"min": 0.0, "preferred": 0.0, "max": 0.0}, errors
    if preferred is None:
        preferred = minimum if minimum is not None else maximum
    if minimum is None:
        minimum = preferred
    if maximum is None:
        maximum = preferred
    assert minimum is not None and preferred is not None and maximum is not None
    if minimum < 0 or preferred < 0 or maximum < 0:
        errors.append("target credit boundaries must be non-negative")
    return {"min": minimum, "preferred": preferred, "max": maximum}, errors


def _candidate_sort_key(info: CandidateInfo) -> tuple[Any, ...]:
    return (-info.score, info.course_id)


def _state_sort_key(
    state: SearchState,
    infos: list[CandidateInfo],
    existing_credits: float,
    preferred_credits: float,
    remaining_credit_upper_bound: float,
) -> tuple[Any, ...]:
    current_total = existing_credits + state.selected_credits
    projected_upper = current_total + remaining_credit_upper_bound
    if current_total <= preferred_credits <= projected_upper:
        projected_gap = 0.0
    else:
        projected_gap = min(
            abs(current_total - preferred_credits),
            abs(projected_upper - preferred_credits),
        )
    selected_ids = tuple(infos[index].course_id for index in state.selected_indexes)
    return (
        projected_gap,
        -state.score_before_workload,
        abs(current_total - preferred_credits),
        selected_ids,
    )


def _version_from_state(
    state: SearchState,
    infos: list[CandidateInfo],
    existing: list[dict[str, Any]],
    data: dict[str, Any],
    common_constraints_summary: dict[str, Any],
    boundary: dict[str, Any],
    desired_free_days: set[int],
    preferred_credits: float,
    advice_by_course_id: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    selected_infos = [infos[index] for index in state.selected_indexes]
    selected_infos = sorted(selected_infos, key=lambda item: item.course_id)
    selected = [item.course for item in selected_infos]
    selected_ids = [item.course_id for item in selected_infos]
    total_credits = sum(planner_core._numeric(course.get("credits")) for course in existing + selected)
    conflicts = planner_core.introduced_conflicts(existing, selected)
    conflict_units = _conflict_units(conflicts)
    simultaneous_overlaps = _max_simultaneous_overlaps(existing, selected)
    workload = planner_core.workload_warning(existing, selected, data.get("settings", {}))
    score = sum(item.score for item in selected_infos)
    score -= int(conflict_units * planner_core.PENALTY_CONFLICT_PER_WEEK_PERIOD)
    if workload:
        score -= planner_core.PENALTY_WORKLOAD_HEAVY
    satisfied_free_days = sorted(desired_free_days - _meeting_weekdays(existing + selected))
    score += len(satisfied_free_days) * DESIRED_FREE_DAY_BONUS
    target_deviation = abs(total_credits - preferred_credits)
    objective_score = score - int(round(target_deviation * TARGET_DEVIATION_PENALTY))

    explanations = [reason for item in selected_infos for reason in item.explanations]
    explanations.append(
        {
            "type": "target_credits",
            "total_credits": _clean_number(total_credits),
            "message": "最终学期总学分（已有课程加本轮新增课程）位于声明的目标区间内。",
        }
    )
    if satisfied_free_days:
        explanations.append(
            {
                "type": "desired_free_days",
                "weekdays": satisfied_free_days,
                "message": "课表保留了声明的期望空闲日；该偏好只影响排序，不作为硬事实或硬约束。",
            }
        )

    constraints_summary = {
        **common_constraints_summary,
        "satisfied": {
            "target_credits": True,
            "must_include": True,
            "must_exclude": True,
            "allowed_campuses": True,
            "conflict_units": _clean_number(conflict_units),
            "simultaneous_overlaps": simultaneous_overlaps,
            "desired_free_days": satisfied_free_days,
        },
    }
    version = {
        "id": "version-" + "-".join(selected_ids),
        "score": score,
        "solver_objective_score": objective_score,
        "target_credit_deviation": _clean_number(target_deviation),
        "total_credits": _clean_number(total_credits),
        "selected_course_ids": selected_ids,
        "courses": selected,
        "explanations": explanations,
        "conflicts": conflicts,
        "conflict_units": _clean_number(conflict_units),
        "max_simultaneous_overlaps": simultaneous_overlaps,
        "campus_warnings": planner_core.campus_soft_warnings(existing, selected),
        "campus_hard_violations": _introduced_campus_hard_violations(existing, selected),
        "workload_warning": workload,
        "constraints_summary": constraints_summary,
        "search_boundary": dict(boundary),
    }
    if advice_by_course_id is not None:
        version["ranking_policy"] = LLM_RANKING_POLICY
        version["ranking_breakdown"] = _ranking_breakdown(
            version,
            advice_by_course_id,
        )
    return version


def _version_sort_key(version: dict[str, Any]) -> tuple[Any, ...]:
    ranking = version.get("ranking_breakdown")
    if isinstance(ranking, dict):
        return (
            -ranking["must_consider_count"],
            -ranking["prefer_count"],
            -ranking["utility_sum"],
            ranking["preferred_credit_distance"],
            -version["solver_objective_score"],
            -version["score"],
            version["conflict_units"],
            tuple(version["selected_course_ids"]),
        )
    return (
        -version["solver_objective_score"],
        version["target_credit_deviation"],
        -version["score"],
        version["conflict_units"],
        tuple(version["selected_course_ids"]),
    )


def _validated_advice_mapping(
    value: Any,
    candidate_ids: set[str],
) -> dict[str, dict[str, Any]] | None:
    """Return an atomic, minimal ranking view of verified section advice."""
    if not isinstance(value, dict) or not value:
        return None

    normalized: dict[str, dict[str, Any]] = {}
    for course_id, preference in value.items():
        if (
            not isinstance(course_id, str)
            or not course_id
            or course_id not in candidate_ids
            or not isinstance(preference, dict)
        ):
            return None
        priority = preference.get("priority")
        utility_score = preference.get("utility_score")
        if (
            not isinstance(priority, str)
            or priority not in LLM_ADVICE_PRIORITIES
            or isinstance(utility_score, bool)
            or not isinstance(utility_score, (int, float))
            or not 0 <= float(utility_score) <= 100
        ):
            return None
        normalized[course_id] = {
            "priority": priority,
            "utility_score": _clean_number(float(utility_score)),
        }
    return normalized


def _ranking_breakdown(
    version: dict[str, Any],
    advice_by_course_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    selected_ids = list(version["selected_course_ids"])
    preferences = [
        advice_by_course_id[course_id]
        for course_id in selected_ids
        if course_id in advice_by_course_id
    ]
    return {
        "must_consider_count": sum(
            preference["priority"] == "must_consider"
            for preference in preferences
        ),
        "prefer_count": sum(
            preference["priority"] == "prefer"
            for preference in preferences
        ),
        "utility_sum": _clean_number(
            sum(float(preference["utility_score"]) for preference in preferences)
        ),
        "preferred_credit_distance": version["target_credit_deviation"],
        "deterministic_soft_metrics": {
            "solver_objective_score": version["solver_objective_score"],
            "score": version["score"],
            "conflict_units": version["conflict_units"],
        },
        "stable_course_ids": selected_ids,
    }


def _select_diverse_versions(
    versions: list[dict[str, Any]],
    limit: int,
    min_course_difference: int,
) -> tuple[list[dict[str, Any]], bool]:
    if not versions or limit <= 0:
        return [], False
    selected = [versions[0]]
    remaining = versions[1:]
    backfill_used = False
    while remaining and len(selected) < limit:
        selected_sets = [set(item["selected_course_ids"]) for item in selected]
        match_index = next(
            (
                index
                for index, candidate in enumerate(remaining)
                if min(
                    len(set(candidate["selected_course_ids"]) ^ selected_ids)
                    for selected_ids in selected_sets
                )
                >= min_course_difference
            ),
            None,
        )
        if match_index is None:
            backfill_used = True
            match_index = 0
        selected.append(remaining.pop(match_index))
    return selected, backfill_used


def _matches_constraint_identifier(course: dict[str, Any], identifier: str) -> bool:
    expected = str(identifier).strip().casefold()
    if not expected:
        return False
    return expected in {
        str(course.get(field, "")).strip().casefold()
        for field in ("id", "course_code", "base_course_code", "section_group")
        if str(course.get(field, "")).strip()
    }


def _section_keys(course: dict[str, Any]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for field in ("section_group", "base_course_code"):
        value = str(course.get(field, "")).strip().casefold()
        if value:
            keys.add((field, value))
    return keys


def _same_section(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return bool(_section_keys(left) & _section_keys(right))


def _course_allowed_on_campuses(course: dict[str, Any], allowed_campuses: set[str]) -> bool:
    campuses = {str(course.get("campus", "unknown"))}
    campuses.update(str(meeting.get("campus", "unknown")) for meeting in course.get("meetings", []))
    known = campuses - {"unknown", ""}
    effective = known or {"unknown"}
    return effective.issubset(allowed_campuses)


def _introduced_campus_hard_violations(
    existing: list[dict[str, Any]],
    selected: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    selected_ids = {course.get("id") for course in selected}
    return [
        violation
        for violation in planner_core.campus_hard_violations(existing, selected)
        if violation.get("left_course_id") in selected_ids
        or violation.get("right_course_id") in selected_ids
    ]


def _valid_avoid_windows(value: Any) -> tuple[list[dict[str, Any]], int]:
    if value is None:
        return [], 0
    raw_windows = value if isinstance(value, list) else [value]
    valid: list[dict[str, Any]] = []
    ignored = 0
    for window in raw_windows:
        if not isinstance(window, dict):
            ignored += 1
            continue
        periods = _period_set(window)
        weekdays = _window_weekdays(window)
        if not periods or not weekdays:
            ignored += 1
            continue
        valid.append(window)
    return valid, ignored


def _course_hits_avoid_window(course: dict[str, Any], windows: list[dict[str, Any]]) -> bool:
    for meeting in course.get("meetings", []):
        meeting_periods = {int(period) for period in meeting.get("periods", [])}
        meeting_weeks = {int(week) for week in meeting.get("weeks", [])}
        meeting_weekday = int(meeting.get("weekday", 0))
        for window in windows:
            if meeting_weekday not in _window_weekdays(window):
                continue
            if not (meeting_periods & _period_set(window)):
                continue
            window_weeks = _week_set(window.get("weeks"))
            if window_weeks and not (meeting_weeks & window_weeks):
                continue
            return True
    return False


def _window_weekdays(window: dict[str, Any]) -> set[int]:
    value = window.get("weekdays", window.get("weekday"))
    return _weekday_set(value)


def _period_set(window: dict[str, Any]) -> set[int]:
    periods = window.get("periods")
    if isinstance(periods, (list, tuple, set)):
        return {
            int(period)
            for period in periods
            if isinstance(period, (int, float)) and 1 <= int(period) <= 13
        }
    start = _number_or_none(window.get("start_period"))
    end = _number_or_none(window.get("end_period"))
    if start is None or end is None:
        return set()
    first, last = sorted((int(start), int(end)))
    return set(range(max(1, first), min(13, last) + 1))


def _week_set(value: Any) -> set[int]:
    if value is None:
        return set()
    if isinstance(value, str):
        return planner_core.parse_weeks(value)
    if isinstance(value, (list, tuple, set)):
        return {int(item) for item in value if isinstance(item, (int, float)) and int(item) > 0}
    return set()


def _meeting_weekdays(courses: list[dict[str, Any]]) -> set[int]:
    return {
        int(meeting.get("weekday"))
        for course in courses
        for meeting in course.get("meetings", [])
        if isinstance(meeting.get("weekday"), int)
    }


def _conflict_units(conflicts: list[dict[str, Any]]) -> float:
    return sum(planner_core._numeric(conflict.get("week_period_units")) for conflict in conflicts)


def _max_simultaneous_overlaps(
    existing: list[dict[str, Any]],
    selected: list[dict[str, Any]],
) -> int:
    existing_slots = _course_slots(existing)
    selected_slots = _course_slots(selected)
    maximum = 0
    for slot, selected_ids in selected_slots.items():
        fixed_ids = existing_slots.get(slot, set())
        total_count = len(fixed_ids | selected_ids)
        introduced = max(0, total_count - max(1, len(fixed_ids)))
        maximum = max(maximum, introduced)
    return maximum


def _course_slots(courses: list[dict[str, Any]]) -> dict[tuple[int, int, int], set[str]]:
    slots: dict[tuple[int, int, int], set[str]] = {}
    for course in courses:
        course_id = str(course.get("id", ""))
        for meeting in course.get("meetings", []):
            weekday = int(meeting.get("weekday", 0))
            for week in meeting.get("weeks", []):
                for period in meeting.get("periods", []):
                    slots.setdefault((weekday, int(week), int(period)), set()).add(course_id)
    return slots


def _string_set(value: Any) -> set[str]:
    if value is None:
        return set()
    values = value if isinstance(value, (list, tuple, set)) else [value]
    return {str(item) for item in values if str(item)}


def _weekday_set(value: Any) -> set[int]:
    if value is None:
        return set()
    values = value if isinstance(value, (list, tuple, set)) else [value]
    return {
        int(item)
        for item in values
        if isinstance(item, (int, float)) and 1 <= int(item) <= 7
    }


def _number_or_none(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _nonnegative_number_or_none(value: Any) -> float | None:
    numeric = _number_or_none(value)
    if numeric is None:
        return None
    return max(0.0, numeric)


def _positive_int(value: Any, default: int) -> int:
    numeric = _number_or_none(value)
    if numeric is None or numeric < 1:
        return default
    return int(numeric)


def _nonnegative_int(value: Any, default: int) -> int:
    numeric = _number_or_none(value)
    if numeric is None or numeric < 0:
        return default
    return int(numeric)


def _nonnegative_int_or_none(value: Any) -> int | None:
    numeric = _number_or_none(value)
    if numeric is None:
        return None
    return max(0, int(numeric))


def _clean_number(value: float | int | None) -> float | int | None:
    if value is None:
        return None
    numeric = float(value)
    if abs(numeric - round(numeric)) < EPSILON:
        return int(round(numeric))
    return round(numeric, 6)

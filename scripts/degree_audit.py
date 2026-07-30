"""Evidence-bounded degree progress audit for normalized planner data."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import planner_schema


PASS_STATUSES = {"passed", "pass", "completed", "complete", "earned", "通过", "已修", "已完成"}
FAIL_STATUSES = {"failed", "fail", "withdrawn", "incomplete", "未通过", "不及格", "退课"}
_MISSING = object()


def audit_degree_progress(
    transcript: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    training_requirements: Sequence[Mapping[str, Any]],
    substitution_relations: Sequence[Mapping[str, Any]] | None = None,
    *,
    planning_term: str | None = None,
    transcript_provided: bool | None = None,
) -> dict[str, Any]:
    """Audit explicit transcript evidence against explicit requirement rules.

    A substitution is accepted when it has a source and medium/high confidence,
    or when the user has explicitly confirmed it. Low-confidence or sourceless
    unconfirmed edges are reported as ``needs_confirmation`` and never counted.
    """
    effective_transcript_provided = (
        transcript is not None
        if transcript_provided is None
        else bool(transcript_provided)
    )
    transcript_input = [] if transcript is None else transcript
    completed, transcript_evidence = _normalize_transcript(transcript_input)
    requirements = [
        planner_schema.normalize_training_requirement(requirement)
        for requirement in training_requirements
        if isinstance(requirement, Mapping)
    ]
    relations = [
        planner_schema.normalize_substitution_relation(relation)
        for relation in (substitution_relations or [])
        if isinstance(relation, Mapping)
    ]
    effective_term = planning_term or _transcript_term(transcript_input)

    output: dict[str, Any] = {
        "credit_accounting_policy": "independent_requirements",
        "warnings": [
            "各培养要求独立计算课程学分；跨要求复用尚未裁决，最终毕业审核需按官方培养方案确认。"
        ],
        "satisfied": [],
        "covered_by_substitution": [],
        "unmet": [],
        "needs_confirmation": [],
        "not_applicable": [],
        "remaining_credits": 0,
        "evidence": transcript_evidence,
    }

    for requirement in requirements:
        if not _term_applies(requirement, effective_term):
            entry = _base_entry(requirement)
            entry["status"] = "not_applicable"
            entry["remaining_credits"] = 0
            entry["evidence"] = [
                {
                    "type": "term_scope",
                    "planning_term": effective_term,
                    "applies_to_terms": requirement["term_sensitivity"].get("applies_to_terms", []),
                    "decision": "not_applicable",
                }
            ]
            output["not_applicable"].append(entry)
            output["evidence"].extend(_tag_evidence(requirement, entry["evidence"]))
            continue

        if requirement["requirement_type"] == "course":
            entry = _audit_course_requirement(requirement, completed, relations)
        else:
            entry = _audit_credit_requirement(requirement, completed, relations)
        output[entry["status"]].append(entry)
        output["evidence"].extend(_tag_evidence(requirement, entry["evidence"]))
        if requirement.get("required", False):
            output["remaining_credits"] += entry["remaining_credits"]

    output["remaining_credits"] = _clean_number(output["remaining_credits"])
    training_requirements_present = bool(requirements)
    if not training_requirements_present:
        assessment_status = "not_assessable"
        output["remaining_credits"] = None
    elif not effective_transcript_provided:
        assessment_status = "provisional"
    else:
        assessment_status = "assessed"
    output["assessment"] = {
        "status": assessment_status,
        "training_requirements_present": training_requirements_present,
        "transcript_provided": effective_transcript_provided,
        "needs_confirmation_count": len(output["needs_confirmation"]),
        "claim_ceiling": planner_schema.AUDIT_CLAIM_CEILING,
    }
    return output


def audit_planner_data(
    planner_data: Mapping[str, Any],
    transcript: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None | object = _MISSING,
) -> dict[str, Any]:
    """Convenience entry point for a planner request plus transcript index."""
    if not isinstance(planner_data, Mapping):
        raise TypeError("planner_data must be an object")
    transcript_provided = transcript is not _MISSING and transcript is not None
    if transcript is _MISSING or transcript is None:
        transcript = []
        transcript_provided = False
        for key in ("transcript", "completed_courses", "learned_courses"):
            if key in planner_data:
                transcript = planner_data[key]
                transcript_provided = True
                break
    profile = planner_data.get("student_profile")
    planning_term = profile.get("planning_term") if isinstance(profile, Mapping) else None
    return audit_degree_progress(
        transcript,  # type: ignore[arg-type]
        planner_data.get("training_requirements", []),
        planner_data.get("substitution_relations", []),
        planning_term=planning_term,
        transcript_provided=transcript_provided,
    )


def _audit_course_requirement(
    requirement: Mapping[str, Any],
    completed: Mapping[str, dict[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    entry = _base_entry(requirement)
    codes = set(requirement.get("course_codes", []))
    direct = [completed[code] for code in sorted(codes & set(completed))]
    if not direct and requirement.get("course_name"):
        direct = [
            course
            for course in completed.values()
            if course.get("course_name") == requirement.get("course_name")
        ]
    if direct:
        entry["status"] = "satisfied"
        entry["covered_credits"] = entry["required_credits"]
        entry["remaining_credits"] = 0
        entry["evidence"] = [_direct_evidence(course) for course in direct]
        return entry

    accepted, pending = _matching_substitutions(codes, completed, relations)
    if accepted:
        entry["status"] = "covered_by_substitution"
        entry["covered_credits"] = entry["required_credits"]
        entry["remaining_credits"] = 0
        entry["evidence"] = accepted + pending
    elif pending:
        entry["status"] = "needs_confirmation"
        entry["evidence"] = pending
    else:
        entry["status"] = "unmet"
        entry["evidence"] = [
            {
                "type": "absence",
                "required_course_codes": sorted(codes),
                "decision": "unmet",
            }
        ]
    return entry


def _audit_credit_requirement(
    requirement: Mapping[str, Any],
    completed: Mapping[str, dict[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    entry = _base_entry(requirement)
    codes = set(requirement.get("course_codes", []))
    direct_codes = sorted(codes & set(completed))
    evidence = [_direct_evidence(completed[code]) for code in direct_codes]
    counted_targets = set(direct_codes)
    covered_credits = sum(completed[code]["credits"] for code in direct_codes)

    accepted, pending = _matching_substitutions(codes, completed, relations)
    for item in accepted:
        target_code = item["completed_course_code"]
        if target_code not in counted_targets:
            covered_credits += completed[target_code]["credits"]
            counted_targets.add(target_code)
        evidence.append(item)
    evidence.extend(pending)

    entry["covered_credits"] = _clean_number(
        min(float(entry["required_credits"]), covered_credits)
    )
    entry["remaining_credits"] = _clean_number(
        max(0.0, float(entry["required_credits"]) - covered_credits)
    )
    entry["evidence"] = evidence
    if entry["remaining_credits"] == 0:
        entry["status"] = "covered_by_substitution" if accepted else "satisfied"
    elif pending:
        entry["status"] = "needs_confirmation"
    else:
        entry["status"] = "unmet"
        if not evidence:
            entry["evidence"] = [
                {
                    "type": "absence",
                    "eligible_course_codes": sorted(codes),
                    "decision": "unmet",
                }
            ]
    return entry


def _matching_substitutions(
    requirement_codes: set[str],
    completed: Mapping[str, dict[str, Any]],
    relations: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    accepted: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for relation in relations:
        source_code = relation.get("source_course_code", "")
        target_code = relation.get("target_course_code", "")
        if source_code not in requirement_codes or target_code not in completed:
            continue
        has_source = _has_source(relation.get("source"))
        confidence = relation.get("confidence", "low")
        confirmed = relation.get("confirmed_by_user") is True
        is_accepted = confirmed or (has_source and confidence in {"medium", "high"})
        decision = "accepted" if is_accepted else "needs_confirmation"
        key = (source_code, target_code, decision)
        if key in seen:
            continue
        seen.add(key)
        evidence = {
            "type": "substitution",
            "required_course_code": source_code,
            "completed_course_code": target_code,
            "source": relation.get("source"),
            "confidence": confidence,
            "confirmed_by_user": confirmed,
            "decision": decision,
        }
        if not is_accepted:
            evidence["reason"] = (
                "user_confirmation_required"
                if confirmed is False
                else "insufficient_evidence"
            )
            if not has_source:
                evidence["source_missing"] = True
            if confidence == "low":
                evidence["low_confidence"] = True
            pending.append(evidence)
        else:
            accepted.append(evidence)
    return accepted, pending


def _normalize_transcript(
    transcript: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    records = _transcript_records(transcript)
    completed: dict[str, dict[str, Any]] = {}
    attempt_counts: dict[str, int] = {}
    ignored_attempts: dict[str, int] = {}
    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        code = planner_schema.canonical_course_code(
            raw.get("base_course_code") or raw.get("course_code") or raw.get("code")
        )
        if not code:
            continue
        attempt_counts[code] = attempt_counts.get(code, 0) + 1
        if not _is_completed_attempt(raw):
            ignored_attempts[code] = ignored_attempts.get(code, 0) + 1
            continue
        credits = _credits(raw.get("credits", 0))
        candidate = {
            "course_code": code,
            "course_name": raw.get("course_name") or raw.get("name"),
            "credits": credits,
            "source": raw.get("source"),
            "provenance": raw.get("provenance"),
        }
        previous = completed.get(code)
        if previous is None or candidate["credits"] > previous["credits"]:
            completed[code] = candidate

    evidence: list[dict[str, Any]] = []
    for code in sorted(attempt_counts):
        if code not in completed:
            continue
        completed[code]["attempt_count"] = attempt_counts[code]
        completed[code]["ignored_attempts"] = ignored_attempts.get(code, 0)
        evidence.append(
            {
                "type": "transcript_course",
                "course_code": code,
                "credits": completed[code]["credits"],
                "attempt_count": attempt_counts[code],
                "ignored_attempts": ignored_attempts.get(code, 0),
                "decision": "counted_once",
            }
        )
    return completed, evidence


def _transcript_records(
    transcript: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> list[Any]:
    if isinstance(transcript, Mapping):
        for key in ("completed_courses", "learned_courses", "courses"):
            value = transcript.get(key)
            if isinstance(value, list):
                return value
        return []
    if isinstance(transcript, Sequence) and not isinstance(transcript, (str, bytes)):
        return list(transcript)
    raise TypeError("transcript must be an object or a list of course objects")


def _transcript_term(transcript: Any) -> str | None:
    if isinstance(transcript, Mapping):
        value = transcript.get("planning_term")
        return str(value) if value is not None else None
    return None


def _is_completed_attempt(course: Mapping[str, Any]) -> bool:
    if "passed" in course:
        return course.get("passed") is True
    if "completed" in course and isinstance(course.get("completed"), bool):
        return course.get("completed") is True
    status = str(course.get("status", "")).strip().lower()
    if status in FAIL_STATUSES:
        return False
    if status in PASS_STATUSES:
        return True
    return True


def _base_entry(requirement: Mapping[str, Any]) -> dict[str, Any]:
    required_credits = _credits(requirement.get("required_credits", 0))
    return {
        "requirement_id": requirement.get("id"),
        "requirement_type": requirement.get("requirement_type"),
        "required": requirement.get("required", False),
        "required_credits": _clean_number(required_credits),
        "covered_credits": 0,
        "remaining_credits": _clean_number(required_credits),
        "status": "unmet",
        "evidence": [],
    }


def _direct_evidence(course: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "direct_completion",
        "course_code": course.get("course_code"),
        "credits": _clean_number(course.get("credits", 0)),
        "attempt_count": course.get("attempt_count", 1),
        "ignored_attempts": course.get("ignored_attempts", 0),
        "source": course.get("source"),
        "provenance": course.get("provenance"),
        "decision": "counted_once",
    }


def _tag_evidence(
    requirement: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [
        {"requirement_id": requirement.get("id"), **dict(item)}
        for item in evidence
    ]


def _term_applies(requirement: Mapping[str, Any], planning_term: str | None) -> bool:
    sensitivity = requirement.get("term_sensitivity")
    if not isinstance(sensitivity, Mapping):
        return True
    terms = sensitivity.get("applies_to_terms")
    if not isinstance(terms, list) or not terms or planning_term is None:
        return True
    return planning_term in terms


def _has_source(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, list):
        return bool(value)
    return False


def _credits(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _clean_number(value: Any) -> int | float:
    number = float(value)
    return int(number) if number.is_integer() else round(number, 6)

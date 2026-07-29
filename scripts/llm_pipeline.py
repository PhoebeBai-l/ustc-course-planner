"""Deterministic orchestration for optional v0.5 LLM course advice.

The orchestrator owns redaction, catalog recall, evidence resolution, offline
replay, and atomic mapping.  Provider transports remain isolated in
``deepseek_adapter`` and are injectable for offline tests.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

import catalog_advice
import deepseek_adapter
from llm_contract import (
    CONTRACT_DETAIL_CODES,
    LLMContractError,
    PLANNING_SLICE_FIELDS,
    SAFE_FAILURE_PATHS,
    build_planning_slice,
    validate_advice_output,
    validate_intent_output,
)


SCHEMA_VERSION = "1.0"
DEFAULT_MODEL = deepseek_adapter.DEFAULT_MODEL
PROVIDER_ALIAS = "deepseek"
MAX_CANDIDATES_PER_INTENT = 8
MAX_UNIQUE_CANDIDATES = 40
MAX_CALLS_PER_STAGE = deepseek_adapter.MAX_RETRIES_PER_STAGE + 1
MAX_RETRIES_PER_STAGE = deepseek_adapter.MAX_RETRIES_PER_STAGE

TERMINAL_REASON_CODES = frozenset(
    {"completed", "disabled", "no_match", "v0_4_fallback"}
)
CANONICAL_ROOT_CAUSES = frozenset(
    {
        "missing_configuration",
        "insufficient_evidence",
        "authentication_failed",
        "payment_or_quota_exceeded",
        "provider_rate_limited",
        "provider_server_error",
        "timeout",
        "invalid_json",
        "schema_rejected",
        "unsafe_output",
        "evidence_rejected",
        "provider_failure",
        "contract_rejected",
    }
)
CANONICAL_REASON_CODES = TERMINAL_REASON_CODES | CANONICAL_ROOT_CAUSES
_REASON_CODE_ALIASES = {
    "rate_limited": "provider_rate_limited",
    "server_failure": "provider_server_error",
    "provider_client_error": "provider_failure",
    "provider_error": "provider_failure",
}
_SUCCESS_STAGE_CODES = frozenset({"completed", "mock", "offline", "offline_advice"})
_CONFIGURATION_CODES = frozenset(
    {"configuration_error", "missing_configuration", "model_not_allowed"}
)
_SAFE_MODES = frozenset(
    {"disabled", "mock", "offline", "offline_advice", "provider", "deepseek"}
)
_RESERVED_ADAPTER_OPTIONS = frozenset(
    {
        "mode",
        "planner_input",
        "intent",
        "candidates",
        "evidence_refs",
        "model",
        "offline_bundle",
        "offline_advice",
    }
)
_TOKEN_BUCKETS = frozenset(
    {
        "not_applicable",
        "unknown",
        "0",
        "1-250",
        "251-750",
        "751-1500",
        "1501-3000",
        "over-3000",
    }
)
_LATENCY_BUCKETS = frozenset(
    {
        "not_applicable",
        "unknown",
        "under-1s",
        "1-5s",
        "5-30s",
        "30-90s",
        "over-90s",
    }
)
_FAILURE_DETAIL_CODES = CONTRACT_DETAIL_CODES | frozenset(
    {"truncated_output", "unexpected_finish_reason"}
)
_INVALID_JSON_CONTRACT_CODES = frozenset({"empty_response", "malformed_json"})
_UNSAFE_OUTPUT_CONTRACT_CODES = frozenset(
    {
        "unsafe_control_character",
        "unsafe_link",
        "unsafe_output",
        "unsafe_secret_like",
    }
)
_CONSTRAINT_SUMMARY_FIELDS = (
    "must_include",
    "must_exclude",
    "allowed_campuses",
    "avoid_time_windows",
    "max_conflict_units",
    "max_simultaneous_overlaps",
    "desired_free_days",
)
_SETTING_SUMMARY_FIELDS = (
    "allow_conflicts",
    "high_tech_adjacent_transfer",
    "workload_policy",
    "include_full_courses",
)


class _PipelineFailure(Exception):
    """Internal fixed-code failure that never retains rejected material."""

    def __init__(
        self,
        reason_code: str,
        *,
        metrics: Mapping[str, Any] | None = None,
        stage: str | None = None,
        detail_code: Any = None,
        failure_path: Any = None,
    ):
        safe_code = _canonical_reason_code(reason_code)
        self.reason_code = safe_code
        safe_metrics = _safe_metrics(metrics)
        safe_metrics = _with_failure_diagnostic(
            safe_metrics,
            detail_code=detail_code,
            failure_path=failure_path,
        )
        self.metrics = _mark_failed_stage(safe_metrics, stage)
        super().__init__(safe_code)


def run_advisory_pipeline(
    planner_input: Mapping[str, Any],
    degree_audit: Mapping[str, Any] | None = None,
    *,
    mode: str = "disabled",
    offline_bundle: Mapping[str, Any] | None = None,
    model: str = DEFAULT_MODEL,
    env: Mapping[str, str] | None = None,
    request_fn: Callable[..., Any] | Any | None = None,
    intent_runner: Callable[..., Mapping[str, Any]] | None = None,
    advice_runner: Callable[..., Mapping[str, Any]] | None = None,
    adapter_options: Mapping[str, Any] | None = None,
    evidence_refs: Iterable[str] | Mapping[str, Any] = (),
) -> dict[str, Any]:
    """Run redaction, intent, recall, one advice stage, and atomic mapping.

    The optional positional ``degree_audit`` preserves the current public
    pipeline call while keeping raw audit material out of all returned
    artifacts and provider inputs.
    """
    normalized_mode = _normalize_mode(mode)
    safe_model = _safe_model(model)
    artifacts = _empty_artifacts()
    stage_metrics = _empty_metrics()

    if normalized_mode == "invalid":
        return _fallback_result(
            artifacts,
            causal_reason="contract_rejected",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    try:
        planning_slice, derived_evidence = _derive_planning_slice(
            planner_input,
            degree_audit,
        )
        artifacts["catalog_digest"] = catalog_advice.build_catalog_digest(
            _candidate_courses(planner_input)
        )
        base_evidence = _merge_evidence_refs(derived_evidence, evidence_refs)
        # Validate the evidence vocabulary locally before any runner can be
        # selected.  The fixed empty payload cannot retain rejected input.
        validate_intent_output(_empty_intent(), base_evidence)
    except (LLMContractError, TypeError, ValueError, OverflowError):
        return _fallback_result(
            artifacts,
            causal_reason="contract_rejected",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    if normalized_mode == "disabled":
        return _direct_fallback_result(
            artifacts,
            reason_code="disabled",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    if normalized_mode == "offline" and offline_bundle is None:
        return _fallback_result(
            artifacts,
            causal_reason="missing_configuration",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    try:
        options = _adapter_options(
            adapter_options,
            env=env,
            request_fn=request_fn,
        )
        if normalized_mode == "offline":
            intent_payload, advice_payload = _offline_payloads(offline_bundle)
        else:
            selected_intent_runner = intent_runner or _default_intent_runner
            intent_options = _stage_options(
                options,
                use_default=intent_runner is None,
                env=env,
                request_fn=request_fn,
            )
            intent_result = selected_intent_runner(
                _adapter_mode(normalized_mode),
                planning_slice,
                evidence_refs=base_evidence,
                model=model,
                **intent_options,
            )
            intent_payload, intent_metrics = _stage_payload(
                intent_result,
                "intent",
            )
            stage_metrics = _merge_metrics(stage_metrics, intent_metrics)
            advice_payload = None
        intent = validate_intent_output(intent_payload, base_evidence)
        stage_metrics = _mark_completed_stage(stage_metrics, "intent")
        artifacts["intent"] = intent
    except _PipelineFailure as failure:
        stage_metrics = _merge_metrics(stage_metrics, failure.metrics)
        stage_metrics = _mark_failed_stage(stage_metrics, "intent")
        return _fallback_result(
            artifacts,
            causal_reason=failure.reason_code,
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )
    except LLMContractError as exc:
        return _fallback_result(
            artifacts,
            causal_reason=_contract_failure_reason(exc),
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(
                _with_contract_diagnostic(stage_metrics, exc),
                "intent",
            ),
        )
    except TimeoutError:
        return _fallback_result(
            artifacts,
            causal_reason="timeout",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "intent"),
        )
    except (ConnectionError, OSError):
        return _fallback_result(
            artifacts,
            causal_reason="provider_failure",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "intent"),
        )
    except Exception:
        return _fallback_result(
            artifacts,
            causal_reason="provider_failure",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "intent"),
        )

    if (
        intent["status"] == "insufficient_evidence"
        or not intent["course_intents"]
    ):
        return _fallback_result(
            artifacts,
            causal_reason="insufficient_evidence",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "intent"),
        )

    try:
        match_report = catalog_advice.recall_catalog_candidates(
            artifacts["catalog_digest"],
            intent,
            max_per_intent=MAX_CANDIDATES_PER_INTENT,
            max_unique=MAX_UNIQUE_CANDIDATES,
        )
        artifacts["match_report"] = match_report
        candidate_groups, candidates = _candidate_review(
            artifacts["catalog_digest"],
            match_report,
        )
        _validate_candidate_bounds(candidate_groups, candidates)
        catalog_evidence = [
            f"catalog:{catalog_ref}"
            for catalog_ref in match_report["candidate_catalog_refs"]
        ]
        advice_evidence = _merge_evidence_refs(base_evidence, catalog_evidence)
        allowed_catalog_refs = match_report["candidate_catalog_refs"]
    except (TypeError, ValueError, KeyError, LLMContractError):
        return _fallback_result(
            artifacts,
            causal_reason="contract_rejected",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    if match_report["status"] == "no_match" or not candidates:
        return _direct_fallback_result(
            artifacts,
            reason_code="no_match",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    try:
        if normalized_mode == "offline":
            raw_advice = advice_payload
        else:
            selected_advice_runner = advice_runner or _default_advice_runner
            advice_options = _stage_options(
                options,
                use_default=advice_runner is None,
                env=env,
                request_fn=request_fn,
            )
            advice_result = selected_advice_runner(
                _adapter_mode(normalized_mode),
                planning_slice,
                intent,
                candidate_groups,
                evidence_refs=advice_evidence,
                model=model,
                **advice_options,
            )
            raw_advice, advice_metrics = _stage_payload(
                advice_result,
                "advice",
            )
            stage_metrics = _merge_metrics(stage_metrics, advice_metrics)
        advice = validate_advice_output(
            raw_advice,
            allowed_catalog_refs,
            advice_evidence,
        )
        stage_metrics = _mark_completed_stage(stage_metrics, "advice")
        artifacts["advice"] = advice
    except _PipelineFailure as failure:
        stage_metrics = _merge_metrics(stage_metrics, failure.metrics)
        stage_metrics = _mark_failed_stage(stage_metrics, "advice")
        return _fallback_result(
            artifacts,
            causal_reason=failure.reason_code,
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )
    except LLMContractError as exc:
        return _fallback_result(
            artifacts,
            causal_reason=_contract_failure_reason(exc),
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(
                _with_contract_diagnostic(stage_metrics, exc),
                "advice",
            ),
        )
    except TimeoutError:
        return _fallback_result(
            artifacts,
            causal_reason="timeout",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "advice"),
        )
    except (ConnectionError, OSError):
        return _fallback_result(
            artifacts,
            causal_reason="provider_failure",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "advice"),
        )
    except Exception:
        return _fallback_result(
            artifacts,
            causal_reason="provider_failure",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "advice"),
        )

    if (
        advice["status"] == "insufficient_evidence"
        or not advice["course_preferences"]
    ):
        return _fallback_result(
            artifacts,
            causal_reason="insufficient_evidence",
            mode=normalized_mode,
            model=safe_model,
            metrics=_mark_failed_stage(stage_metrics, "advice"),
        )

    try:
        section_mapping = catalog_advice.map_advice_to_sections(
            artifacts["catalog_digest"],
            advice,
        )
    except (TypeError, ValueError, KeyError):
        return _fallback_result(
            artifacts,
            causal_reason="contract_rejected",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )
    if section_mapping.get("status") != "applied":
        return _fallback_result(
            artifacts,
            causal_reason="contract_rejected",
            mode=normalized_mode,
            model=safe_model,
            metrics=stage_metrics,
        )

    return _result(
        artifacts,
        section_mapping=section_mapping,
        applied=True,
        mode=normalized_mode,
        model=safe_model,
        status="completed",
        reason_code="completed",
        reason_codes=["completed"],
        ranking_policy="llm_advisory_v1",
        metrics=stage_metrics,
    )


def _derive_planning_slice(
    planner_input: Mapping[str, Any],
    degree_audit: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(planner_input, Mapping):
        raise TypeError("planner input must be an object")
    profile = _mapping_or_empty(planner_input.get("student_profile"))
    primary_plan = _mapping_or_empty(profile.get("primary_plan"))
    settings = _mapping_or_empty(planner_input.get("settings"))
    constraints = _mapping_or_empty(planner_input.get("constraints"))

    source: dict[str, Any] = {}
    _copy_if_present(source, "planning_term", profile.get("planning_term"))
    _copy_if_present(source, "primary_plan_year", primary_plan.get("year"))
    _copy_if_present(source, "department", primary_plan.get("department"))
    _copy_if_present(source, "major", primary_plan.get("major"))
    source["additional_plan_names"] = _additional_plan_names(
        profile.get("additional_plans", [])
    )
    source["preferences"] = _preference_slice(planner_input.get("preferences"))
    if "target_credits" in settings:
        source["target_credits"] = copy.deepcopy(settings["target_credits"])

    constraints_summary: dict[str, Any] = {}
    for field in _CONSTRAINT_SUMMARY_FIELDS:
        if field in constraints:
            constraints_summary[field] = copy.deepcopy(constraints[field])
    for field in _SETTING_SUMMARY_FIELDS:
        if field in settings:
            constraints_summary[field] = copy.deepcopy(settings[field])
    source["constraints_summary"] = constraints_summary

    audit_input = degree_audit
    if audit_input is None:
        candidate_audit = planner_input.get(
            "degree_audit",
            planner_input.get("degree_audit_summary"),
        )
        if isinstance(candidate_audit, Mapping):
            audit_input = candidate_audit
    summary, audit_refs = _degree_audit_summary(
        audit_input,
        planner_input.get("training_requirements"),
    )
    source["degree_audit_summary"] = summary
    planning_slice = build_planning_slice(source)
    request_refs = [
        f"request:{field}"
        for field in PLANNING_SLICE_FIELDS
        if field in planning_slice and field != "degree_audit_summary"
    ]
    return planning_slice, sorted(set(request_refs + audit_refs))


def _degree_audit_summary(
    audit: Mapping[str, Any] | None,
    requirements: Any,
) -> tuple[dict[str, Any], list[str]]:
    audit_source = _mapping_or_empty(audit)
    summary: dict[str, Any] = {}
    assessment = audit_source.get("assessment")
    if isinstance(assessment, Mapping):
        summary["assessment"] = {
            key: copy.deepcopy(assessment[key])
            for key in (
                "status",
                "training_requirements_present",
                "needs_confirmation_count",
                "claim_ceiling",
            )
            if key in assessment
        }
    if "remaining_credits" in audit_source:
        summary["remaining_credits"] = copy.deepcopy(
            audit_source["remaining_credits"]
        )

    statuses: dict[str, dict[str, Any]] = {}
    for status in (
        "satisfied",
        "covered_by_substitution",
        "unmet",
        "needs_confirmation",
        "not_applicable",
    ):
        entries = audit_source.get(status, [])
        if not _is_sequence(entries):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            requirement_id = _safe_identifier(entry.get("requirement_id"))
            if not requirement_id:
                continue
            item: dict[str, Any] = {
                "requirement_id": requirement_id,
                "status": status,
            }
            if "remaining_credits" in entry:
                item["remaining_credits"] = copy.deepcopy(
                    entry["remaining_credits"]
                )
            statuses[requirement_id] = item

    requirement_ids: set[str] = set(statuses)
    supplied_ids = audit_source.get("requirement_ids", [])
    if _is_sequence(supplied_ids):
        for value in supplied_ids:
            requirement_id = _safe_identifier(value)
            if requirement_id:
                requirement_ids.add(requirement_id)
    if _is_sequence(requirements):
        for requirement in requirements:
            if not isinstance(requirement, Mapping):
                continue
            requirement_id = _safe_identifier(requirement.get("id"))
            if requirement_id:
                requirement_ids.add(requirement_id)
    if requirement_ids:
        summary["requirement_ids"] = sorted(requirement_ids)[:80]
    if statuses:
        summary["requirement_statuses"] = [
            statuses[key] for key in sorted(statuses)[:80]
        ]
    summary["requirement_count"] = len(requirement_ids)
    refs = [f"audit:{identifier}" for identifier in sorted(requirement_ids)[:80]]
    return summary, refs


def _candidate_review(
    catalog_digest: Mapping[str, Any],
    match_report: Mapping[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    entries = catalog_digest.get("courses")
    reports = match_report.get("intents")
    if not _is_sequence(entries) or not _is_sequence(reports):
        raise TypeError("catalog and match reports must contain lists")
    entries_by_ref = {
        entry.get("catalog_ref"): entry
        for entry in entries
        if isinstance(entry, Mapping) and isinstance(entry.get("catalog_ref"), str)
    }
    groups: dict[str, list[dict[str, Any]]] = {}
    flattened: dict[str, dict[str, Any]] = {}
    category_rank = {
        category: index
        for index, category in enumerate(catalog_advice.MATCH_CATEGORY_ORDER)
    }

    for report in reports:
        if not isinstance(report, Mapping):
            raise TypeError("intent report must be an object")
        intent_id = report.get("intent_id")
        candidates = report.get("candidates")
        if not isinstance(intent_id, str) or not intent_id or not _is_sequence(candidates):
            raise TypeError("intent report is malformed")
        group: list[dict[str, Any]] = []
        for match in candidates:
            if not isinstance(match, Mapping):
                raise TypeError("candidate match must be an object")
            catalog_ref = match.get("catalog_ref")
            entry = entries_by_ref.get(catalog_ref)
            if not isinstance(catalog_ref, str) or not isinstance(entry, Mapping):
                raise ValueError("candidate catalog reference is unknown")
            candidate = _review_candidate(entry, match)
            group.append(candidate)
            existing = flattened.get(catalog_ref)
            if existing is None:
                flattened[catalog_ref] = copy.deepcopy(candidate)
            else:
                existing_terms = set(existing.get("match_terms", []))
                existing_terms.update(candidate.get("match_terms", []))
                existing["match_terms"] = sorted(existing_terms)
                existing_rank = category_rank.get(
                    str(existing.get("match_type")), len(category_rank)
                )
                candidate_rank = category_rank.get(
                    str(candidate.get("match_type")), len(category_rank)
                )
                if (
                    candidate_rank,
                    -float(candidate.get("match_score", 0)),
                ) < (
                    existing_rank,
                    -float(existing.get("match_score", 0)),
                ):
                    existing["match_type"] = candidate["match_type"]
                    existing["match_score"] = candidate["match_score"]
        groups[intent_id] = group
    return groups, [flattened[key] for key in sorted(flattened)]


def _review_candidate(
    entry: Mapping[str, Any],
    match: Mapping[str, Any],
) -> dict[str, Any]:
    catalog_ref = entry["catalog_ref"]
    return {
        "catalog_ref": catalog_ref,
        "course_code": entry.get("course_code", ""),
        "course_name": entry.get("course_name", ""),
        "normalized_course_name": entry.get("normalized_course_name", ""),
        "credits": copy.deepcopy(entry.get("credits")),
        "semantic_tags": copy.deepcopy(entry.get("semantic_tags", [])),
        "match_type": match.get("match_category", ""),
        "match_terms": copy.deepcopy(match.get("matched_terms", [])),
        "match_score": copy.deepcopy(match.get("coverage", 0)),
        "evidence_refs": [f"catalog:{catalog_ref}"],
    }


def _validate_candidate_bounds(
    groups: Mapping[str, Sequence[Mapping[str, Any]]],
    candidates: Sequence[Mapping[str, Any]],
) -> None:
    if any(len(group) > MAX_CANDIDATES_PER_INTENT for group in groups.values()):
        raise ValueError("per-intent candidate bound exceeded")
    refs = [candidate.get("catalog_ref") for candidate in candidates]
    if len(candidates) > MAX_UNIQUE_CANDIDATES or len(refs) != len(set(refs)):
        raise ValueError("unique candidate bound exceeded")


def _offline_payloads(
    bundle: Mapping[str, Any] | None,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    if not isinstance(bundle, Mapping):
        raise _PipelineFailure("contract_rejected")
    if set(bundle) != {"schema_version", "intent", "advice"}:
        raise _PipelineFailure("contract_rejected")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise _PipelineFailure("contract_rejected")
    intent = bundle.get("intent")
    advice = bundle.get("advice")
    if not isinstance(intent, Mapping) or not isinstance(advice, Mapping):
        raise _PipelineFailure("contract_rejected")
    return copy.deepcopy(dict(intent)), copy.deepcopy(dict(advice))


def _stage_payload(
    result: Any,
    field: str,
) -> tuple[Mapping[str, Any], dict[str, Any]]:
    if not isinstance(result, Mapping):
        raise _PipelineFailure("contract_rejected", stage=field)
    metrics = _empty_metrics()
    if field in result:
        report = result.get("run_report")
        if report is not None:
            if not isinstance(report, Mapping):
                raise _PipelineFailure("contract_rejected", stage=field)
            metrics = _stage_report_metrics(report)
            _check_stage_report(report, metrics=metrics, stage=field)
        payload = result[field]
    else:
        payload = result
    if not isinstance(payload, Mapping):
        raise _PipelineFailure("contract_rejected", metrics=metrics, stage=field)
    return payload, metrics


def _check_stage_report(
    report: Mapping[str, Any],
    *,
    metrics: Mapping[str, Any],
    stage: str,
) -> None:
    reported_stage = report.get("stage")
    if reported_stage is not None and reported_stage != stage:
        raise _PipelineFailure("contract_rejected", metrics=metrics, stage=stage)
    reason = report.get("reason_code")
    if reason is None:
        status = report.get("status")
        if isinstance(status, str) and status.casefold() in {"completed", "success"}:
            return
        raise _PipelineFailure("contract_rejected", metrics=metrics, stage=stage)
    if not isinstance(reason, str):
        raise _PipelineFailure("contract_rejected", metrics=metrics, stage=stage)
    normalized = reason.casefold()
    if normalized in _SUCCESS_STAGE_CODES:
        return
    if normalized in _CONFIGURATION_CODES:
        raise _PipelineFailure(
            "missing_configuration",
            metrics=metrics,
            stage=stage,
        )
    normalized = _canonical_reason_code(normalized)
    if normalized in CANONICAL_ROOT_CAUSES:
        raise _PipelineFailure(normalized, metrics=metrics, stage=stage)
    if normalized == "disabled":
        raise _PipelineFailure("disabled", metrics=metrics, stage=stage)
    if normalized == "insufficient_evidence":
        raise _PipelineFailure(
            "insufficient_evidence",
            metrics=metrics,
            stage=stage,
        )
    raise _PipelineFailure("contract_rejected", metrics=metrics, stage=stage)


def _default_intent_runner(*args: Any, **kwargs: Any) -> Mapping[str, Any]:
    runner = getattr(deepseek_adapter, "run_intent_stage", None)
    if not callable(runner):
        raise _PipelineFailure("provider_failure")
    return runner(*args, **kwargs)


def _default_advice_runner(*args: Any, **kwargs: Any) -> Mapping[str, Any]:
    runner = getattr(deepseek_adapter, "run_advice_stage", None)
    if not callable(runner):
        raise _PipelineFailure("provider_failure")
    return runner(*args, **kwargs)


def _fallback_result(
    artifacts: Mapping[str, Mapping[str, Any]],
    *,
    causal_reason: str,
    mode: str,
    model: str,
    metrics: Mapping[str, Any],
) -> dict[str, Any]:
    safe_reason = _canonical_root_cause(causal_reason)
    return _result(
        artifacts,
        section_mapping=_empty_section_mapping(),
        applied=False,
        mode=mode,
        model=model,
        status="fallback",
        reason_code="v0_4_fallback",
        reason_codes=[safe_reason, "v0_4_fallback"],
        ranking_policy="v0.4_deterministic",
        metrics=metrics,
    )


def _direct_fallback_result(
    artifacts: Mapping[str, Mapping[str, Any]],
    *,
    reason_code: str,
    mode: str,
    model: str,
    metrics: Mapping[str, Any],
) -> dict[str, Any]:
    if reason_code not in {"disabled", "no_match"}:
        raise ValueError("direct fallback reason is invalid")
    return _result(
        artifacts,
        section_mapping=_empty_section_mapping(),
        applied=False,
        mode=mode,
        model=model,
        status=reason_code,
        reason_code=reason_code,
        reason_codes=[reason_code],
        ranking_policy="v0.4_deterministic",
        metrics=metrics,
    )


def _result(
    artifacts: Mapping[str, Mapping[str, Any]],
    *,
    section_mapping: Mapping[str, Any],
    applied: bool,
    mode: str,
    model: str,
    status: str,
    reason_code: str,
    reason_codes: Sequence[str],
    ranking_policy: str,
    metrics: Mapping[str, Any],
) -> dict[str, Any]:
    normalized_artifacts = {
        key: copy.deepcopy(dict(artifacts[key]))
        for key in ("catalog_digest", "intent", "match_report", "advice")
    }
    mapping = copy.deepcopy(dict(section_mapping))
    advice_by_course_id = (
        copy.deepcopy(mapping.get("preferences_by_section_id", {}))
        if applied
        else {}
    )
    public_mode = _public_mode(mode)
    run_report = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "mode": public_mode,
        "provider": _provider_for_mode(public_mode),
        "model": model,
        "applied": applied,
        "reason_code": reason_code,
        "reason_codes": list(reason_codes),
        "call_count": metrics["call_count"],
        "retry_count": metrics["retry_count"],
        "token_bucket": metrics["token_bucket"],
        "latency_bucket": metrics["latency_bucket"],
        "completed_stages": list(metrics["completed_stages"]),
        "failure_stage": metrics["failure_stage"],
        "failure_detail_code": metrics["failure_detail_code"],
        "failure_path": metrics["failure_path"],
        "ranking_policy": ranking_policy,
    }
    return {
        "applied": applied,
        **normalized_artifacts,
        "section_mapping": mapping,
        "advice_by_course_id": advice_by_course_id,
        "run_report": run_report,
    }


def _empty_artifacts() -> dict[str, dict[str, Any]]:
    return {
        "catalog_digest": {},
        "intent": _empty_intent(),
        "match_report": _empty_match_report(),
        "advice": _empty_advice(),
    }


def _empty_intent() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "insufficient_evidence",
        "strategy_summary": "",
        "course_intents": [],
    }


def _empty_advice() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "insufficient_evidence",
        "strategy_summary": "",
        "course_preferences": [],
    }


def _empty_match_report() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "no_match",
        "limits": {
            "max_candidates_per_intent": MAX_CANDIDATES_PER_INTENT,
            "max_unique_candidates": MAX_UNIQUE_CANDIDATES,
        },
        "candidate_catalog_refs": [],
        "intents": [],
    }


def _empty_section_mapping() -> dict[str, Any]:
    return {
        "status": "not_applied",
        "errors": [],
        "preferences_by_catalog_ref": {},
        "preferences_by_section_id": {},
    }


def _candidate_courses(planner_input: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    courses = planner_input.get("candidate_courses")
    if not _is_sequence(courses):
        raise TypeError("candidate_courses must be a list")
    return courses


def _preference_slice(value: Any) -> dict[str, Any]:
    source = _mapping_or_empty(value)
    return {
        field: copy.deepcopy(source[field])
        for field in (
            "directions",
            "knowledge_points",
            "target_courses",
            "preferred_teachers",
            "avoid",
        )
        if field in source
    }


def _additional_plan_names(value: Any) -> list[str]:
    if value is None:
        return []
    if not _is_sequence(value):
        raise TypeError("additional_plans must be a list")
    names: list[str] = []
    for item in value:
        if isinstance(item, str):
            name = item
        elif isinstance(item, Mapping):
            name = item.get("name", item.get("plan_name"))
        else:
            raise TypeError("additional plan must be a string or object")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("additional plan name must be a non-empty string")
        names.append(name)
    return names


def _adapter_options(
    value: Mapping[str, Any] | None,
    *,
    env: Mapping[str, str] | None,
    request_fn: Callable[..., Any] | Any | None,
) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or set(value) & _RESERVED_ADAPTER_OPTIONS:
        raise _PipelineFailure("contract_rejected")
    if (env is not None and "env" in value) or (
        request_fn is not None and "request_fn" in value
    ):
        raise _PipelineFailure("contract_rejected")
    return dict(value)


def _stage_options(
    options: Mapping[str, Any],
    *,
    use_default: bool,
    env: Mapping[str, str] | None,
    request_fn: Callable[..., Any] | Any | None,
) -> dict[str, Any]:
    selected = dict(options)
    if use_default:
        if env is not None:
            selected["env"] = env
        if request_fn is not None:
            selected["request_fn"] = request_fn
    return selected


def _empty_metrics() -> dict[str, Any]:
    return {
        "call_count": 0,
        "retry_count": 0,
        "token_bucket": "not_applicable",
        "latency_bucket": "not_applicable",
        "completed_stages": [],
        "failure_stage": None,
        "failure_detail_code": None,
        "failure_path": None,
    }


def _safe_metrics(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return _empty_metrics()
    call_count = value.get("call_count", 0)
    retry_count = value.get("retry_count", 0)
    token_bucket = value.get("token_bucket", "not_applicable")
    latency_bucket = value.get("latency_bucket", "not_applicable")
    completed_stages = value.get("completed_stages", [])
    failure_stage = value.get("failure_stage")
    failure_detail_code = _safe_failure_detail_code(
        value.get("failure_detail_code")
    )
    failure_path = _safe_failure_path(value.get("failure_path"))
    if (
        isinstance(call_count, bool)
        or not isinstance(call_count, int)
        or call_count < 0
        or isinstance(retry_count, bool)
        or not isinstance(retry_count, int)
        or retry_count < 0
        or retry_count > call_count
        or token_bucket not in _TOKEN_BUCKETS
        or latency_bucket not in _LATENCY_BUCKETS
        or completed_stages
        not in ([], ["intent"], ["intent", "advice"])
        or failure_stage not in {None, "intent", "advice"}
    ):
        return _empty_metrics()
    return {
        "call_count": call_count,
        "retry_count": retry_count,
        "token_bucket": token_bucket,
        "latency_bucket": latency_bucket,
        "completed_stages": list(completed_stages),
        "failure_stage": failure_stage,
        "failure_detail_code": failure_detail_code,
        "failure_path": failure_path,
    }


def _stage_report_metrics(report: Mapping[str, Any]) -> dict[str, Any]:
    metrics = _safe_metrics(report)
    if any(
        key in report and report[key] != metrics[key]
        for key in (
            "call_count",
            "retry_count",
            "token_bucket",
            "latency_bucket",
            "completed_stages",
            "failure_stage",
        )
    ):
        raise _PipelineFailure("contract_rejected")
    if (
        metrics["call_count"] > MAX_CALLS_PER_STAGE
        or metrics["retry_count"] > MAX_RETRIES_PER_STAGE
        or metrics["retry_count"] > max(metrics["call_count"] - 1, 0)
        or metrics["call_count"] > metrics["retry_count"] + 1
    ):
        raise _PipelineFailure("contract_rejected")
    return metrics


def _merge_metrics(
    first: Mapping[str, Any],
    second: Mapping[str, Any],
) -> dict[str, Any]:
    first_safe = _safe_metrics(first)
    second_safe = _safe_metrics(second)
    return {
        "call_count": first_safe["call_count"] + second_safe["call_count"],
        "retry_count": first_safe["retry_count"] + second_safe["retry_count"],
        "token_bucket": _merge_token_buckets(
            first_safe["token_bucket"],
            second_safe["token_bucket"],
        ),
        "latency_bucket": _merge_latency_buckets(
            first_safe["latency_bucket"],
            second_safe["latency_bucket"],
        ),
        "completed_stages": _merge_completed_stages(
            first_safe["completed_stages"],
            second_safe["completed_stages"],
        ),
        "failure_stage": (
            second_safe["failure_stage"] or first_safe["failure_stage"]
        ),
        "failure_detail_code": (
            second_safe["failure_detail_code"]
            or first_safe["failure_detail_code"]
        ),
        "failure_path": (
            second_safe["failure_path"] or first_safe["failure_path"]
        ),
    }


def _mark_completed_stage(
    metrics: Mapping[str, Any],
    stage: str,
) -> dict[str, Any]:
    safe = _safe_metrics(metrics)
    completed = _merge_completed_stages(
        safe["completed_stages"],
        [stage],
    )
    return {
        **safe,
        "completed_stages": completed,
        "failure_stage": None,
        "failure_detail_code": None,
        "failure_path": None,
    }


def _mark_failed_stage(
    metrics: Mapping[str, Any],
    stage: str | None,
) -> dict[str, Any]:
    safe = _safe_metrics(metrics)
    if stage not in {"intent", "advice"}:
        return safe
    return {**safe, "failure_stage": stage}


def _with_contract_diagnostic(
    metrics: Mapping[str, Any],
    exc: LLMContractError,
) -> dict[str, Any]:
    return _with_failure_diagnostic(
        metrics,
        detail_code=getattr(exc, "detail_code", None),
        failure_path=getattr(exc, "failure_path", None),
    )


def _with_failure_diagnostic(
    metrics: Mapping[str, Any],
    *,
    detail_code: Any,
    failure_path: Any,
) -> dict[str, Any]:
    safe = _safe_metrics(metrics)
    safe_detail = _safe_failure_detail_code(detail_code)
    safe_path = _safe_failure_path(failure_path)
    return {
        **safe,
        "failure_detail_code": (
            safe["failure_detail_code"]
            if detail_code is None
            else safe_detail
        ),
        "failure_path": (
            safe["failure_path"] if failure_path is None else safe_path
        ),
    }


def _safe_failure_detail_code(value: Any) -> str | None:
    return value if isinstance(value, str) and value in _FAILURE_DETAIL_CODES else None


def _safe_failure_path(value: Any) -> str | None:
    return value if isinstance(value, str) and value in SAFE_FAILURE_PATHS else None


def _merge_completed_stages(
    first: Sequence[str],
    second: Sequence[str],
) -> list[str]:
    present = set(first) | set(second)
    return [stage for stage in ("intent", "advice") if stage in present]


def _merge_token_buckets(first: str, second: str) -> str:
    if "unknown" in {first, second}:
        return "unknown"
    if first == "not_applicable":
        return second
    if second == "not_applicable":
        return first
    lower_bounds = {
        "0": 0,
        "1-250": 1,
        "251-750": 251,
        "751-1500": 751,
        "1501-3000": 1501,
        "over-3000": 3001,
    }
    if first not in lower_bounds or second not in lower_bounds:
        return "unknown"
    total = lower_bounds[first] + lower_bounds[second]
    if total == 0:
        return "0"
    if total <= 250:
        return "1-250"
    if total <= 750:
        return "251-750"
    if total <= 1500:
        return "751-1500"
    if total <= 3000:
        return "1501-3000"
    return "over-3000"


def _merge_latency_buckets(first: str, second: str) -> str:
    if "unknown" in {first, second}:
        return "unknown"
    if first == "not_applicable":
        return second
    if second == "not_applicable":
        return first
    order = ("under-1s", "1-5s", "5-30s", "30-90s", "over-90s")
    if first not in order or second not in order:
        return "unknown"
    return order[max(order.index(first), order.index(second))]


def _merge_evidence_refs(*collections: Any) -> list[str]:
    merged: set[str] = set()
    for collection in collections:
        if isinstance(collection, Mapping):
            values = collection.keys()
        elif isinstance(collection, (str, bytes)) or not isinstance(
            collection, Iterable
        ):
            raise LLMContractError("schema_invalid")
        else:
            values = collection
        for value in values:
            if not isinstance(value, str):
                raise LLMContractError("schema_invalid")
            merged.add(value)
    return sorted(merged)


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("expected an object")
    return value


def _copy_if_present(target: dict[str, Any], field: str, value: Any) -> None:
    if value is not None:
        target[field] = copy.deepcopy(value)


def _safe_identifier(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if (
        not stripped
        or len(stripped) > 200
        or any(character.isspace() or ord(character) < 32 for character in stripped)
    ):
        return ""
    return stripped


def _normalize_mode(value: Any) -> str:
    if not isinstance(value, str):
        return "invalid"
    normalized = value.strip().casefold()
    if normalized not in _SAFE_MODES:
        return "invalid"
    if normalized == "offline_advice":
        return "offline"
    if normalized == "provider":
        return "deepseek"
    return normalized


def _adapter_mode(mode: str) -> str:
    return mode


def _safe_model(value: Any) -> str:
    if isinstance(value, str) and value in deepseek_adapter.ALLOWED_MODELS:
        return value
    return "unknown"


def _provider_for_mode(mode: str) -> str:
    if mode == "deepseek":
        return PROVIDER_ALIAS
    if mode == "offline":
        return "offline"
    return "none"


def _public_mode(mode: str) -> str:
    if mode == "deepseek":
        return "deepseek"
    if mode in {"offline", "mock"}:
        return "offline"
    return "disabled"


def _canonical_reason_code(value: Any) -> str:
    if not isinstance(value, str):
        return "contract_rejected"
    normalized = value.strip().casefold()
    normalized = _REASON_CODE_ALIASES.get(normalized, normalized)
    return (
        normalized
        if normalized in CANONICAL_REASON_CODES
        else "contract_rejected"
    )


def _canonical_root_cause(value: Any) -> str:
    normalized = _canonical_reason_code(value)
    return (
        normalized
        if normalized in CANONICAL_ROOT_CAUSES
        else "contract_rejected"
    )


def _contract_failure_reason(exc: LLMContractError) -> str:
    reason_code = getattr(exc, "reason_code", "")
    if reason_code in _INVALID_JSON_CONTRACT_CODES:
        return "invalid_json"
    if reason_code in _UNSAFE_OUTPUT_CONTRACT_CODES:
        return "unsafe_output"
    if reason_code == "unknown_evidence":
        return "evidence_rejected"
    return "schema_rejected"


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    )

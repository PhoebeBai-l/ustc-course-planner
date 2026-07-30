#!/usr/bin/env python3
"""Safe, injectable DeepSeek transport for the optional v0.5 LLM advisor."""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from llm_contract import (
    LLMContractError,
    build_planning_slice,
    build_stage_one_messages,
    build_stage_two_messages,
    parse_and_validate_advice_response,
    parse_and_validate_intent_response,
    parse_json_object,
    validate_advice_output,
    validate_candidate_groups,
    validate_intent_output,
    validate_offline_bundle,
)


PROVIDER_ALIAS = "deepseek"
ALLOWED_MODELS = ("deepseek-v4-flash", "deepseek-v4-pro")
DEFAULT_MODEL = "deepseek-v4-flash"
API_KEY_ENV = "DEEPSEEK_API_KEY"
BASE_URL_ENV = "DEEPSEEK_BASE_URL"
OFFICIAL_BASE_URL = "https://api.deepseek.com"
OFFICIAL_ENDPOINT = OFFICIAL_BASE_URL + "/chat/completions"
TIMEOUT_SECONDS = 90
MAX_OUTPUT_TOKENS = 3000
RETRYABLE_HTTP_STATUSES = frozenset({429, 500, 503})
MAX_RETRIES_PER_STAGE = 1
RETRY_BACKOFF_SECONDS = 2
MAX_RESPONSE_BYTES = 1_000_000

_REAL_MODES = frozenset({"deepseek", "provider"})
_OFFLINE_MODES = frozenset({"offline", "offline_advice"})
_SUPPORTED_MODES = frozenset({"disabled", "mock"}) | _REAL_MODES | _OFFLINE_MODES
_SAFE_REASON_CODES = frozenset(
    {
        "authentication_failed",
        "completed",
        "disabled",
        "evidence_rejected",
        "invalid_json",
        "missing_configuration",
        "insufficient_evidence",
        "no_match",
        "payment_or_quota_exceeded",
        "provider_failure",
        "provider_rate_limited",
        "provider_server_error",
        "schema_rejected",
        "contract_rejected",
        "timeout",
        "unsafe_output",
        "v0_4_fallback",
    }
)
_REASON_CODE_ALIASES = {
    "rate_limited": "provider_rate_limited",
    "server_failure": "provider_server_error",
    "provider_client_error": "provider_failure",
    "provider_error": "provider_failure",
}
_INTERNAL_FAILURE_CODES = frozenset(
    {
        "authentication_failed",
        "invalid_json",
        "provider_client_error",
        "provider_error",
        "payment_or_quota_exceeded",
        "provider_rate_limited",
        "provider_server_error",
        "schema_rejected",
        "timeout",
    }
)

_INVALID_JSON_CONTRACT_CODES = frozenset(
    {"empty_response", "malformed_json"}
)
_UNSAFE_OUTPUT_CONTRACT_CODES = frozenset(
    {
        "unsafe_control_character",
        "unsafe_link",
        "unsafe_output",
        "unsafe_secret_like",
    }
)
_SAFE_FAILURE_DETAIL_CODES = frozenset(
    {
        "missing_field",
        "unknown_field",
        "type_mismatch",
        "enum_mismatch",
        "limit_exceeded",
        "schema_version_mismatch",
        "unknown_catalog_ref",
        "unknown_evidence",
        "duplicate_identifier",
        "truncated_output",
        "unexpected_finish_reason",
    }
)
_SAFE_FAILURE_PATHS = frozenset(
    {
        "/",
        "/schema_version",
        "/status",
        "/strategy_summary",
        "/course_intents",
        "/course_intents/*",
        "/course_intents/*/intent_id",
        "/course_intents/*/priority",
        "/course_intents/*/goal",
        "/course_intents/*/match_terms",
        "/course_intents/*/match_terms/*",
        "/course_intents/*/rationale",
        "/course_intents/*/evidence_refs",
        "/course_intents/*/evidence_refs/*",
        "/course_preferences",
        "/course_preferences/*",
        "/course_preferences/*/catalog_ref",
        "/course_preferences/*/priority",
        "/course_preferences/*/utility_score",
        "/course_preferences/*/confidence",
        "/course_preferences/*/reasons",
        "/course_preferences/*/reasons/*",
        "/course_preferences/*/reasons/*/type",
        "/course_preferences/*/reasons/*/message",
        "/course_preferences/*/reasons/*/evidence_refs",
        "/course_preferences/*/reasons/*/evidence_refs/*",
        "/intent",
        "/advice",
    }
)


class _AdapterFailure(Exception):
    """Internal fixed-code failure that never retains provider text."""

    def __init__(
        self,
        reason_code: str,
        *,
        retryable: bool = False,
        detail_code: Any = None,
        failure_path: Any = None,
    ) -> None:
        safe_code = (
            reason_code
            if reason_code in _INTERNAL_FAILURE_CODES
            else "provider_error"
        )
        super().__init__(safe_code)
        self.reason_code = safe_code
        self.retryable = retryable
        self.detail_code = _safe_failure_detail_code(detail_code)
        self.failure_path = _safe_failure_path(failure_path)


class _RejectRedirectHandler(urllib_request.HTTPRedirectHandler):
    """Prevent urllib from turning one approved request into another request."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: Any,
        msg: Any,
        headers: Any,
        newurl: Any,
    ) -> None:
        return None


def run_intent_stage(
    mode: str,
    planner_input: Mapping[str, Any] | None = None,
    evidence_refs: Iterable[str] = (),
    *,
    model: str = DEFAULT_MODEL,
    offline_intent: Mapping[str, Any] | str | None = None,
    env: Mapping[str, str] | None = None,
    request_fn: Callable[..., Any] | Any | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run only intent extraction, issuing at most one request plus one retry."""
    normalized_mode = mode.strip().lower() if isinstance(mode, str) else ""
    if normalized_mode == "disabled":
        return {
            "intent": None,
            "run_report": _run_report("disabled", _safe_model_alias(model)),
        }
    if normalized_mode not in _SUPPORTED_MODES:
        return _intent_fallback("contract_rejected", model)
    if model not in ALLOWED_MODELS:
        return _intent_fallback("contract_rejected", model)

    try:
        planning_slice = build_planning_slice(planner_input)
        normalized_evidence_refs = _normalize_evidence_refs(evidence_refs)
        stage_one_messages = build_stage_one_messages(
            planning_slice,
            normalized_evidence_refs,
        )
    except Exception:
        return _intent_fallback("contract_rejected", model)

    if normalized_mode == "mock":
        try:
            intent = validate_intent_output(
                _insufficient_intent("Deterministic mock intent."),
                normalized_evidence_refs,
            )
        except LLMContractError:
            return _intent_fallback("contract_rejected", model)
        return {
            "intent": intent,
            "run_report": _run_report(
                "completed",
                model,
                call_count=1,
            ),
        }
    if normalized_mode in _OFFLINE_MODES:
        try:
            if offline_intent is None:
                intent = validate_intent_output(
                    _insufficient_intent(
                        "No local intent was supplied; evidence is insufficient."
                    ),
                    normalized_evidence_refs,
                )
            elif isinstance(offline_intent, str):
                intent = parse_and_validate_intent_response(
                    offline_intent,
                    normalized_evidence_refs,
                )
            else:
                intent = validate_intent_output(
                    offline_intent,
                    normalized_evidence_refs,
                )
        except LLMContractError:
            return _intent_fallback("contract_rejected", model)
        return {
            "intent": intent,
            "run_report": _run_report("completed", model),
        }

    try:
        endpoint, api_key = _provider_configuration(env)
    except Exception:
        return _intent_fallback("missing_configuration", model)

    counters = {"calls": 0, "retries": 0, "tokens": 0, "tokens_known": True}
    started_at = _read_clock(clock)
    try:
        raw_intent = _call_stage(
            endpoint,
            api_key,
            model,
            stage_one_messages,
            request_fn=request_fn,
            sleeper=sleeper,
            counters=counters,
        )
        intent = parse_and_validate_intent_response(
            raw_intent,
            normalized_evidence_refs,
        )
    except LLMContractError as exc:
        return _intent_fallback(
            _contract_failure_code(exc),
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
            failure_detail_code=getattr(exc, "detail_code", None),
            failure_path=getattr(exc, "failure_path", None),
        )
    except _AdapterFailure as exc:
        return _intent_fallback(
            _transport_failure_code(exc),
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
            failure_detail_code=exc.detail_code,
            failure_path=exc.failure_path,
        )
    except Exception:
        return _intent_fallback(
            "provider_failure",
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
        )
    return {
        "intent": intent,
        "run_report": _run_report(
            "completed",
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
        ),
    }


def run_advice_stage(
    mode: str,
    planner_input: Mapping[str, Any] | None,
    intent: Mapping[str, Any],
    candidates: Any,
    evidence_refs: Iterable[str] = (),
    *,
    model: str = DEFAULT_MODEL,
    offline_advice: Mapping[str, Any] | str | None = None,
    env: Mapping[str, str] | None = None,
    request_fn: Callable[..., Any] | Any | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run only candidate review, issuing at most one request plus one retry."""
    normalized_mode = mode.strip().lower() if isinstance(mode, str) else ""
    if normalized_mode == "disabled":
        return {
            "advice": None,
            "run_report": _run_report("disabled", _safe_model_alias(model)),
        }
    if normalized_mode not in _SUPPORTED_MODES or model not in ALLOWED_MODELS:
        return _advice_fallback("contract_rejected", model)

    try:
        planning_slice = build_planning_slice(planner_input)
        normalized_evidence_refs = _normalize_evidence_refs(evidence_refs)
        candidates = _materialize_candidate_input(candidates)
        candidate_groups = validate_candidate_groups(
            intent,
            candidates,
            normalized_evidence_refs,
        )
        allowed_catalog_refs = _group_catalog_refs(candidate_groups)
        stage_two_messages = build_stage_two_messages(
            planning_slice,
            intent,
            candidates,
            normalized_evidence_refs,
        )
    except Exception:
        return _advice_fallback("contract_rejected", model)

    if normalized_mode == "mock":
        try:
            advice = validate_advice_output(
                _insufficient_advice("Deterministic mock advice."),
                allowed_catalog_refs,
                normalized_evidence_refs,
            )
        except LLMContractError:
            return _advice_fallback("contract_rejected", model)
        return {
            "advice": advice,
            "run_report": _run_report(
                "completed",
                model,
                call_count=1,
            ),
        }
    if normalized_mode in _OFFLINE_MODES:
        try:
            if offline_advice is None:
                advice = validate_advice_output(
                    _insufficient_advice(
                        "No local advice was supplied; evidence is insufficient."
                    ),
                    allowed_catalog_refs,
                    normalized_evidence_refs,
                )
            elif isinstance(offline_advice, str):
                advice = parse_and_validate_advice_response(
                    offline_advice,
                    allowed_catalog_refs,
                    normalized_evidence_refs,
                )
            else:
                advice = validate_advice_output(
                    offline_advice,
                    allowed_catalog_refs,
                    normalized_evidence_refs,
                )
        except LLMContractError:
            return _advice_fallback("contract_rejected", model)
        return {
            "advice": advice,
            "run_report": _run_report("completed", model),
        }

    try:
        endpoint, api_key = _provider_configuration(env)
    except Exception:
        return _advice_fallback("missing_configuration", model)

    counters = {"calls": 0, "retries": 0, "tokens": 0, "tokens_known": True}
    started_at = _read_clock(clock)
    try:
        raw_advice = _call_stage(
            endpoint,
            api_key,
            model,
            stage_two_messages,
            request_fn=request_fn,
            sleeper=sleeper,
            counters=counters,
        )
        advice = parse_and_validate_advice_response(
            raw_advice,
            allowed_catalog_refs,
            normalized_evidence_refs,
        )
    except LLMContractError as exc:
        return _advice_fallback(
            _contract_failure_code(exc),
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
            failure_detail_code=getattr(exc, "detail_code", None),
            failure_path=getattr(exc, "failure_path", None),
        )
    except _AdapterFailure as exc:
        return _advice_fallback(
            _transport_failure_code(exc),
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
            failure_detail_code=exc.detail_code,
            failure_path=exc.failure_path,
        )
    except Exception:
        return _advice_fallback(
            "provider_failure",
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
        )
    return {
        "advice": advice,
        "run_report": _run_report(
            "completed",
            model,
            call_count=counters["calls"],
            retry_count=counters["retries"],
            token_bucket=_counter_token_bucket(counters),
            latency_bucket=_latency_bucket(started_at, _read_clock(clock)),
        ),
    }


def run_llm_advice(
    mode: str,
    planner_input: Mapping[str, Any] | None = None,
    candidates: Any = (),
    evidence_refs: Iterable[str] = (),
    *,
    offline_intent: Mapping[str, Any] | str | None = None,
    offline_advice: Mapping[str, Any] | str | None = None,
    offline_bundle: Mapping[str, Any] | str | None = None,
    model: str = DEFAULT_MODEL,
    env: Mapping[str, str] | None = None,
    request_fn: Callable[..., Any] | Any | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Compatibility wrapper around the separately callable two stages."""
    normalized_mode = mode.strip().lower() if isinstance(mode, str) else ""
    if normalized_mode == "disabled":
        return _disabled_result(model)

    try:
        candidates = _materialize_candidate_input(candidates)
        boundary_evidence_refs = _normalize_evidence_refs(evidence_refs)
        validate_candidate_groups(
            _candidate_boundary_intent(candidates),
            candidates,
            boundary_evidence_refs,
        )
        evidence_refs = boundary_evidence_refs
    except Exception:
        return _fallback_result("contract_rejected", model)

    if offline_bundle is not None:
        try:
            raw_bundle = (
                parse_json_object(offline_bundle)
                if isinstance(offline_bundle, str)
                else offline_bundle
            )
            if not isinstance(raw_bundle, Mapping):
                raise LLMContractError("schema_invalid")
            normalized_evidence_refs = _normalize_evidence_refs(evidence_refs)
            candidate_groups = validate_candidate_groups(
                raw_bundle.get("intent"),
                candidates,
                normalized_evidence_refs,
            )
            validated_bundle = validate_offline_bundle(
                raw_bundle,
                _group_catalog_refs(candidate_groups),
                normalized_evidence_refs,
            )
            offline_intent = validated_bundle["intent"]
            offline_advice = validated_bundle["advice"]
            normalized_mode = "offline"
        except Exception:
            return _fallback_result("contract_rejected", model)

    intent_result = run_intent_stage(
        normalized_mode,
        planner_input,
        evidence_refs,
        model=model,
        offline_intent=offline_intent,
        env=env,
        request_fn=request_fn,
        sleeper=sleeper,
        clock=clock,
    )
    intent_report = intent_result["run_report"]
    if intent_report["reason_code"] != "completed":
        return _fallback_result(
            intent_report["reason_code"],
            model,
            call_count=intent_report["call_count"],
            retry_count=intent_report["retry_count"],
            token_bucket=intent_report["token_bucket"],
            latency_bucket=intent_report["latency_bucket"],
            failure_detail_code=intent_report.get("failure_detail_code"),
            failure_path=intent_report.get("failure_path"),
        )

    advice_result = run_advice_stage(
        normalized_mode,
        planner_input,
        intent_result["intent"],
        candidates,
        evidence_refs,
        model=model,
        offline_advice=offline_advice,
        env=env,
        request_fn=request_fn,
        sleeper=sleeper,
        clock=clock,
    )
    advice_report = advice_result["run_report"]
    call_count = intent_report["call_count"] + advice_report["call_count"]
    retry_count = intent_report["retry_count"] + advice_report["retry_count"]
    token_bucket = _merge_token_buckets(
        intent_report["token_bucket"],
        advice_report["token_bucket"],
    )
    latency_bucket = _merge_latency_buckets(
        intent_report["latency_bucket"],
        advice_report["latency_bucket"],
    )
    if advice_report["reason_code"] != "completed":
        return _fallback_result(
            advice_report["reason_code"],
            model,
            call_count=call_count,
            retry_count=retry_count,
            token_bucket=token_bucket,
            latency_bucket=latency_bucket,
            failure_detail_code=advice_report.get("failure_detail_code"),
            failure_path=advice_report.get("failure_path"),
        )
    return {
        "intent": intent_result["intent"],
        "advice": advice_result["advice"],
        "run_report": _run_report(
            "completed",
            model,
            call_count=call_count,
            retry_count=retry_count,
            token_bucket=token_bucket,
            latency_bucket=latency_bucket,
        ),
    }


def run_deepseek_advice(
    mode: str,
    planner_input: Mapping[str, Any] | None = None,
    candidates: Iterable[Mapping[str, Any]] = (),
    evidence_refs: Iterable[str] = (),
    **kwargs: Any,
) -> dict[str, Any]:
    """Compatibility name for callers that prefer a provider-specific verb."""

    return run_llm_advice(
        mode,
        planner_input,
        candidates,
        evidence_refs,
        **kwargs,
    )


def _disabled_result(model: Any) -> dict[str, Any]:
    return {
        "intent": None,
        "advice": None,
        "run_report": _run_report("disabled", _safe_model_alias(model)),
    }


def _intent_fallback(
    reason_code: str,
    model: Any,
    *,
    call_count: int = 0,
    retry_count: int = 0,
    token_bucket: str = "not_applicable",
    latency_bucket: str = "not_applicable",
    failure_detail_code: Any = None,
    failure_path: Any = None,
) -> dict[str, Any]:
    intent = validate_intent_output(
        _insufficient_intent(
            "Intent advice is unavailable; deterministic fallback required."
        ),
        (),
    )
    return {
        "intent": intent,
        "run_report": _run_report(
            reason_code,
            _safe_model_alias(model),
            call_count=call_count,
            retry_count=retry_count,
            token_bucket=token_bucket,
            latency_bucket=latency_bucket,
            failure_detail_code=failure_detail_code,
            failure_path=failure_path,
        ),
    }


def _advice_fallback(
    reason_code: str,
    model: Any,
    *,
    call_count: int = 0,
    retry_count: int = 0,
    token_bucket: str = "not_applicable",
    latency_bucket: str = "not_applicable",
    failure_detail_code: Any = None,
    failure_path: Any = None,
) -> dict[str, Any]:
    advice = validate_advice_output(
        _insufficient_advice(
            "Course advice is unavailable; deterministic fallback required."
        ),
        (),
        (),
    )
    return {
        "advice": advice,
        "run_report": _run_report(
            reason_code,
            _safe_model_alias(model),
            call_count=call_count,
            retry_count=retry_count,
            token_bucket=token_bucket,
            latency_bucket=latency_bucket,
            failure_detail_code=failure_detail_code,
            failure_path=failure_path,
        ),
    }


def _fallback_result(
    reason_code: str,
    model: Any,
    *,
    call_count: int = 0,
    retry_count: int = 0,
    token_bucket: str = "not_applicable",
    latency_bucket: str = "not_applicable",
    failure_detail_code: Any = None,
    failure_path: Any = None,
) -> dict[str, Any]:
    intent = _insufficient_intent(
        "Model advice is unavailable; use deterministic planning evidence."
    )
    advice = _insufficient_advice(
        "Insufficient model evidence; deterministic planner fallback required."
    )
    # These fixed payloads intentionally contain no evidence references and
    # therefore can be validated without retaining rejected input or output.
    try:
        intent = validate_intent_output(intent, ())
        advice = validate_advice_output(advice, (), ())
    except Exception:
        # A sibling-contract integration mismatch must still fail closed and
        # must not expose the validating exception.
        intent = None
        advice = None
        reason_code = "contract_rejected"
    return {
        "intent": intent,
        "advice": advice,
        "run_report": _run_report(
            reason_code,
            _safe_model_alias(model),
            call_count=call_count,
            retry_count=retry_count,
            token_bucket=token_bucket,
            latency_bucket=latency_bucket,
            failure_detail_code=failure_detail_code,
            failure_path=failure_path,
        ),
    }


def _insufficient_intent(summary: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "status": "insufficient_evidence",
        "strategy_summary": summary,
        "course_intents": [],
    }


def _insufficient_advice(summary: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "status": "insufficient_evidence",
        "strategy_summary": summary,
        "course_preferences": [],
    }


def _normalize_evidence_refs(evidence_refs: Iterable[str]) -> tuple[str, ...]:
    if isinstance(evidence_refs, (str, bytes)):
        raise TypeError("evidence refs must be an iterable of strings")
    normalized: set[str] = set()
    for value in evidence_refs:
        if not isinstance(value, str) or not value:
            raise TypeError("evidence refs must be non-empty strings")
        normalized.add(value)
    return tuple(sorted(normalized))


def _group_catalog_refs(
    candidate_groups: Iterable[Mapping[str, Any]],
) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                candidate["catalog_ref"]
                for group in candidate_groups
                for candidate in group["candidates"]
            }
        )
    )


def _materialize_candidate_input(candidates: Any) -> Any:
    if isinstance(candidates, Mapping):
        if "intents" in candidates:
            materialized = dict(candidates)
            materialized["intents"] = _materialize_group_sequence(
                candidates["intents"]
            )
            return materialized
        return {
            intent_id: list(group_candidates)
            for intent_id, group_candidates in candidates.items()
        }
    if isinstance(candidates, (str, bytes)) or not isinstance(
        candidates,
        Iterable,
    ):
        raise TypeError("candidate input must be iterable")
    return _materialize_group_sequence(candidates)


def _materialize_group_sequence(values: Any) -> list[Any]:
    if isinstance(values, (str, bytes, Mapping)) or not isinstance(
        values,
        Iterable,
    ):
        raise TypeError("candidate groups must be iterable")
    materialized: list[Any] = []
    for value in values:
        if isinstance(value, Mapping) and "candidates" in value:
            group = dict(value)
            group["candidates"] = list(value["candidates"])
            materialized.append(group)
        else:
            materialized.append(value)
    return materialized


def _candidate_boundary_intent(candidates: Any) -> dict[str, Any]:
    if isinstance(candidates, Mapping):
        if "intents" in candidates:
            groups = candidates["intents"]
            intent_ids = [
                group.get("intent_id")
                for group in groups
                if isinstance(group, Mapping)
            ]
        else:
            intent_ids = list(candidates)
    else:
        grouped = bool(candidates) and all(
            isinstance(item, Mapping) and "candidates" in item
            for item in candidates
        )
        intent_ids = (
            [item.get("intent_id") for item in candidates]
            if grouped
            else ["candidate-boundary"]
        )
    course_intents = [
        {
            "intent_id": intent_id,
            "priority": "low",
            "goal": "",
            "match_terms": [],
            "rationale": "",
            "evidence_refs": [],
        }
        for intent_id in intent_ids
    ]
    return {
        "schema_version": "1.0",
        "status": "advised" if course_intents else "insufficient_evidence",
        "strategy_summary": "Candidate boundary validation.",
        "course_intents": course_intents,
    }


def _provider_configuration(
    env: Mapping[str, str] | None,
) -> tuple[str, str]:
    env_values = os.environ if env is None else env
    base_url = env_values.get(BASE_URL_ENV, "")
    api_key = env_values.get(API_KEY_ENV, "")
    endpoint = _validated_endpoint(base_url)
    _validate_api_key(api_key)
    return endpoint, api_key


def _validated_endpoint(base_url: Any) -> str:
    if type(base_url) is not str or base_url != OFFICIAL_BASE_URL:
        raise ValueError("base URL must be the official origin")
    return OFFICIAL_ENDPOINT


def _validate_api_key(api_key: Any) -> None:
    if not isinstance(api_key, str) or not api_key:
        raise ValueError("API key is required")
    if any(character.isspace() or ord(character) < 32 for character in api_key):
        raise ValueError("API key is malformed")


def _call_stage(
    endpoint: str,
    api_key: str,
    model: str,
    messages: Any,
    *,
    request_fn: Callable[..., Any] | Any | None,
    sleeper: Callable[[float], None],
    counters: dict[str, Any],
) -> str:
    retries_used = 0
    while True:
        counters["calls"] += 1
        try:
            content, completion_tokens = _request_json_object(
                endpoint,
                api_key,
                model,
                messages,
                request_fn=request_fn,
            )
            if completion_tokens is None:
                counters["tokens_known"] = False
            else:
                counters["tokens"] += completion_tokens
            return content
        except _AdapterFailure as exc:
            if not exc.retryable or retries_used >= MAX_RETRIES_PER_STAGE:
                raise
            retries_used += 1
            try:
                sleeper(RETRY_BACKOFF_SECONDS)
            except Exception:
                raise _AdapterFailure("provider_error") from None
            counters["retries"] += 1


def _request_json_object(
    endpoint: str,
    api_key: str,
    model: str,
    messages: Any,
    *,
    request_fn: Callable[..., Any] | Any | None,
) -> tuple[str, int | None]:
    if endpoint != OFFICIAL_ENDPOINT:
        raise _AdapterFailure("provider_error")
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": MAX_OUTPUT_TOKENS,
    }
    body = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    request = urllib_request.Request(
        endpoint,
        data=body,
        headers={
            "Accept": "application/json",
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    requester = _default_requester() if request_fn is None else request_fn
    try:
        if hasattr(requester, "open"):
            response = requester.open(request, timeout=TIMEOUT_SECONDS)
        else:
            response = requester(request, timeout=TIMEOUT_SECONDS)
    except urllib_error.HTTPError as exc:
        status = exc.code
        try:
            exc.close()
        except Exception:
            pass
        raise _http_failure(status) from None
    except (TimeoutError, socket.timeout):
        raise _AdapterFailure("timeout") from None
    except urllib_error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise _AdapterFailure("timeout") from None
        raise _AdapterFailure("provider_error") from None
    except OSError:
        raise _AdapterFailure("provider_error") from None
    except Exception:
        raise _AdapterFailure("provider_error") from None

    try:
        response_url = getattr(response, "geturl", None)
        if response_url is not None:
            if not callable(response_url) or response_url() != endpoint:
                raise _AdapterFailure("provider_error")
        status = getattr(response, "status", None)
        if status is None:
            status = getattr(response, "code", 200)
        if not isinstance(status, int):
            raise _AdapterFailure("invalid_json")
        if not 200 <= status < 300:
            raise _http_failure(status)
        raw_body = response.read(MAX_RESPONSE_BYTES + 1)
    except _AdapterFailure:
        raise
    except (TimeoutError, socket.timeout):
        raise _AdapterFailure("timeout") from None
    except Exception:
        raise _AdapterFailure("provider_error") from None
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    if not isinstance(raw_body, bytes):
        raise _AdapterFailure("invalid_json")
    if len(raw_body) > MAX_RESPONSE_BYTES:
        raise _AdapterFailure("schema_rejected")
    try:
        envelope = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _AdapterFailure("invalid_json") from None
    if not isinstance(envelope, Mapping):
        raise _AdapterFailure("invalid_json")
    choices = envelope.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise _AdapterFailure("invalid_json")
    choice = choices[0]
    if not isinstance(choice, Mapping):
        raise _AdapterFailure("invalid_json")
    finish_reason = choice.get("finish_reason")
    if finish_reason != "stop":
        if finish_reason == "length":
            raise _AdapterFailure(
                "schema_rejected",
                detail_code="truncated_output",
            )
        raise _AdapterFailure(
            "provider_error",
            detail_code="unexpected_finish_reason",
        )
    message = choice.get("message")
    if not isinstance(message, Mapping):
        raise _AdapterFailure("invalid_json")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise _AdapterFailure("invalid_json")
    completion_tokens = _completion_tokens(envelope.get("usage"))
    return content, completion_tokens


def _default_requester() -> Any:
    return urllib_request.build_opener(
        urllib_request.ProxyHandler({}),
        _RejectRedirectHandler(),
    )


def _completion_tokens(usage: Any) -> int | None:
    if not isinstance(usage, Mapping):
        return None
    value = usage.get("completion_tokens")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _http_failure(status: Any) -> _AdapterFailure:
    if status == 401:
        return _AdapterFailure("authentication_failed")
    if status == 402:
        return _AdapterFailure("payment_or_quota_exceeded")
    if status == 429:
        return _AdapterFailure("provider_rate_limited", retryable=True)
    if status in {500, 503}:
        return _AdapterFailure("provider_server_error", retryable=True)
    if status in {400, 422}:
        return _AdapterFailure("provider_client_error")
    return _AdapterFailure("provider_error")


def _transport_failure_code(exc: _AdapterFailure) -> str:
    reason_code = _canonical_reason_code(exc.reason_code)
    return reason_code if reason_code in _SAFE_REASON_CODES else "provider_failure"


def _contract_failure_code(exc: LLMContractError) -> str:
    reason_code = getattr(exc, "reason_code", "")
    if reason_code in _INVALID_JSON_CONTRACT_CODES:
        return "invalid_json"
    if reason_code in _UNSAFE_OUTPUT_CONTRACT_CODES:
        return "unsafe_output"
    if reason_code == "unknown_evidence":
        return "evidence_rejected"
    return "schema_rejected"


def _safe_model_alias(model: Any) -> str:
    return model if model in ALLOWED_MODELS else "unavailable"


def _canonical_reason_code(value: Any) -> str:
    if not isinstance(value, str):
        return "contract_rejected"
    normalized = value.strip().casefold()
    normalized = _REASON_CODE_ALIASES.get(normalized, normalized)
    return (
        normalized
        if normalized in _SAFE_REASON_CODES
        else "contract_rejected"
    )


def _run_report(
    reason_code: str,
    model: str,
    *,
    call_count: int = 0,
    retry_count: int = 0,
    token_bucket: str = "not_applicable",
    latency_bucket: str = "not_applicable",
    failure_detail_code: Any = None,
    failure_path: Any = None,
) -> dict[str, Any]:
    safe_reason = _canonical_reason_code(reason_code)
    return {
        "reason_code": safe_reason,
        "provider_alias": PROVIDER_ALIAS,
        "model_alias": _safe_model_alias(model),
        "call_count": max(0, int(call_count)),
        "retry_count": max(0, int(retry_count)),
        "token_bucket": token_bucket,
        "latency_bucket": latency_bucket,
        "failure_detail_code": _safe_failure_detail_code(failure_detail_code),
        "failure_path": _safe_failure_path(failure_path),
    }


def _safe_failure_detail_code(value: Any) -> str | None:
    return value if value in _SAFE_FAILURE_DETAIL_CODES else None


def _safe_failure_path(value: Any) -> str | None:
    return value if value in _SAFE_FAILURE_PATHS else None


def _token_bucket(tokens: int | None) -> str:
    if tokens is None:
        return "unknown"
    if tokens == 0:
        return "0"
    if tokens <= 250:
        return "1-250"
    if tokens <= 750:
        return "251-750"
    if tokens <= 1500:
        return "751-1500"
    if tokens <= 3000:
        return "1501-3000"
    return "over-3000"


def _counter_token_bucket(counters: Mapping[str, Any]) -> str:
    return _token_bucket(
        counters["tokens"] if counters["tokens_known"] else None
    )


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
    return _token_bucket(lower_bounds[first] + lower_bounds[second])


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


def _read_clock(clock: Callable[[], float]) -> float | None:
    try:
        value = clock()
    except Exception:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _latency_bucket(started_at: float | None, ended_at: float | None) -> str:
    if started_at is None or ended_at is None or ended_at < started_at:
        return "unknown"
    elapsed = ended_at - started_at
    if elapsed < 1:
        return "under-1s"
    if elapsed < 5:
        return "1-5s"
    if elapsed < 30:
        return "5-30s"
    if elapsed <= 90:
        return "30-90s"
    return "over-90s"

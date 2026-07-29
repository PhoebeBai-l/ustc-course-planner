#!/usr/bin/env python3
"""Secret-free acceptance checks for one anonymous v0.5 live smoke output.

The validator reads only the supplied output directory.  It never reads the
environment, provider configuration, desktop state, or credential stores.
It emits exactly one compact JSON ResultEvent.
"""

from __future__ import annotations

import hashlib
import html.parser
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import planner_core
import schedule_solver


LLM_ARTIFACTS = (
    "catalog-digest.json",
    "llm-intent.json",
    "llm-match-report.json",
    "llm-advice.json",
    "llm-run-report.json",
)
SUPPORTING_JSON = (
    "normalized_with_paike.json",
    "recommendations.json",
    "degree_audit.json",
)
SUMMARY_HTML = "recommendation-summary.html"
VERSION_HTML_PATTERN = re.compile(r"^version-\d{3}\.html$")
ALLOWED_MODELS = {"deepseek-v4-flash", "deepseek-v4-pro"}
ALLOWED_TOKEN_BUCKETS = {
    "0",
    "1-250",
    "251-750",
    "751-1500",
    "1501-3000",
    "over-3000",
    "unknown",
}
ALLOWED_LATENCY_BUCKETS = {
    "under-1s",
    "1-5s",
    "5-30s",
    "30-90s",
    "over-90s",
    "unknown",
}
EXTERNAL_BLOCK_REASONS = {
    "authentication_failed",
    "missing_configuration",
    "payment_or_quota_exceeded",
    "provider_failure",
    "provider_rate_limited",
    "provider_server_error",
    "timeout",
}
EXTERNAL_REASON_ALIASES = {
    "provider_client_error": "provider_failure",
    "provider_error": "provider_failure",
    "rate_limited": "provider_rate_limited",
    "server_failure": "provider_server_error",
}
RESULT_SUMMARIES = {
    "success": "smoke_accepted",
    "code_blocked": "local_acceptance_rejected",
}
FAILURE_REASON_CODES = {
    "authentication_failed",
    "contract_rejected",
    "evidence_rejected",
    "insufficient_evidence",
    "invalid_json",
    "missing_configuration",
    "no_match",
    "payment_or_quota_exceeded",
    "provider_failure",
    "provider_rate_limited",
    "provider_server_error",
    "schema_rejected",
    "timeout",
    "unsafe_output",
    "v0_4_fallback",
}
FORBIDDEN_LLM_KEYS = {
    "name",
    "student_id",
    "raw_transcript",
    "source_file_paths",
    "complete_excel",
    "raw_provenance",
    "api_key",
    "authorization",
}
FORBIDDEN_SUPPORTING_KEYS = FORBIDDEN_LLM_KEYS - {"name"}
SECRET_LIKE_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|ds)-[a-z0-9_-]{12,}\b"),
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}\b"),
    re.compile(
        r"(?i)[\"'](?:api[_-]?key|x-api-key|authorization|proxy-authorization)"
        r"[\"']\s*:\s*[\"'][^\"']+"
    ),
    re.compile(r"\bDEEPSEEK_API_KEY\b"),
    re.compile(
        r"(?i)(?:[a-z]:\\(?:users|documents and settings)\\|"
        r"\\\\[^\\\s]+\\|file://|/(?:users|home)/[^/\s]+/)"
    ),
)
SECRET_CONTAINER_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "x-api-key",
        "authorization",
        "proxy-authorization",
    }
)
EXTERNAL_LINK_PATTERN = re.compile(r"(?i)\bhttps?://")
CATALOG_REF_PATTERN = re.compile(r"^CAT-[0-9a-f]{12}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
EPSILON = 1e-9


class AcceptanceError(ValueError):
    """One fixed, non-sensitive validation failure."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _PrimaryReasonParser(html.parser.HTMLParser):
    """Extract the primary reason-code list from one LLM advisory section."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.section_depth = 0
        self.article_depth = 0
        self.reason_list_depth = 0
        self.code_depth = 0
        self.code_buffer: list[str] = []
        self.reason_codes: list[str] = []
        self.states: list[str] = []
        self._primary_list_seen = False

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "section" and "llm-advisory" in classes:
            self.section_depth = 1
            self.states.append(attributes.get("data-llm-advisory-state") or "")
            return
        if not self.section_depth:
            return
        self.section_depth += 1
        if tag == "article":
            self.article_depth += 1
        if (
            tag == "ul"
            and "diagnostic-list" in classes
            and self.article_depth == 0
            and not self._primary_list_seen
        ):
            self._primary_list_seen = True
            self.reason_list_depth = self.section_depth
        if tag == "code" and self.reason_list_depth:
            self.code_depth = self.section_depth
            self.code_buffer = []

    def handle_endtag(self, tag: str) -> None:
        if not self.section_depth:
            return
        if tag == "code" and self.code_depth:
            value = "".join(self.code_buffer).strip()
            if value:
                self.reason_codes.append(value)
            self.code_depth = 0
            self.code_buffer = []
        if tag == "ul" and self.reason_list_depth == self.section_depth:
            self.reason_list_depth = 0
        if tag == "article" and self.article_depth:
            self.article_depth -= 1
        self.section_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.code_depth:
            self.code_buffer.append(data)


class _VersionLinkParser(html.parser.HTMLParser):
    """Collect only local version-detail links without retaining other text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.version_links: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        if VERSION_HTML_PATTERN.fullmatch(href):
            self.version_links.append(href)


class _CourseAdviceParser(html.parser.HTMLParser):
    """Extract value-free card structure while retaining rendered advice text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.article_depth = 0
        self.current_course_id: str | None = None
        self.li_depth = 0
        self.code_depth = 0
        self.code_buffer: list[str] = []
        self.text_buffer: list[str] = []
        self.current_codes: list[str] = []
        self.cards: dict[str, list[dict[str, Any]]] = {}

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "article" and "llm-course-advice" in classes:
            self.article_depth = 1
            self.current_course_id = attributes.get("data-course-id") or ""
            self.cards.setdefault(self.current_course_id, [])
            return
        if not self.article_depth:
            return
        self.article_depth += 1
        if tag == "li" and not self.li_depth:
            self.li_depth = self.article_depth
            self.text_buffer = []
            self.current_codes = []
        if tag == "code" and self.li_depth:
            self.code_depth = self.article_depth
            self.code_buffer = []

    def handle_endtag(self, tag: str) -> None:
        if not self.article_depth:
            return
        if tag == "code" and self.code_depth:
            value = "".join(self.code_buffer).strip()
            if value:
                self.current_codes.append(value)
            self.code_depth = 0
            self.code_buffer = []
        if tag == "li" and self.li_depth == self.article_depth:
            course_id = self.current_course_id or ""
            self.cards.setdefault(course_id, []).append(
                {
                    "codes": list(self.current_codes),
                    "text": " ".join("".join(self.text_buffer).split()),
                }
            )
            self.li_depth = 0
            self.text_buffer = []
            self.current_codes = []
        if tag == "article" and self.article_depth == 1:
            self.current_course_id = None
        self.article_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.li_depth:
            self.text_buffer.append(data)
        if self.code_depth:
            self.code_buffer.append(data)


def validate_output(output_dir: str | Path) -> dict[str, Any]:
    """Validate one successful anonymous provider smoke output."""
    root = Path(output_dir)
    checks = {
        "five_llm_artifacts": False,
        "supporting_artifacts": False,
        "artifact_contracts": False,
        "intent_recall_membership": False,
        "section_mapping": False,
        "first_version_advised_course": False,
        "solver_hard_constraints": False,
        "summary_detail_reason_consistency": False,
        "artifact_hashes_recorded": False,
        "no_secret_like_leak": False,
        "no_sensitive_field_leak": False,
        "no_external_link_leak": False,
    }
    failures: list[str] = []
    context: dict[str, Any] = {"root": root}

    _capture(
        checks,
        failures,
        "five_llm_artifacts",
        lambda: context.update(artifacts=_load_llm_artifacts(root)),
    )
    _capture(
        checks,
        failures,
        "supporting_artifacts",
        lambda: context.update(supporting=_load_supporting_outputs(root)),
    )
    _capture(
        checks,
        failures,
        "artifact_contracts",
        lambda: _validate_artifact_contracts(_required_context(context, "artifacts")),
    )
    _capture(
        checks,
        failures,
        "intent_recall_membership",
        lambda: _validate_intent_recall(_required_context(context, "artifacts")),
    )
    _capture(
        checks,
        failures,
        "section_mapping",
        lambda: context.update(
            expected_mapping=_validate_section_mapping(
                _required_context(context, "artifacts"),
                _required_context(context, "supporting"),
            ),
        ),
    )
    _capture(
        checks,
        failures,
        "first_version_advised_course",
        lambda: _validate_first_version(
            _required_context(context, "supporting"),
            _required_context(context, "expected_mapping"),
        ),
    )
    _capture(
        checks,
        failures,
        "solver_hard_constraints",
        lambda: _validate_hard_constraints(
            _required_context(context, "supporting")["normalized"],
            _required_context(context, "supporting")["recommendations"],
        ),
    )
    _capture(
        checks,
        failures,
        "summary_detail_reason_consistency",
        lambda: _validate_reason_consistency(
            root,
            _required_context(context, "artifacts")["llm-run-report.json"],
            _required_context(context, "supporting")["recommendations"],
        ),
    )

    artifact_hashes: dict[str, str] = {}

    def record_hashes() -> None:
        artifact_hashes.update(
            _artifact_hashes(
                root,
                _required_context(context, "supporting")["recommendations"],
            )
        )

    _capture(
        checks,
        failures,
        "artifact_hashes_recorded",
        record_hashes,
    )

    leak_scan = _scan_leaks(root)
    checks["no_secret_like_leak"] = not leak_scan["secret_like_text"]
    checks["no_external_link_leak"] = not leak_scan["external_link"]
    if not checks["no_secret_like_leak"]:
        failures.append("no_secret_like_leak:detected")
    if not checks["no_external_link_leak"]:
        failures.append("no_external_link_leak:detected")

    try:
        artifacts = _required_context(context, "artifacts")
        supporting = _required_context(context, "supporting")
        sensitive = any(
            _contains_forbidden_key(payload)
            for payload in artifacts.values()
        ) or any(
            _contains_forbidden_key(
                payload,
                forbidden_keys=FORBIDDEN_SUPPORTING_KEYS,
            )
            for payload in (
                supporting["normalized"],
                supporting["recommendations"],
                supporting["degree_audit"],
            )
        )
        leak_scan["forbidden_sensitive_field"] = sensitive
        checks["no_sensitive_field_leak"] = not sensitive
        if sensitive:
            failures.append("no_sensitive_field_leak:detected")
    except AcceptanceError:
        leak_scan["forbidden_sensitive_field"] = True
        failures.append("no_sensitive_field_leak:dependency_failed")

    accepted = all(checks.values())
    status = "success" if accepted else "code_blocked"
    return {
        "schema_version": "1.0",
        "event": "live_smoke_acceptance",
        "status": status,
        "summary_code": RESULT_SUMMARIES[status],
        "follow_up_required": not accepted,
        "checks": checks,
        "artifact_hashes": artifact_hashes,
        "leaks": leak_scan,
        "failures": sorted(set(failures)),
    }


def external_blocked_result(reason: str) -> dict[str, Any]:
    """Build an explicit, fixed-code external failure event.

    Missing or invalid local output is never promoted to ``external_blocked``;
    callers must select this path and provide one frozen, non-sensitive reason.
    """
    normalized_reason = (
        EXTERNAL_REASON_ALIASES.get(reason.strip().casefold(), reason.strip().casefold())
        if isinstance(reason, str)
        else ""
    )
    if normalized_reason not in EXTERNAL_BLOCK_REASONS:
        return _code_blocked_result(
            "external_blocked:invalid_reason",
            summary_code="invalid_invocation",
        )
    return {
        "schema_version": "1.0",
        "event": "live_smoke_acceptance",
        "status": "external_blocked",
        "summary_code": normalized_reason,
        "follow_up_required": True,
        "checks": {},
        "artifact_hashes": {},
        "leaks": _empty_leaks(),
        "failures": [],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Emit exactly one ResultEvent and return zero only for acceptance."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) == 1:
        result = validate_output(arguments[0])
    elif len(arguments) == 2 and arguments[0] == "--external-blocked":
        result = external_blocked_result(arguments[1])
    else:
        result = _code_blocked_result(
            "usage:expected_output_or_external_reason",
            summary_code="invalid_invocation",
        )
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    if result["status"] == "success":
        return 0
    return 2 if result["status"] == "external_blocked" else 1


def _code_blocked_result(
    failure: str,
    *,
    summary_code: str = "local_acceptance_rejected",
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "event": "live_smoke_acceptance",
        "status": "code_blocked",
        "summary_code": summary_code,
        "follow_up_required": True,
        "checks": {},
        "artifact_hashes": {},
        "leaks": _empty_leaks(),
        "failures": [failure],
    }


def _empty_leaks() -> dict[str, bool]:
    return {
        "secret_like_text": False,
        "forbidden_sensitive_field": False,
        "external_link": False,
    }


def _capture(
    checks: dict[str, bool],
    failures: list[str],
    name: str,
    operation: Callable[[], None],
) -> None:
    try:
        operation()
    except AcceptanceError as exc:
        failures.append(f"{name}:{exc.code}")
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
        failures.append(f"{name}:invalid")
    else:
        checks[name] = True


def _required_context(context: Mapping[str, Any], key: str) -> Any:
    if key not in context:
        raise AcceptanceError("dependency_failed")
    return context[key]


def _load_llm_artifacts(root: Path) -> dict[str, Any]:
    _require(root.is_dir(), "output_directory_missing")
    artifacts: dict[str, Any] = {}
    for filename in LLM_ARTIFACTS:
        artifacts[filename] = _load_json(root / filename)
    _require(set(artifacts) == set(LLM_ARTIFACTS), "artifact_set_incomplete")
    return artifacts


def _load_supporting_outputs(root: Path) -> dict[str, Any]:
    normalized = _load_json(root / SUPPORTING_JSON[0])
    recommendations = _load_json(root / SUPPORTING_JSON[1])
    degree_audit = _load_json(root / SUPPORTING_JSON[2])
    _require(isinstance(normalized, dict), "normalized_not_object")
    _require(isinstance(recommendations, dict), "recommendations_not_object")
    _require(isinstance(degree_audit, dict), "degree_audit_not_object")
    expected_html = _expected_html_filenames(recommendations)
    _require((root / SUMMARY_HTML).is_file(), f"missing_{SUMMARY_HTML}")
    actual_version_html = sorted(
        path.name
        for path in root.iterdir()
        if path.is_file() and VERSION_HTML_PATTERN.fullmatch(path.name)
    )
    _require(
        actual_version_html == list(expected_html[1:]),
        "version_html_set_mismatch",
    )
    return {
        "normalized": normalized,
        "recommendations": recommendations,
        "degree_audit": degree_audit,
        "html_filenames": expected_html,
    }


def _expected_html_filenames(recommendations: Mapping[str, Any]) -> tuple[str, ...]:
    versions = _list(recommendations.get("versions"), "versions")
    _require(bool(versions), "no_versions")
    _require(len(versions) <= 999, "too_many_versions")
    return (
        SUMMARY_HTML,
        *(f"version-{index:03}.html" for index in range(1, len(versions) + 1)),
    )


def _load_json(path: Path) -> Any:
    _require(path.is_file(), f"missing_{path.name}")
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except UnicodeDecodeError as exc:
        raise AcceptanceError(f"invalid_utf8_{path.name}") from exc
    except json.JSONDecodeError as exc:
        raise AcceptanceError(f"invalid_json_{path.name}") from exc


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise AcceptanceError("duplicate_json_key")
        result[key] = value
    return result


def _validate_artifact_contracts(artifacts: Mapping[str, Any]) -> None:
    catalog = _object(artifacts["catalog-digest.json"], "catalog")
    courses = _list(catalog.get("courses"), "catalog_courses")
    _require(catalog.get("schema_version") == "1.0", "catalog_schema")
    _require(courses, "catalog_empty")
    catalog_refs: set[str] = set()
    section_ids: set[str] = set()
    for entry in courses:
        item = _object(entry, "catalog_entry")
        catalog_ref = _text(item.get("catalog_ref"), "catalog_ref")
        _require(bool(CATALOG_REF_PATTERN.fullmatch(catalog_ref)), "catalog_ref_format")
        _require(catalog_ref not in catalog_refs, "duplicate_catalog_ref")
        catalog_refs.add(catalog_ref)
        sections = _string_list(item.get("section_ids"), "section_ids")
        _require(bool(sections), "empty_section_ids")
        _require(not (section_ids & set(sections)), "duplicate_section_mapping")
        section_ids.update(sections)
    _require(catalog.get("course_count") == len(courses), "catalog_course_count")
    _require(catalog.get("section_count") == len(section_ids), "catalog_section_count")

    intent = _object(artifacts["llm-intent.json"], "intent")
    _require(intent.get("schema_version") == "1.0", "intent_schema")
    _require(intent.get("status") == "advised", "intent_not_advised")
    intents = _list(intent.get("course_intents"), "course_intents")
    _require(bool(intents), "intent_empty")
    intent_ids = [_text(item.get("intent_id"), "intent_id") for item in map(_object, intents)]
    _require(len(intent_ids) == len(set(intent_ids)), "duplicate_intent_id")

    match_report = _object(artifacts["llm-match-report.json"], "match_report")
    _require(match_report.get("schema_version") == "1.0", "match_schema")
    _require(match_report.get("status") in {"matched", "ambiguous"}, "match_status")
    _require(
        bool(_string_list(match_report.get("candidate_catalog_refs"), "candidate_refs")),
        "match_empty",
    )

    advice = _object(artifacts["llm-advice.json"], "advice")
    _require(advice.get("schema_version") == "1.0", "advice_schema")
    _require(advice.get("status") == "advised", "advice_not_advised")
    preferences = _list(advice.get("course_preferences"), "course_preferences")
    _require(bool(preferences), "advice_empty")
    advice_refs = [
        _text(_object(item, "preference").get("catalog_ref"), "advice_catalog_ref")
        for item in preferences
    ]
    _require(len(advice_refs) == len(set(advice_refs)), "duplicate_advice_ref")

    run_report = _object(artifacts["llm-run-report.json"], "run_report")
    _require(run_report.get("schema_version") == "1.0", "run_report_schema")
    _require(run_report.get("applied") is True, "run_not_applied")
    _require(run_report.get("status") == "completed", "run_status")
    _require(run_report.get("mode") == "deepseek", "run_mode")
    _require(run_report.get("provider") == "deepseek", "provider_alias")
    _require(run_report.get("model") in ALLOWED_MODELS, "model_alias")
    _require(run_report.get("ranking_policy") == "llm_advisory_v1", "ranking_policy")
    reasons = _string_list(run_report.get("reason_codes"), "reason_codes")
    _require(run_report.get("reason_code") == "completed", "completed_reason_code")
    _require(reasons == ["completed"], "completed_reason_codes")
    _require(not (set(reasons) & FAILURE_REASON_CODES), "failure_reason_present")
    _require(run_report.get("failure_stage") is None, "completed_failure_stage")
    _require(
        run_report.get("failure_detail_code") is None,
        "completed_failure_detail",
    )
    _require(run_report.get("failure_path") is None, "completed_failure_path")
    call_count = _nonnegative_int(run_report.get("call_count"), "call_count")
    retry_count = _nonnegative_int(run_report.get("retry_count"), "retry_count")
    _require(2 <= call_count <= 4, "call_count_range")
    _require(0 <= retry_count <= 2, "retry_count_range")
    _require(call_count == 2 + retry_count, "call_retry_relation")
    _require(
        run_report.get("token_bucket") in ALLOWED_TOKEN_BUCKETS,
        "token_bucket",
    )
    _require(
        run_report.get("latency_bucket") in ALLOWED_LATENCY_BUCKETS,
        "latency_bucket",
    )


def _validate_intent_recall(artifacts: Mapping[str, Any]) -> None:
    catalog = _object(artifacts["catalog-digest.json"], "catalog")
    intent = _object(artifacts["llm-intent.json"], "intent")
    report = _object(artifacts["llm-match-report.json"], "match_report")
    advice = _object(artifacts["llm-advice.json"], "advice")

    digest_refs = {
        _text(_object(item, "catalog_entry").get("catalog_ref"), "catalog_ref")
        for item in _list(catalog.get("courses"), "catalog_courses")
    }
    intent_ids = {
        _text(_object(item, "intent").get("intent_id"), "intent_id")
        for item in _list(intent.get("course_intents"), "course_intents")
    }
    candidate_refs = _string_list(
        report.get("candidate_catalog_refs"),
        "candidate_catalog_refs",
    )
    _require(len(candidate_refs) == len(set(candidate_refs)), "duplicate_candidate_ref")
    _require(set(candidate_refs) <= digest_refs, "global_recall_outside_digest")

    limits = _object(report.get("limits"), "recall_limits")
    max_per_intent = _nonnegative_int(
        limits.get("max_candidates_per_intent"),
        "max_candidates_per_intent",
    )
    max_unique = _nonnegative_int(
        limits.get("max_unique_candidates"),
        "max_unique_candidates",
    )
    _require(len(candidate_refs) <= max_unique, "global_recall_limit")

    reports = _list(report.get("intents"), "intent_reports")
    report_ids: list[str] = []
    recalled_union: set[str] = set()
    for raw in reports:
        item = _object(raw, "intent_report")
        intent_id = _text(item.get("intent_id"), "report_intent_id")
        report_ids.append(intent_id)
        candidates = _list(item.get("candidates"), "intent_candidates")
        _require(len(candidates) <= max_per_intent, "per_intent_recall_limit")
        refs = [
            _text(
                _object(candidate, "intent_candidate").get("catalog_ref"),
                "candidate_catalog_ref",
            )
            for candidate in candidates
        ]
        _require(len(refs) == len(set(refs)), "duplicate_intent_candidate")
        _require(set(refs) <= set(candidate_refs), "intent_recall_outside_global")
        recalled_union.update(refs)
    _require(set(report_ids) == intent_ids, "intent_report_membership")
    _require(len(report_ids) == len(set(report_ids)), "duplicate_intent_report")
    _require(recalled_union == set(candidate_refs), "global_recall_not_explained")

    advice_refs = {
        _text(_object(item, "preference").get("catalog_ref"), "advice_catalog_ref")
        for item in _list(advice.get("course_preferences"), "course_preferences")
    }
    _require(advice_refs <= set(candidate_refs), "advice_outside_recall")


def _validate_section_mapping(
    artifacts: Mapping[str, Any],
    supporting: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    catalog = _object(artifacts["catalog-digest.json"], "catalog")
    advice = _object(artifacts["llm-advice.json"], "advice")
    normalized = _object(supporting["normalized"], "normalized")
    recommendations = _object(supporting["recommendations"], "recommendations")
    advisory = _object(recommendations.get("llm_advisory"), "llm_advisory")

    _require(advisory.get("attempted") is True, "summary_not_attempted")
    _require(advisory.get("applied") is True, "summary_not_applied")
    _require(advisory.get("ranking_policy") == "llm_advisory_v1", "summary_ranking")

    entries_by_ref = {
        _text(_object(item, "catalog_entry").get("catalog_ref"), "catalog_ref"):
        _object(item, "catalog_entry")
        for item in _list(catalog.get("courses"), "catalog_courses")
    }
    candidate_ids = {
        _text(_object(item, "candidate").get("id"), "candidate_id")
        for item in _list(normalized.get("candidate_courses"), "candidate_courses")
    }
    expected: dict[str, dict[str, Any]] = {}
    for raw_preference in _list(advice.get("course_preferences"), "course_preferences"):
        preference = _object(raw_preference, "preference")
        catalog_ref = _text(preference.get("catalog_ref"), "advice_catalog_ref")
        _require(catalog_ref in entries_by_ref, "advice_ref_missing_from_digest")
        for section_id in _string_list(
            entries_by_ref[catalog_ref].get("section_ids"),
            "section_ids",
        ):
            _require(section_id in candidate_ids, "mapped_section_missing_from_input")
            _require(section_id not in expected, "section_mapped_twice")
            expected[section_id] = preference

    actual = _object(advisory.get("advice_by_course_id"), "advice_by_course_id")
    _require(actual == expected, "advice_section_mapping_mismatch")
    return expected


def _validate_first_version(
    supporting: Mapping[str, Any],
    expected_mapping: Mapping[str, Mapping[str, Any]],
) -> None:
    recommendations = _object(supporting["recommendations"], "recommendations")
    versions = _list(recommendations.get("versions"), "versions")
    _require(bool(versions), "no_first_version")
    first = _object(versions[0], "first_version")
    selected = set(_string_list(first.get("selected_course_ids"), "selected_course_ids"))
    positive = {
        course_id
        for course_id, preference in expected_mapping.items()
        if preference.get("priority") in {"must_consider", "prefer"}
    }
    advised = positive or set(expected_mapping)
    _require(bool(selected & advised), "first_version_has_no_advised_course")


def _validate_hard_constraints(
    normalized: Mapping[str, Any],
    recommendations: Mapping[str, Any],
) -> None:
    settings = _object(normalized.get("settings"), "settings")
    constraints = schedule_solver._merged_constraints(dict(normalized), dict(settings))
    existing = [
        planner_core.normalize_course_meetings(dict(_object(item, "existing_course")))
        for item in _list(normalized.get("existing_courses"), "existing_courses")
    ]
    candidates = [
        planner_core.normalize_course_meetings(dict(_object(item, "candidate_course")))
        for item in _list(normalized.get("candidate_courses"), "candidate_courses")
    ]
    candidates_by_id: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        course_id = _text(candidate.get("id"), "candidate_id")
        _require(course_id not in candidates_by_id, "duplicate_candidate_id")
        candidates_by_id[course_id] = candidate

    target, target_errors = schedule_solver._parse_target_credits(
        settings.get("target_credits")
    )
    _require(not target_errors, "invalid_target_credits")
    must_include = schedule_solver._string_set(constraints.get("must_include"))
    must_exclude = schedule_solver._string_set(constraints.get("must_exclude"))
    allowed_campuses = schedule_solver._string_set(
        constraints.get("allowed_campuses")
    )
    avoid_windows, ignored_windows = schedule_solver._valid_avoid_windows(
        constraints.get("avoid_time_windows")
    )
    _require(ignored_windows == 0, "invalid_avoid_window")

    allow_conflicts = settings.get("allow_conflicts", True) is not False
    declared_units = schedule_solver._nonnegative_number_or_none(
        constraints.get("max_conflict_units")
    )
    declared_overlap = schedule_solver._nonnegative_int_or_none(
        constraints.get("max_simultaneous_overlaps")
    )
    max_units = 0.0 if not allow_conflicts else declared_units
    max_overlap = 0 if not allow_conflicts else declared_overlap

    versions = _list(recommendations.get("versions"), "versions")
    _require(bool(versions), "no_versions")
    for raw_version in versions:
        version = _object(raw_version, "version")
        selected_ids = _string_list(
            version.get("selected_course_ids"),
            "selected_course_ids",
        )
        _require(len(selected_ids) == len(set(selected_ids)), "duplicate_selected_id")
        _require(set(selected_ids) <= set(candidates_by_id), "unknown_selected_id")
        selected = [candidates_by_id[course_id] for course_id in selected_ids]

        for left_index, left in enumerate(selected):
            _require(
                not any(
                    schedule_solver._same_section(left, right)
                    for right in selected[left_index + 1 :]
                ),
                "same_course_sections_selected",
            )
            _require(
                not any(
                    schedule_solver._same_section(left, fixed)
                    for fixed in existing
                ),
                "selected_section_duplicates_existing",
            )
        combined = existing + selected
        for token in must_include:
            _require(
                any(
                    schedule_solver._matches_constraint_identifier(course, token)
                    for course in combined
                ),
                "must_include_unsatisfied",
            )
        for token in must_exclude:
            _require(
                not any(
                    schedule_solver._matches_constraint_identifier(course, token)
                    for course in combined
                ),
                "must_exclude_violated",
            )
        if allowed_campuses:
            _require(
                all(
                    schedule_solver._course_allowed_on_campuses(
                        course,
                        allowed_campuses,
                    )
                    for course in selected
                ),
                "allowed_campuses_violated",
            )
        _require(
            not any(
                schedule_solver._course_hits_avoid_window(course, avoid_windows)
                for course in selected
            ),
            "avoid_time_window_violated",
        )
        _require(
            not schedule_solver._introduced_campus_hard_violations(
                existing,
                selected,
            ),
            "campus_hard_rule_violated",
        )

        total_credits = sum(
            planner_core._numeric(course.get("credits"))
            for course in combined
        )
        _require(
            target["min"] - EPSILON
            <= total_credits
            <= target["max"] + EPSILON,
            "target_credits_violated",
        )
        _require(
            _numbers_equal(version.get("total_credits"), total_credits),
            "reported_total_credits_mismatch",
        )

        conflicts = planner_core.introduced_conflicts(existing, selected)
        conflict_units = schedule_solver._conflict_units(conflicts)
        overlaps = schedule_solver._max_simultaneous_overlaps(existing, selected)
        if max_units is not None:
            _require(conflict_units <= max_units + EPSILON, "conflict_units_violated")
        if max_overlap is not None:
            _require(overlaps <= max_overlap, "simultaneous_overlap_violated")
        _require(
            _numbers_equal(version.get("conflict_units"), conflict_units),
            "reported_conflict_units_mismatch",
        )
        _require(
            version.get("max_simultaneous_overlaps") == overlaps,
            "reported_overlap_mismatch",
        )
        _require(version.get("campus_hard_violations") == [], "reported_campus_violation")

        summary = _object(version.get("constraints_summary"), "constraints_summary")
        satisfied = _object(summary.get("satisfied"), "satisfied_constraints")
        for key in (
            "target_credits",
            "must_include",
            "must_exclude",
            "allowed_campuses",
        ):
            _require(satisfied.get(key) is True, f"reported_{key}_not_satisfied")


def _validate_reason_consistency(
    root: Path,
    run_report: Mapping[str, Any],
    recommendations: Mapping[str, Any],
) -> None:
    reasons = _string_list(run_report.get("reason_codes"), "run_reason_codes")
    advisory = _object(recommendations.get("llm_advisory"), "llm_advisory")
    summary_reasons = _string_list(
        advisory.get("reason_codes"),
        "summary_reason_codes",
    )
    _require(summary_reasons == reasons, "json_reason_mismatch")
    expected_state = "applied" if run_report.get("applied") is True else "degraded"
    html_filenames = _expected_html_filenames(recommendations)
    summary_parser = _VersionLinkParser()
    summary_parser.feed((root / SUMMARY_HTML).read_text(encoding="utf-8"))
    summary_parser.close()
    _require(
        summary_parser.version_links == list(html_filenames[1:]),
        "summary_version_links_mismatch",
    )
    expected_mapping = _object(
        advisory.get("advice_by_course_id"),
        "advice_by_course_id",
    )
    versions = _list(recommendations.get("versions"), "versions")
    for index, filename in enumerate(html_filenames):
        parser = _PrimaryReasonParser()
        page_text = (root / filename).read_text(encoding="utf-8")
        parser.feed(page_text)
        parser.close()
        _require(parser.states == [expected_state], f"{filename}_state_mismatch")
        _require(parser.reason_codes == reasons, f"{filename}_reason_mismatch")
        card_parser = _CourseAdviceParser()
        card_parser.feed(page_text)
        card_parser.close()
        expected_course_ids = (
            set(expected_mapping)
            if index == 0
            else (
                set(
                    _string_list(
                        _object(versions[index - 1], "version").get(
                            "selected_course_ids"
                        ),
                        "selected_course_ids",
                    )
                )
                & set(expected_mapping)
            )
        )
        _require(
            set(card_parser.cards) == expected_course_ids,
            f"{filename}_advice_card_membership",
        )
        for course_id in sorted(expected_course_ids):
            _validate_rendered_course_advice(
                card_parser.cards[course_id],
                _object(expected_mapping[course_id], "mapped_advice"),
                filename,
            )


def _validate_rendered_course_advice(
    rendered_reasons: Sequence[Mapping[str, Any]],
    advice: Mapping[str, Any],
    filename: str,
) -> None:
    expected_reasons = _list(advice.get("reasons"), "advice_reasons")
    _require(
        len(rendered_reasons) == len(expected_reasons),
        f"{filename}_advice_reason_count",
    )
    for rendered, expected_raw in zip(rendered_reasons, expected_reasons):
        expected = _object(expected_raw, "advice_reason")
        reason_type = _text(expected.get("type"), "advice_reason_type")
        message = _text(expected.get("message"), "advice_reason_message")
        evidence_refs = _string_list(
            expected.get("evidence_refs"),
            "advice_evidence_refs",
        )
        rendered_codes = _string_list(
            rendered.get("codes"),
            "rendered_reason_codes",
        )
        rendered_text = _text(
            rendered.get("text"),
            "rendered_reason_text",
        )
        _require(
            rendered_codes == [reason_type, *evidence_refs],
            f"{filename}_advice_evidence_mismatch",
        )
        _require(
            " ".join(message.split()) in rendered_text,
            f"{filename}_advice_message_mismatch",
        )


def _artifact_hashes(
    root: Path,
    recommendations: Mapping[str, Any],
) -> dict[str, str]:
    filenames = (
        *LLM_ARTIFACTS,
        *SUPPORTING_JSON,
        *_expected_html_filenames(recommendations),
    )
    hashes = {
        filename: hashlib.sha256((root / filename).read_bytes()).hexdigest()
        for filename in filenames
        if (root / filename).is_file()
    }
    _require(set(hashes) == set(filenames), "hash_input_missing")
    _require(all(SHA256_PATTERN.fullmatch(value) for value in hashes.values()), "hash_format")
    return {filename: hashes[filename] for filename in filenames}


def _scan_leaks(root: Path) -> dict[str, bool]:
    secret_like = False
    external_link = False
    text_suffixes = {".json", ".html", ".txt", ".log", ".md", ".csv", ".tsv"}
    paths = (
        sorted(
            (
                path
                for path in root.rglob("*")
                if path.is_file() and path.suffix.casefold() in text_suffixes
            ),
            key=lambda path: path.as_posix(),
        )
        if root.is_dir()
        else []
    )
    for path in paths:
        if path.suffix.casefold() == ".json":
            try:
                payload = json.loads(
                    path.read_text(encoding="utf-8"),
                    object_pairs_hook=_reject_duplicate_keys,
                )
            except (
                UnicodeDecodeError,
                OSError,
                json.JSONDecodeError,
                AcceptanceError,
            ):
                # A malformed JSON file cannot be inspected safely. Fail
                # closed without scanning or retaining its raw contents.
                secret_like = True
                external_link = True
                continue
            secret_like = secret_like or _json_has_secret_container(payload)
            for text in _json_string_values(payload):
                text_secret, text_link = _scan_text_for_leaks(text)
                secret_like = secret_like or text_secret
                external_link = external_link or text_link
            continue

        text = path.read_text(encoding="utf-8", errors="replace")
        text_secret, text_link = _scan_text_for_leaks(text)
        secret_like = secret_like or text_secret
        external_link = external_link or text_link
    return {
        "secret_like_text": secret_like,
        "forbidden_sensitive_field": False,
        "external_link": external_link,
    }


def _scan_text_for_leaks(text: str) -> tuple[bool, bool]:
    return (
        any(pattern.search(text) is not None for pattern in SECRET_LIKE_PATTERNS),
        EXTERNAL_LINK_PATTERN.search(text) is not None,
    )


def _json_string_values(value: Any) -> Sequence[str]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, dict):
        return tuple(
            text
            for item in value.values()
            for text in _json_string_values(item)
        )
    if isinstance(value, list):
        return tuple(
            text
            for item in value
            for text in _json_string_values(item)
        )
    return ()


def _json_has_secret_container(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            (
                isinstance(key, str)
                and key.casefold() in SECRET_CONTAINER_KEYS
                and item not in (None, "")
            )
            or _json_has_secret_container(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_json_has_secret_container(item) for item in value)
    return False


def _contains_forbidden_key(
    value: Any,
    *,
    forbidden_keys: set[str] = FORBIDDEN_LLM_KEYS,
) -> bool:
    if isinstance(value, dict):
        return any(
            str(key).casefold() in forbidden_keys
            or _contains_forbidden_key(item, forbidden_keys=forbidden_keys)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(
            _contains_forbidden_key(item, forbidden_keys=forbidden_keys)
            for item in value
        )
    return False


def _object(value: Any, code: str = "not_object") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AcceptanceError(code)
    return value


def _list(value: Any, code: str) -> list[Any]:
    if not isinstance(value, list):
        raise AcceptanceError(code)
    return value


def _string_list(value: Any, code: str) -> list[str]:
    items = _list(value, code)
    if not all(isinstance(item, str) and item for item in items):
        raise AcceptanceError(code)
    return items


def _text(value: Any, code: str) -> str:
    if not isinstance(value, str) or not value:
        raise AcceptanceError(code)
    return value


def _nonnegative_int(value: Any, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AcceptanceError(code)
    return value


def _numbers_equal(left: Any, right: Any) -> bool:
    if (
        isinstance(left, bool)
        or not isinstance(left, (int, float))
        or isinstance(right, bool)
        or not isinstance(right, (int, float))
    ):
        return False
    return abs(float(left) - float(right)) <= EPSILON


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise AcceptanceError(code)


if __name__ == "__main__":
    raise SystemExit(main())

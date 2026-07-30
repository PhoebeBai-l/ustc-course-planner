"""Deterministic, secret-free reports for recommendation-quality evaluation.

This module consumes the stable evaluator result object.  It never invokes the
course-planning pipeline or a model and deliberately copies only allowlisted,
aggregate fields into its three output artifacts.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "1.0"
BLIND_SEED = 20260729

_SUCCESS_STATUSES = frozenset(
    {"completed", "success", "passed", "feasible", "infeasible"}
)
_EXPECTED_REJECTION_STATUS = "expected_rejection"
_EXTERNAL_REASON_CODES = frozenset(
    {
        "authentication_failed",
        "payment_or_quota_exceeded",
        "provider_rate_limited",
        "provider_server_error",
        "timeout",
        "provider_failure",
        "external_blocked",
    }
)
_FORBIDDEN_TEXT = re.compile(
    r"(?i)(?:https?://|DEEPSEEK_(?:API_KEY|BASE_URL)|APIkey\s*=|"
    r"(?:[A-Za-z]:\\|/(?:home|Users|tmp|var|etc)/))"
)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

BLIND_FIELDS = (
    "case_id",
    "split",
    "expected_feasibility",
    "A_schedule_course_codes",
    "B_schedule_course_codes",
    "reason_hidden_schedule_choice",
    "A_explanation_relevance",
    "A_explanation_specificity",
    "A_explanation_evidence",
    "A_explanation_actionability",
    "B_explanation_relevance",
    "B_explanation_specificity",
    "B_explanation_evidence",
    "B_explanation_actionability",
    "notes",
)


def generate_reports(results: Mapping[str, Any], out_dir: str | Path) -> dict[str, Path]:
    """Write the stable comparison summary and blind-review artifacts.

    ``evaluation-results.json`` remains owned by the evaluator.  This function
    returns the paths it wrote and never serializes arbitrary result fields.
    """

    normalized = _validate_results(results)
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)

    summary_path = output / "comparison-summary.md"
    blind_path = output / "blind-review.csv"
    key_path = output / "blind-key.json"

    mappings = {
        case["id"]: _blind_mapping(normalized["suite_id"], case["id"])
        for case in normalized["cases"]
    }
    summary_path.write_text(_render_summary(normalized), encoding="utf-8")
    _write_blind_review(normalized, mappings, blind_path)
    key_path.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "suite_id": normalized["suite_id"],
                "blind_seed": BLIND_SEED,
                "mappings": mappings,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "comparison_summary": summary_path,
        "blind_review": blind_path,
        "blind_key": key_path,
    }


def _validate_results(results: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(results, Mapping):
        raise TypeError("evaluation results must be an object")
    if results.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("evaluation results schema_version must be 1.0")
    required = {"suite_id", "mode", "repeats", "status", "cases", "aggregate"}
    missing = sorted(required - set(results))
    if missing:
        raise ValueError(f"evaluation results missing required field: {missing[0]}")
    if not isinstance(results["cases"], Sequence) or isinstance(
        results["cases"], (str, bytes)
    ):
        raise TypeError("evaluation results cases must be an array")
    if not isinstance(results["aggregate"], Mapping):
        raise TypeError("evaluation results aggregate must be an object")

    case_ids: set[str] = set()
    cases: list[dict[str, Any]] = []
    for index, case in enumerate(results["cases"]):
        if not isinstance(case, Mapping):
            raise TypeError(f"evaluation case {index} must be an object")
        required_case = {
            "id",
            "split",
            "expected_feasibility",
            "expected_llm_outcome",
            "baseline",
            "llm",
            "metrics",
            "failures",
        }
        missing_case = sorted(required_case - set(case))
        if missing_case:
            raise ValueError(
                f"evaluation case {index} missing required field: {missing_case[0]}"
            )
        case_id = _safe_output_text(case["id"], "case id")
        if not case_id:
            raise ValueError("evaluation case id must not be empty")
        if case_id in case_ids:
            raise ValueError(f"duplicate evaluation case id: {case_id}")
        case_ids.add(case_id)
        expected_llm_outcome = _safe_output_text(
            case["expected_llm_outcome"], "expected LLM outcome"
        )
        if expected_llm_outcome not in {"applied", "strict_no_match"}:
            raise ValueError(
                "expected LLM outcome must be applied or strict_no_match"
            )
        cases.append(
            {
                "id": case_id,
                "split": _safe_output_text(case["split"], "case split"),
                "expected_feasibility": _safe_output_text(
                    case["expected_feasibility"], "expected feasibility"
                ),
                "expected_llm_outcome": expected_llm_outcome,
                "baseline": _normalize_run_group(case["baseline"], "baseline"),
                "llm": _normalize_run_group(case["llm"], "llm"),
                "metrics": dict(case["metrics"])
                if isinstance(case["metrics"], Mapping)
                else {},
                "failures": _normalize_failures(case["failures"]),
            }
        )

    repeats = results["repeats"]
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 0:
        raise ValueError("evaluation results repeats must be a non-negative integer")
    return {
        "schema_version": SCHEMA_VERSION,
        "suite_id": _safe_output_text(results["suite_id"], "suite id"),
        "mode": _safe_output_text(results["mode"], "mode"),
        "repeats": repeats,
        "status": _safe_output_text(results["status"], "status"),
        "cases": cases,
        "aggregate": dict(results["aggregate"]),
        "blind_review_status": _blind_review_status(results),
    }


def _normalize_run_group(value: Any, label: str) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} result must be an object")
    runs = value.get("runs")
    if not isinstance(runs, Sequence) or isinstance(runs, (str, bytes)):
        raise TypeError(f"{label}.runs must be an array")
    normalized_runs = []
    for index, run in enumerate(runs):
        if not isinstance(run, Mapping):
            raise TypeError(f"{label}.runs[{index}] must be an object")
        codes = run.get("first_version_course_codes", [])
        if not isinstance(codes, Sequence) or isinstance(codes, (str, bytes)):
            raise TypeError(
                f"{label}.runs[{index}].first_version_course_codes must be an array"
            )
        normalized_runs.append(
            {
                "status": _safe_output_text(
                    run.get("status", ""), f"{label} run status"
                ),
                "exit_code": run.get("exit_code"),
                "first_version_course_codes": [
                    _safe_output_text(code, "course code") for code in codes
                ],
                "normalized_utility": _finite_number(
                    run.get("normalized_utility")
                ),
                "hard_checks": _normalize_hard_checks(run.get("hard_checks")),
                "evidence_valid": run.get("evidence_valid"),
            }
        )
    return {"runs": normalized_runs}


def _normalize_hard_checks(value: Any) -> list[bool]:
    if isinstance(value, Mapping):
        return [item is True for item in value.values()]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [item is True for item in value]
    if isinstance(value, bool):
        return [value]
    return []


def _normalize_failures(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    normalized = []
    for failure in value:
        if isinstance(failure, Mapping):
            category = _safe_output_text(
                failure.get(
                    "category",
                    failure.get("type", failure.get("failure_class", "")),
                ),
                "failure category",
            )
            reason = _safe_output_text(
                failure.get(
                    "reason_code",
                    failure.get("code", failure.get("failure_class", "")),
                ),
                "failure reason",
            )
        else:
            category = ""
            reason = _safe_output_text(failure, "failure reason")
        normalized.append({"category": category, "reason_code": reason})
    return normalized


def _blind_mapping(suite_id: str, case_id: str) -> dict[str, str]:
    material = f"{BLIND_SEED}\0{suite_id}\0{case_id}".encode("utf-8")
    baseline_is_a = hashlib.sha256(material).digest()[0] % 2 == 0
    if baseline_is_a:
        return {"A": "baseline", "B": "llm"}
    return {"A": "llm", "B": "baseline"}


def _write_blind_review(
    results: Mapping[str, Any],
    mappings: Mapping[str, Mapping[str, str]],
    path: Path,
) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=BLIND_FIELDS)
        writer.writeheader()
        for case in sorted(results["cases"], key=lambda item: item["id"]):
            schedules = {
                "baseline": _representative_codes(case["baseline"]["runs"]),
                "llm": _representative_codes(case["llm"]["runs"]),
            }
            mapping = mappings[case["id"]]
            row = {field: "" for field in BLIND_FIELDS}
            row.update(
                {
                    "case_id": case["id"],
                    "split": case["split"],
                    "expected_feasibility": case["expected_feasibility"],
                    "A_schedule_course_codes": _course_code_cell(
                        schedules[mapping["A"]]
                    ),
                    "B_schedule_course_codes": _course_code_cell(
                        schedules[mapping["B"]]
                    ),
                }
            )
            writer.writerow(row)


def _representative_codes(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    for run in runs:
        if _run_completed(run):
            return list(run["first_version_course_codes"])
    if runs:
        return list(runs[0]["first_version_course_codes"])
    return []


def _course_code_cell(codes: Sequence[str]) -> str:
    return json.dumps(list(codes), ensure_ascii=False, separators=(",", ":"))


def _render_summary(results: Mapping[str, Any]) -> str:
    cases = results["cases"]
    all_runs = [
        (mode, run)
        for case in cases
        for mode in ("baseline", "llm")
        for run in case[mode]["runs"]
    ]
    completed_runs = sum(_run_completed(run) for _, run in all_runs)
    expected_rejection_count = sum(
        run["status"].casefold() == _EXPECTED_REJECTION_STATUS
        for mode, run in all_runs
        if mode == "llm"
    )
    unexpected_run_failures = (
        len(all_runs) - completed_runs - expected_rejection_count
    )
    hard_values = [
        check
        for _, run in all_runs
        if _run_completed(run)
        for check in run["hard_checks"]
    ]
    evidence_values = [
        run["evidence_valid"]
        for mode, run in all_runs
        if mode == "llm"
        and _run_completed(run)
        and isinstance(run["evidence_valid"], bool)
    ]
    external_failures = [
        failure
        for case in cases
        for failure in case["failures"]
        if _is_external_failure(failure)
    ]

    baseline_values = [
        value
        for case in cases
        if (value := _case_metric(case, "baseline_normalized_utility")) is not None
    ]
    llm_values = [
        value
        for case in cases
        if (value := _case_metric(case, "llm_mean_normalized_utility")) is not None
    ]
    deltas = [
        value
        for case in cases
        if (value := _case_metric(case, "utility_delta")) is not None
    ]
    recalls = [
        value
        for case in cases
        if (value := _case_metric(case, "required_recall_rate")) is not None
    ]
    negative_rates = [
        value
        for case in cases
        if (value := _case_metric(case, "negative_selection_rate")) is not None
    ]
    stability = [
        value
        for case in cases
        if (value := _case_metric(case, "repeat_jaccard")) is not None
    ]
    top_agreement = [
        value
        for case in cases
        if (value := _case_metric(case, "top_course_agreement")) is not None
    ]
    evidence_quality = [
        value
        for case in cases
        if (value := _case_metric(case, "evidence_quality_rate")) is not None
    ]

    classification = _classification(cases, deltas, hard_values)
    lines = [
        "# Recommendation quality comparison",
        "",
        f"- Suite: `{_markdown_code(results['suite_id'])}`",
        f"- Run mode: `{_markdown_code(results['mode'])}`",
        f"- Repeats: {results['repeats']}",
        f"- Evaluation status: `{_markdown_code(results['status'])}`",
        "",
        "## Pipeline health",
        "",
        f"- Completed runs: {completed_runs}/{len(all_runs)}.",
        f"- Expected conservative rejections: {expected_rejection_count}.",
        f"- Unexpected run failures: {unexpected_run_failures}.",
        "- This section measures execution reliability, not recommendation quality.",
        "",
        "## Hard correctness",
        "",
        f"- Passed checks: {sum(hard_values)}/{len(hard_values)}."
        if hard_values
        else "- Passed checks: unavailable (0 recorded checks).",
        f"- Valid LLM evidence: {sum(evidence_values)}/{len(evidence_values)}."
        if evidence_values
        else "- Valid LLM evidence: unavailable (0 recorded runs).",
        "",
        "## Recommendation quality",
        "",
        f"- Mean baseline normalized utility: {_mean_with_n(baseline_values)}.",
        f"- Mean LLM normalized utility: {_mean_with_n(llm_values)}.",
        f"- Mean utility delta (LLM - baseline): {_mean_with_n(deltas, signed=True)}.",
        f"- Mean recall rate: {_mean_with_n(recalls)}.",
        f"- Mean negative-selection rate: {_mean_with_n(negative_rates)}.",
        f"- Mean evidence-quality rate: {_mean_with_n(evidence_quality)}.",
        f"- Frozen interpretation: **{classification}**.",
        "- This is an anonymous synthetic comparison and is not proof of real-student effectiveness.",
        "",
        "## Stability",
        "",
        f"- Mean first-version Jaccard similarity: {_mean_with_n(stability)}.",
        f"- Mean top-priority agreement: {_mean_with_n(top_agreement)}.",
        "",
        "## External failures",
        "",
        f"- External failures: {len(external_failures)}.",
    ]
    if external_failures:
        counts: dict[str, int] = {}
        for failure in external_failures:
            reason = failure["reason_code"] or "external_failure"
            counts[reason] = counts.get(reason, 0) + 1
        for reason in sorted(counts):
            lines.append(f"- `{_markdown_code(reason)}`: {counts[reason]}.")
    else:
        lines.append("- None recorded.")

    lines.extend(
        [
            "",
            "## Scenario comparison",
            "",
            "| Scenario | Split | Expected feasibility | Expected LLM outcome | Baseline utility | LLM utility | Delta | Failures |",
            "|---|---|---|---|---:|---:|---:|---:|",
        ]
    )
    for case in sorted(cases, key=lambda item: item["id"]):
        baseline = _case_metric(case, "baseline_normalized_utility")
        llm = _case_metric(case, "llm_mean_normalized_utility")
        delta = _case_metric(case, "utility_delta")
        lines.append(
            "| "
            + " | ".join(
                [
                    _markdown_cell(case["id"]),
                    _markdown_cell(case["split"]),
                    _markdown_cell(case["expected_feasibility"]),
                    _markdown_cell(case["expected_llm_outcome"]),
                    _format_number(baseline),
                    _format_number(llm),
                    _format_number(delta, signed=True),
                    str(len(case["failures"])),
                ]
            )
            + " |"
        )

    lines.extend(
        [
            "",
            "## Blind review",
            "",
            f"- Status: **{results['blind_review_status']}**.",
            "- `blind-review.csv` contains no mode labels; keep `blind-key.json` separate until scoring is complete.",
            "- Review schedule choice before revealing explanations, then score relevance, specificity, evidence, and actionability from 0 to 2.",
            "",
        ]
    )
    return "\n".join(lines)


def _run_completed(run: Mapping[str, Any]) -> bool:
    status = str(run.get("status", "")).casefold()
    if status:
        return status in _SUCCESS_STATUSES
    return run.get("exit_code") == 0


def _case_metric(case: Mapping[str, Any], name: str) -> float | None:
    metrics = case["metrics"]
    aliases = {
        "baseline_normalized_utility": (
            "baseline_normalized_utility",
            "baseline_utility",
        ),
        "llm_mean_normalized_utility": (
            "llm_mean_normalized_utility",
            "llm_normalized_utility",
            "llm_utility",
        ),
        "utility_delta": ("utility_delta", "normalized_utility_delta"),
        "required_recall_rate": (
            "required_recall_rate",
            "recall_rate",
            "high_relevance_recall",
        ),
        "negative_selection_rate": (
            "negative_selection_rate",
            "negative_course_selection_rate",
        ),
        "evidence_quality_rate": (
            "evidence_quality_rate",
            "evidence_quality",
            "evidence_valid_rate",
        ),
        "repeat_jaccard": (
            "repeat_jaccard",
            "stability_jaccard",
            "first_version_jaccard",
        ),
        "top_course_agreement": (
            "top_course_agreement",
            "top_priority_agreement",
        ),
    }
    for key in aliases.get(name, (name,)):
        value = _finite_number(metrics.get(key))
        if value is not None:
            return value

    if name == "baseline_normalized_utility":
        return _mean(
            [
                value
                for run in case["baseline"]["runs"]
                if (value := run["normalized_utility"]) is not None
            ]
        )
    if name == "llm_mean_normalized_utility":
        return _mean(
            [
                value
                for run in case["llm"]["runs"]
                if (value := run["normalized_utility"]) is not None
            ]
        )
    if name == "utility_delta":
        baseline = _case_metric(case, "baseline_normalized_utility")
        llm = _case_metric(case, "llm_mean_normalized_utility")
        return None if baseline is None or llm is None else llm - baseline
    return None


def _classification(
    cases: Sequence[Mapping[str, Any]],
    deltas: Sequence[float],
    hard_values: Sequence[bool],
) -> str:
    if hard_values and not all(hard_values):
        return "regression or unacceptable"
    mean_delta = _mean(deltas)
    if mean_delta is None:
        return "unavailable"
    locked_deltas = [
        delta
        for case in cases
        if case["split"] == "locked"
        and (delta := _case_metric(case, "utility_delta")) is not None
    ]
    locked_regression = any(delta < -0.15 for delta in locked_deltas)
    if mean_delta >= 0.10 and not locked_regression:
        return "positive signal"
    if mean_delta < -0.10:
        return "regression or unacceptable"
    return "mixed or broadly tied"


def _blind_review_status(results: Mapping[str, Any]) -> str:
    review = results.get("blind_review")
    if isinstance(review, Mapping) and review.get("status") == "completed":
        return "completed"
    aggregate = results.get("aggregate")
    if (
        isinstance(aggregate, Mapping)
        and aggregate.get("blind_review_status") == "completed"
    ):
        return "completed"
    return "pending"


def _is_external_failure(failure: Mapping[str, str]) -> bool:
    return (
        failure["category"].casefold() in {"external", "external_failure"}
        or failure["reason_code"] in _EXTERNAL_REASON_CODES
    )


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _mean_with_n(values: Sequence[float], *, signed: bool = False) -> str:
    mean = _mean(values)
    if mean is None:
        return "unavailable (n=0)"
    return f"{_format_number(mean, signed=signed)} (n={len(values)})"


def _format_number(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "—"
    return f"{value:+.3f}" if signed else f"{value:.3f}"


def _safe_output_text(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    if _CONTROL_CHARS.search(value):
        raise ValueError(f"{label} contains control characters")
    if _FORBIDDEN_TEXT.search(value):
        raise ValueError(f"{label} contains forbidden sensitive or path text")
    return value


def _markdown_cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace(
        "\n", "<br>"
    )


def _markdown_code(value: str) -> str:
    return value.replace("`", "ˋ")

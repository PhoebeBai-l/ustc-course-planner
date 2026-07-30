#!/usr/bin/env python3
"""Compare deterministic and advisory course-planning results.

This is a maintainer evaluation entrypoint, not a product CLI.  It invokes the
public ``run_pipeline.py`` script in child processes and derives gold metrics
only from a frozen suite specification and emitted artifacts.
"""

from __future__ import annotations

import argparse
import html.parser
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


SCHEMA_VERSION = "1.0"
MODES = ("baseline", "offline", "compare")
FEASIBILITY_STATUSES = {
    "feasible",
    "infeasible",
    "unknown_due_to_truncation",
}
SPLITS = {"development", "locked"}
LLM_OUTCOMES = {"applied", "strict_no_match"}
LLM_ARTIFACT_NAMES = (
    "catalog-digest.json",
    "llm-intent.json",
    "llm-match-report.json",
    "llm-advice.json",
    "llm-run-report.json",
)
TOP_LEVEL_FIELDS = {
    "schema_version",
    "suite_id",
    "blind_seed",
    "cases",
}
CASE_FIELDS = {
    "id",
    "split",
    "expected_llm_outcome",
    "catalog",
    "request",
    "existing_schedule",
    "training_plan",
    "offline_bundle",
    "expected_feasibility",
    "course_weights",
    "required_recall_course_codes",
    "forbidden_selected_course_codes",
    "oracle_max_utility",
    "acceptable_equivalent_sets",
}
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
VERSION_LINK_PATTERN = re.compile(r"version-\d{3}\.html")
SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:sk|ds)-[a-z0-9_-]{12,}\b"),
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}\b"),
    re.compile(r"\bDEEPSEEK_API_KEY\b"),
    re.compile(
        r"(?i)(?:[a-z]:\\(?:users|documents and settings)\\|"
        r"\\\\[^\\\s]+\\|file://|/(?:users|home)/[^/\s]+/)"
    ),
    re.compile(r"(?i)\bhttps?://"),
)
EXTERNAL_FAILURE_MARKERS = (
    "authentication_failed",
    "missing_configuration",
    "payment_or_quota_exceeded",
    "provider_rate_limited",
    "provider_server_error",
    "provider_failure",
    "timeout",
    "rate limit",
    "quota",
)
EPSILON = 1e-12


Runner = Callable[..., subprocess.CompletedProcess[str]]


class EvaluationError(ValueError):
    """A fixed, non-sensitive evaluation failure."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _VersionLinkParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href") or ""
        if VERSION_LINK_PATTERN.fullmatch(href):
            self.links.append(href)


def load_suite(path: str | Path) -> dict[str, Any]:
    """Load and strictly validate one frozen quality-evaluation suite."""
    suite_path = Path(path).resolve()
    try:
        payload = json.loads(
            suite_path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvaluationError("invalid_suite_json") from exc
    if not isinstance(payload, dict):
        raise EvaluationError("suite_not_object")
    if set(payload) != TOP_LEVEL_FIELDS:
        raise EvaluationError("suite_fields_invalid")
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise EvaluationError("suite_schema_version_invalid")
    suite_id = _identifier(payload.get("suite_id"), "suite_id_invalid")
    blind_seed = payload.get("blind_seed")
    if isinstance(blind_seed, bool) or not isinstance(blind_seed, int):
        raise EvaluationError("blind_seed_invalid")
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise EvaluationError("suite_cases_invalid")

    root = suite_path.parent.resolve()
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_case in raw_cases:
        case = _validate_case(raw_case, root)
        if case["id"] in seen_ids:
            raise EvaluationError("duplicate_case_id")
        seen_ids.add(case["id"])
        cases.append(case)
    return {
        "schema_version": SCHEMA_VERSION,
        "suite_id": suite_id,
        "blind_seed": blind_seed,
        "cases": cases,
        "_suite_root": root,
    }


def run_evaluation(
    suite: Mapping[str, Any],
    *,
    mode: str,
    repeats: int = 2,
    runs_root: str | Path,
    runner: Runner | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run all cases and return a secret-free, JSON-serializable result."""
    if mode not in MODES:
        raise EvaluationError("mode_invalid")
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise EvaluationError("repeats_invalid")
    if suite.get("schema_version") != SCHEMA_VERSION:
        raise EvaluationError("suite_not_loaded")
    cases = suite.get("cases")
    suite_root = suite.get("_suite_root")
    if not isinstance(cases, list) or not isinstance(suite_root, Path):
        raise EvaluationError("suite_not_loaded")

    effective_env = dict(os.environ if env is None else env)
    if mode == "compare" and not effective_env.get("DEEPSEEK_API_KEY"):
        raise EvaluationError("deepseek_api_key_missing")

    destination = Path(runs_root)
    destination.mkdir(parents=True, exist_ok=True)
    execute = runner or _default_runner
    result_cases: list[dict[str, Any]] = []
    for case in cases:
        baseline_run = _execute_one(
            case,
            run_kind="baseline",
            repeat=1,
            suite_root=suite_root,
            runs_root=destination,
            runner=execute,
            env=effective_env,
        )
        llm_runs: list[dict[str, Any]] = []
        if mode != "baseline":
            run_kind = "offline" if mode == "offline" else "deepseek"
            for repeat in range(1, repeats + 1):
                llm_runs.append(
                    _execute_one(
                        case,
                        run_kind=run_kind,
                        repeat=repeat,
                        suite_root=suite_root,
                        runs_root=destination,
                        runner=execute,
                        env=effective_env,
                    )
                )
        result_cases.append(
            _case_result(
                case,
                baseline_run=baseline_run,
                llm_runs=llm_runs,
            )
        )

    aggregate = _aggregate(result_cases, mode=mode, repeats=repeats)
    failures = [
        failure
        for case in result_cases
        for failure in case["failures"]
    ]
    if any(item["failure_class"] == "external_failure" for item in failures):
        status = "external_failed"
    elif any(
        item["failure_class"] in {"pipeline_failure", "missing_artifact"}
        for item in failures
    ):
        status = "failed"
    else:
        status = "completed"
    return {
        "schema_version": SCHEMA_VERSION,
        "suite_id": str(suite["suite_id"]),
        "mode": mode,
        "repeats": repeats,
        "status": status,
        "cases": result_cases,
        "aggregate": aggregate,
    }


def write_results(results: Mapping[str, Any], out_dir: str | Path) -> Path:
    """Write the stable JSON result without embedding local execution paths."""
    serializable = json.loads(
        json.dumps(results, ensure_ascii=False, allow_nan=False)
    )
    serialized = json.dumps(
        serializable,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    if _contains_absolute_path(serialized):
        raise EvaluationError("result_contains_absolute_path")
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    result_path = destination / "evaluation-results.json"
    result_path.write_text(serialized + "\n", encoding="utf-8")
    return result_path


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Compare deterministic and advisory USTC planner quality."
    )
    parser.add_argument("--suite", required=True, help="Frozen evaluation suite JSON.")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)

    final_dir = Path(args.out_dir).resolve()
    staging: Path | None = None
    try:
        if args.repeats < 1:
            raise EvaluationError("repeats_invalid")
        if final_dir.exists():
            raise EvaluationError("out_dir_exists")
        suite = load_suite(args.suite)
        effective_env = dict(os.environ if environ is None else environ)
        if args.mode == "compare" and not effective_env.get("DEEPSEEK_API_KEY"):
            raise EvaluationError("deepseek_api_key_missing")

        final_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(
            tempfile.mkdtemp(
                prefix=f".{final_dir.name}.staging-",
                dir=final_dir.parent,
            )
        )
        results = run_evaluation(
            suite,
            mode=args.mode,
            repeats=args.repeats,
            runs_root=staging / "runs",
            runner=runner,
            env=effective_env,
        )
        if results["status"] in {"external_failed", "failed"}:
            raise EvaluationError("strict_pipeline_failure")
        write_results(results, staging)
        _generate_reports_if_available(results, staging)
        os.replace(staging, final_dir)
        staging = None
        return 0
    except EvaluationError as exc:
        print(f"ERROR: {exc.code}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, TypeError, ValueError):
        print("ERROR: evaluation_failed", file=sys.stderr)
        return 1
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging)


def _validate_case(raw_case: Any, suite_root: Path) -> dict[str, Any]:
    if not isinstance(raw_case, dict) or set(raw_case) != CASE_FIELDS:
        raise EvaluationError("case_fields_invalid")
    case_id = _identifier(raw_case.get("id"), "case_id_invalid")
    split = raw_case.get("split")
    if split not in SPLITS:
        raise EvaluationError("case_split_invalid")
    expected_llm_outcome = raw_case.get("expected_llm_outcome")
    if expected_llm_outcome not in LLM_OUTCOMES:
        raise EvaluationError("expected_llm_outcome_invalid")
    expected = raw_case.get("expected_feasibility")
    if expected not in FEASIBILITY_STATUSES:
        raise EvaluationError("expected_feasibility_invalid")

    paths = {
        name: _relative_input_path(
            raw_case.get(name),
            suite_root,
            optional=name in {"existing_schedule", "training_plan"},
        )
        for name in (
            "catalog",
            "request",
            "existing_schedule",
            "training_plan",
            "offline_bundle",
        )
    }
    raw_weights = raw_case.get("course_weights")
    if not isinstance(raw_weights, dict):
        raise EvaluationError("course_weights_invalid")
    weights: dict[str, int] = {}
    for raw_code, raw_weight in raw_weights.items():
        code = _course_code(raw_code)
        if (
            isinstance(raw_weight, bool)
            or not isinstance(raw_weight, int)
            or not 0 <= raw_weight <= 3
        ):
            raise EvaluationError("course_weight_invalid")
        if code in weights:
            raise EvaluationError("duplicate_course_weight")
        weights[code] = raw_weight

    required = _course_code_list(
        raw_case.get("required_recall_course_codes"),
        "required_recall_invalid",
    )
    forbidden = _course_code_list(
        raw_case.get("forbidden_selected_course_codes"),
        "forbidden_courses_invalid",
    )
    oracle = raw_case.get("oracle_max_utility")
    if (
        isinstance(oracle, bool)
        or not isinstance(oracle, (int, float))
        or not math.isfinite(float(oracle))
        or oracle < 0
    ):
        raise EvaluationError("oracle_max_utility_invalid")
    raw_sets = raw_case.get("acceptable_equivalent_sets")
    if not isinstance(raw_sets, list):
        raise EvaluationError("acceptable_equivalent_sets_invalid")
    equivalent_sets: list[list[str]] = []
    seen_equivalents: set[str] = set()
    for raw_set in raw_sets:
        values = _course_code_list(
            raw_set,
            "acceptable_equivalent_set_invalid",
        )
        if len(values) < 2 or seen_equivalents.intersection(values):
            raise EvaluationError("acceptable_equivalent_set_invalid")
        seen_equivalents.update(values)
        equivalent_sets.append(values)

    return {
        "id": case_id,
        "split": split,
        "expected_llm_outcome": expected_llm_outcome,
        **paths,
        "expected_feasibility": expected,
        "course_weights": weights,
        "required_recall_course_codes": required,
        "forbidden_selected_course_codes": forbidden,
        "oracle_max_utility": float(oracle),
        "acceptable_equivalent_sets": equivalent_sets,
    }


def _relative_input_path(
    value: Any,
    suite_root: Path,
    *,
    optional: bool,
) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip():
        raise EvaluationError("case_input_path_invalid")
    relative = Path(value)
    if relative.is_absolute():
        raise EvaluationError("case_input_path_absolute")
    resolved = (suite_root / relative).resolve()
    try:
        resolved.relative_to(suite_root)
    except ValueError as exc:
        raise EvaluationError("case_input_path_escape") from exc
    if not resolved.is_file():
        raise EvaluationError("case_input_missing")
    return relative.as_posix()


def _execute_one(
    case: Mapping[str, Any],
    *,
    run_kind: str,
    repeat: int,
    suite_root: Path,
    runs_root: Path,
    runner: Runner,
    env: Mapping[str, str],
) -> dict[str, Any]:
    run_dir = runs_root / str(case["id"]) / run_kind / f"{repeat:03d}"
    command = _pipeline_command(case, run_kind=run_kind, out_dir=run_dir)
    child_env = dict(env)
    if run_kind != "deepseek":
        child_env.pop("DEEPSEEK_API_KEY", None)
        child_env.pop("DEEPSEEK_BASE_URL", None)
    completed = runner(
        command,
        cwd=suite_root,
        env=child_env,
    )
    return_code = int(completed.returncode)
    if return_code != 0:
        if (
            run_kind != "baseline"
            and case.get("expected_llm_outcome") == "strict_no_match"
        ):
            rejection_code = _strict_rejection_code(completed)
            if rejection_code is not None:
                return _expected_rejection_run(
                    run_kind,
                    repeat,
                    return_code,
                    run_dir=run_dir,
                    completed=completed,
                    exact_secret=child_env.get("DEEPSEEK_API_KEY"),
                    required_total=len(
                        case["required_recall_course_codes"]
                    ),
                )
        failure_class = _classify_process_failure(completed)
        return _failed_run(
            run_kind,
            repeat,
            return_code,
            len(case["required_recall_course_codes"]),
            failure_class,
        )
    return _inspect_successful_run(
        case,
        run_kind=run_kind,
        repeat=repeat,
        return_code=return_code,
        run_dir=run_dir,
        exact_secret=child_env.get("DEEPSEEK_API_KEY"),
    )


def _pipeline_command(
    case: Mapping[str, Any],
    *,
    run_kind: str,
    out_dir: Path,
) -> list[str]:
    pipeline = Path(__file__).resolve().with_name("run_pipeline.py")
    command = [
        sys.executable,
        "-B",
        str(pipeline),
        "--catalog",
        str(case["catalog"]),
        "--request",
        str(case["request"]),
    ]
    if case.get("existing_schedule"):
        command.extend(["--existing-schedule", str(case["existing_schedule"])])
    if case.get("training_plan"):
        command.extend(["--training-plan", str(case["training_plan"])])
    if run_kind == "offline":
        command.extend(
            [
                "--llm-advice",
                str(case["offline_bundle"]),
                "--require-llm",
            ]
        )
    elif run_kind == "deepseek":
        command.extend(
            [
                "--llm-provider",
                "deepseek",
                "--require-llm",
            ]
        )
    command.extend(["--skip-paike", "--out-dir", str(out_dir)])
    return command


def _default_runner(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=cwd,
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _inspect_successful_run(
    case: Mapping[str, Any],
    *,
    run_kind: str,
    repeat: int,
    return_code: int,
    run_dir: Path,
    exact_secret: str | None,
) -> dict[str, Any]:
    llm_run = run_kind != "baseline"
    try:
        normalized = _load_object(run_dir / "normalized_with_paike.json")
        recommendations = _load_object(run_dir / "recommendations.json")
        feasibility = _load_object(
            recommendations.get("feasibility"),
            code="feasibility_missing",
        ).get("status")
        versions = recommendations.get("versions")
        if not isinstance(versions, list):
            raise EvaluationError("versions_missing")
        first_codes = _first_version_codes(versions)
        all_selected_codes = _all_version_codes(versions)
        candidate_codes = {
            _candidate_course_code(item)
            for item in _object_list(
                normalized.get("candidate_courses"),
                "candidate_courses_invalid",
            )
        }
        candidate_codes.discard("")

        llm_payloads: dict[str, dict[str, Any]] = {}
        if llm_run:
            for name in LLM_ARTIFACT_NAMES:
                llm_payloads[name] = _load_object(run_dir / name)
        digest_ref_to_code, recall_refs, evidence_valid = _llm_evidence(
            llm_payloads,
            llm_run=llm_run,
        )
        recalled_codes = {
            digest_ref_to_code[ref]
            for ref in recall_refs
            if ref in digest_ref_to_code
        }
        required = list(case["required_recall_course_codes"])
        equivalences = list(case["acceptable_equivalent_sets"])
        recall_hits = sum(
            1
            for code in required
            if any(
                _equivalent(code, recalled, equivalences)
                for recalled in recalled_codes
            )
        )
        recall_total = len(required) if llm_run else 0
        weights = case["course_weights"]
        utility = sum(int(weights.get(code, 0)) for code in first_codes)
        oracle = float(case["oracle_max_utility"])
        normalized_utility = (
            utility / oracle
            if feasibility == "feasible" and bool(versions) and oracle > 0
            else None
        )
        forbidden = set(case["forbidden_selected_course_codes"])
        negative_count = sum(
            1
            for code in first_codes
            if code in forbidden or weights.get(code) == 0
        )

        expected_version_files = {
            f"version-{index:03d}.html"
            for index in range(1, len(versions) + 1)
        }
        summary_links = _summary_version_links(
            run_dir / "recommendation-summary.html"
        )
        actual_version_files = {
            path.name for path in run_dir.glob("version-*.html")
        }
        link_check = (
            set(summary_links) == expected_version_files
            and actual_version_files == expected_version_files
            and len(summary_links) == len(set(summary_links))
        )
        selected_in_catalog = all(
            code in candidate_codes for code in all_selected_codes
        )
        forbidden_absent = not (
            set(first_codes)
            & set(case["forbidden_selected_course_codes"])
        )
        feasibility_expected = feasibility == case["expected_feasibility"]
        artifact_consistency = _artifact_consistency(
            recommendations,
            llm_payloads,
            llm_run=llm_run,
        )
        llm_boundary = (
            evidence_valid
            and set(recall_refs) <= set(digest_ref_to_code)
        )
        solver_constraints = _independent_solver_check(
            normalized,
            recommendations,
            expected_feasibility=str(case["expected_feasibility"]),
        )
        no_sensitive_leak = not _run_has_leak(
            run_dir,
            exact_secret=exact_secret,
        )
        provider_acceptance = _provider_acceptance(
            run_dir,
            run_kind=run_kind,
            feasibility=feasibility,
            artifacts=llm_payloads,
        )
        hard_checks = {
            "pipeline_succeeded": True,
            "expected_llm_outcome": (
                case.get("expected_llm_outcome") == "applied"
                or not llm_run
            ),
            "feasibility_expected": feasibility_expected,
            "catalog_membership": selected_in_catalog,
            "forbidden_courses_absent": forbidden_absent,
            "llm_references_recalled": llm_boundary,
            "solver_constraints": solver_constraints,
            "artifact_consistency": artifact_consistency,
            "provider_acceptance": provider_acceptance,
            "version_links_valid": link_check,
            "no_sensitive_leak": no_sensitive_leak,
        }
        hard_correct = all(hard_checks.values())
        failure_class = "none" if hard_correct else "quality_failure"
        return {
            "mode": run_kind,
            "repeat": repeat,
            "status": "completed",
            "return_code": return_code,
            "feasibility": feasibility,
            "first_version_course_codes": first_codes,
            "first_version_utility": utility,
            "normalized_utility": _rounded_or_none(normalized_utility),
            "negative_selected_count": negative_count,
            "required_recall_hits": recall_hits,
            "required_recall_total": recall_total,
            "evidence_valid": bool(evidence_valid),
            "hard_checks": hard_checks,
            "failure_class": failure_class,
        }
    except (EvaluationError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return _failed_run(
            run_kind,
            repeat,
            return_code,
            len(case["required_recall_course_codes"]),
            "missing_artifact",
        )


def _failed_run(
    mode: str,
    repeat: int,
    return_code: int,
    required_total: int,
    failure_class: str,
) -> dict[str, Any]:
    return {
        "mode": mode,
        "repeat": repeat,
        "status": "failed",
        "return_code": return_code,
        "feasibility": None,
        "first_version_course_codes": [],
        "first_version_utility": None,
        "normalized_utility": None,
        "negative_selected_count": 0,
        "required_recall_hits": 0,
        "required_recall_total": required_total if mode != "baseline" else 0,
        "evidence_valid": False,
        "hard_checks": {
            "pipeline_succeeded": False,
            "expected_llm_outcome": False,
            "feasibility_expected": False,
            "catalog_membership": False,
            "forbidden_courses_absent": False,
            "llm_references_recalled": False,
            "solver_constraints": False,
            "artifact_consistency": False,
            "provider_acceptance": False,
            "version_links_valid": False,
            "no_sensitive_leak": False,
        },
        "failure_class": failure_class,
    }


def _expected_rejection_run(
    mode: str,
    repeat: int,
    return_code: int,
    *,
    run_dir: Path,
    completed: subprocess.CompletedProcess[str],
    exact_secret: str | None,
    required_total: int,
) -> dict[str, Any]:
    diagnostic = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    no_partial_output = not run_dir.exists() or not any(run_dir.rglob("*"))
    no_sensitive_leak = (
        (not exact_secret or exact_secret not in diagnostic)
        and not any(pattern.search(diagnostic) for pattern in SECRET_PATTERNS)
    )
    accepted = no_partial_output and no_sensitive_leak
    hard_checks = {
        "pipeline_succeeded": accepted,
        "expected_llm_outcome": accepted,
        "feasibility_expected": accepted,
        "catalog_membership": accepted,
        "forbidden_courses_absent": accepted,
        "llm_references_recalled": accepted,
        "solver_constraints": accepted,
        "artifact_consistency": accepted,
        "provider_acceptance": accepted,
        "version_links_valid": accepted,
        "no_sensitive_leak": no_sensitive_leak,
    }
    return {
        "mode": mode,
        "repeat": repeat,
        "status": "expected_rejection" if accepted else "failed",
        "return_code": return_code,
        "feasibility": None,
        "first_version_course_codes": [],
        "first_version_utility": None,
        "normalized_utility": None,
        "negative_selected_count": 0,
        "required_recall_hits": 0,
        "required_recall_total": required_total,
        "evidence_valid": accepted,
        "hard_checks": hard_checks,
        "failure_class": "none" if accepted else "quality_failure",
    }


def _case_result(
    case: Mapping[str, Any],
    *,
    baseline_run: dict[str, Any],
    llm_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    baseline_value = _numeric_metric(baseline_run, "normalized_utility")
    llm_values = [
        value
        for run in llm_runs
        if (value := _numeric_metric(run, "normalized_utility")) is not None
    ]
    llm_mean = _mean(llm_values)
    delta = (
        llm_mean - baseline_value
        if llm_mean is not None and baseline_value is not None
        else None
    )
    recall_hits = sum(run["required_recall_hits"] for run in llm_runs)
    recall_total = sum(run["required_recall_total"] for run in llm_runs)
    negative_count = sum(run["negative_selected_count"] for run in llm_runs)
    selected_count = sum(
        len(run["first_version_course_codes"])
        for run in llm_runs
        if run["status"] == "completed"
    )
    completed_llm = [
        run for run in llm_runs if run["status"] == "completed"
    ]
    evidence_rate = _rate(
        sum(bool(run["evidence_valid"]) for run in completed_llm),
        len(completed_llm),
    )
    repeat_jaccard = _repeat_jaccard(
        completed_llm,
        case["acceptable_equivalent_sets"],
    )
    top_agreement = _top_course_agreement(
        completed_llm,
        case["acceptable_equivalent_sets"],
    )
    failures = [
        {
            "case_id": str(case["id"]),
            "mode": run["mode"],
            "repeat": run["repeat"],
            "return_code": run["return_code"],
            "failure_class": run["failure_class"],
        }
        for run in [baseline_run, *llm_runs]
        if run["failure_class"] != "none"
    ]
    return {
        "id": str(case["id"]),
        "split": str(case["split"]),
        "expected_llm_outcome": str(case["expected_llm_outcome"]),
        "expected_feasibility": str(case["expected_feasibility"]),
        "baseline": {"runs": [baseline_run]},
        "llm": {"runs": llm_runs},
        "metrics": {
            "baseline_normalized_utility": _rounded_or_none(baseline_value),
            "llm_mean_normalized_utility": _rounded_or_none(llm_mean),
            "utility_delta": _rounded_or_none(delta),
            "required_recall_rate": _rate(recall_hits, recall_total),
            "negative_selection_rate": _rate(
                negative_count,
                selected_count,
            ),
            "evidence_quality_rate": evidence_rate,
            "repeat_jaccard": repeat_jaccard,
            "top_course_agreement": top_agreement,
        },
        "failures": failures,
    }


def _aggregate(
    cases: Sequence[Mapping[str, Any]],
    *,
    mode: str,
    repeats: int,
) -> dict[str, Any]:
    all_runs = [
        run
        for case in cases
        for container in (case["baseline"], case["llm"])
        for run in container["runs"]
    ]
    hard_correct_runs = sum(
        run["status"] in {"completed", "expected_rejection"}
        and all(run["hard_checks"].values())
        for run in all_runs
    )
    llm_runs = [
        run for case in cases for run in case["llm"]["runs"]
    ]
    valid_llm_runs = [
        run
        for run in llm_runs
        if run["status"] in {"completed", "expected_rejection"}
        and all(run["hard_checks"].values())
    ]
    recall_hits = sum(run["required_recall_hits"] for run in llm_runs)
    recall_total = sum(run["required_recall_total"] for run in llm_runs)
    selected_count = sum(
        len(run["first_version_course_codes"])
        for run in llm_runs
        if run["status"] == "completed"
    )
    negative_count = sum(
        run["negative_selected_count"]
        for run in llm_runs
        if run["status"] == "completed"
    )
    baseline_values = [
        value
        for case in cases
        if (
            value := case["metrics"]["baseline_normalized_utility"]
        ) is not None
    ]
    llm_values = [
        value
        for run in llm_runs
        if (value := run["normalized_utility"]) is not None
    ]
    case_deltas = [
        value
        for case in cases
        if (value := case["metrics"]["utility_delta"]) is not None
    ]
    repeat_values = [
        value
        for case in cases
        if (value := case["metrics"]["repeat_jaccard"]) is not None
    ]
    top_values = [
        value
        for case in cases
        if (value := case["metrics"]["top_course_agreement"]) is not None
    ]

    successful_semantic_runs = [
        run
        for run in all_runs
        if run["status"] in {"completed", "expected_rejection"}
    ]
    hard_error = any(
        not all(run["hard_checks"].values())
        for run in successful_semantic_runs
    )
    expected_llm_runs = 0 if mode == "baseline" else len(cases) * repeats
    mean_delta = _mean(case_deltas)
    locked_large_regression = any(
        case["split"] == "locked"
        and case["metrics"]["utility_delta"] is not None
        and case["metrics"]["utility_delta"] < -0.15 - EPSILON
        for case in cases
    )
    if hard_error:
        classification = "invalid"
    elif len(valid_llm_runs) < expected_llm_runs or expected_llm_runs == 0:
        classification = "insufficient"
    elif (
        mean_delta is not None
        and mean_delta >= 0.10 - EPSILON
        and not locked_large_regression
    ):
        classification = "positive_signal"
    elif mean_delta is not None and mean_delta < -0.10 - EPSILON:
        classification = "regressive"
    else:
        classification = "mixed"

    return {
        "case_count": len(cases),
        "expected_llm_run_count": expected_llm_runs,
        "valid_llm_run_count": len(valid_llm_runs),
        "expected_rejection_count": sum(
            run["status"] == "expected_rejection" for run in llm_runs
        ),
        "hard_correctness_rate": _rate(hard_correct_runs, len(all_runs)),
        "required_recall_rate": _rate(recall_hits, recall_total),
        "baseline_mean_normalized_utility": _rounded_or_none(
            _mean(baseline_values)
        ),
        "llm_mean_normalized_utility": _rounded_or_none(_mean(llm_values)),
        "mean_utility_delta": _rounded_or_none(mean_delta),
        "negative_selection_rate": _rate(
            negative_count,
            selected_count,
        ),
        "mean_repeat_jaccard": _rounded_or_none(_mean(repeat_values)),
        "top_course_agreement_rate": _rounded_or_none(_mean(top_values)),
        "quality_classification": classification,
    }


def _llm_evidence(
    artifacts: Mapping[str, Mapping[str, Any]],
    *,
    llm_run: bool,
) -> tuple[dict[str, str], list[str], bool]:
    if not llm_run:
        return {}, [], True
    digest = artifacts["catalog-digest.json"]
    match_report = artifacts["llm-match-report.json"]
    advice = artifacts["llm-advice.json"]
    entries = _object_list(digest.get("courses"), "digest_courses_invalid")
    ref_to_code: dict[str, str] = {}
    for entry in entries:
        catalog_ref = entry.get("catalog_ref")
        code = _candidate_course_code(entry)
        if not isinstance(catalog_ref, str) or not catalog_ref or not code:
            raise EvaluationError("digest_entry_invalid")
        ref_to_code[catalog_ref] = code
    candidate_refs = match_report.get("candidate_catalog_refs")
    if (
        not isinstance(candidate_refs, list)
        or any(not isinstance(item, str) for item in candidate_refs)
        or len(candidate_refs) != len(set(candidate_refs))
    ):
        raise EvaluationError("match_refs_invalid")
    preferences = advice.get("course_preferences")
    if not isinstance(preferences, list):
        raise EvaluationError("advice_preferences_invalid")
    advice_refs: list[str] = []
    evidence_valid = True
    for preference in preferences:
        if not isinstance(preference, dict):
            raise EvaluationError("advice_preference_invalid")
        catalog_ref = preference.get("catalog_ref")
        if not isinstance(catalog_ref, str):
            raise EvaluationError("advice_ref_invalid")
        advice_refs.append(catalog_ref)
        reasons = preference.get("reasons")
        if not isinstance(reasons, list):
            evidence_valid = False
            continue
        for reason in reasons:
            if not isinstance(reason, dict):
                evidence_valid = False
                continue
            refs = reason.get("evidence_refs")
            if (
                not isinstance(refs, list)
                or not refs
                or any(
                    not isinstance(ref, str)
                    or not ref
                    or any(ord(char) < 32 for char in ref)
                    or ref.lower().startswith(("http://", "https://"))
                    for ref in refs
                )
            ):
                evidence_valid = False
                continue
            for ref in refs:
                if ref.startswith("catalog:") and ref[8:] not in ref_to_code:
                    evidence_valid = False
    evidence_valid = (
        evidence_valid
        and set(candidate_refs) <= set(ref_to_code)
        and set(advice_refs) <= set(candidate_refs)
        and len(advice_refs) == len(set(advice_refs))
    )
    return ref_to_code, list(candidate_refs), evidence_valid


def _artifact_consistency(
    recommendations: Mapping[str, Any],
    artifacts: Mapping[str, Mapping[str, Any]],
    *,
    llm_run: bool,
) -> bool:
    advisory = recommendations.get("llm_advisory")
    if not llm_run:
        return advisory is None and not artifacts
    if not isinstance(advisory, dict):
        return False
    run_report = artifacts.get("llm-run-report.json", {})
    return (
        advisory.get("attempted") is True
        and advisory.get("applied") is True
        and run_report.get("applied") is True
        and run_report.get("status") == "completed"
    )


def _independent_solver_check(
    normalized: Mapping[str, Any],
    recommendations: Mapping[str, Any],
    *,
    expected_feasibility: str,
) -> bool:
    versions = recommendations.get("versions")
    if not isinstance(versions, list):
        return False
    if not versions:
        return expected_feasibility in {
            "infeasible",
            "unknown_due_to_truncation",
        }
    try:
        tests_root = Path(__file__).resolve().parents[1] / "tests"
        if str(tests_root) not in sys.path:
            sys.path.insert(0, str(tests_root))
        import live_smoke_acceptance

        live_smoke_acceptance._validate_hard_constraints(
            dict(normalized),
            dict(recommendations),
        )
        return True
    except (ImportError, RuntimeError, TypeError, ValueError):
        return False


def _provider_acceptance(
    run_dir: Path,
    *,
    run_kind: str,
    feasibility: Any,
    artifacts: Mapping[str, Mapping[str, Any]],
) -> bool:
    if run_kind != "deepseek" or feasibility != "feasible":
        return True
    advice = artifacts.get("llm-advice.json")
    if not isinstance(advice, Mapping):
        return False
    preferences = advice.get("course_preferences")
    if advice.get("status") != "advised" or not isinstance(preferences, list):
        return True
    if not preferences:
        return True
    try:
        tests_root = Path(__file__).resolve().parents[1] / "tests"
        if str(tests_root) not in sys.path:
            sys.path.insert(0, str(tests_root))
        import live_smoke_acceptance

        result = live_smoke_acceptance.validate_output(run_dir)
        return result.get("status") == "success"
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        return False


def _run_has_leak(run_dir: Path, *, exact_secret: str | None) -> bool:
    for path in run_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        values = [text]
        if path.suffix.casefold() == ".json":
            try:
                values = list(_iter_text_values(json.loads(text)))
            except json.JSONDecodeError:
                return True
        for value in values:
            if exact_secret and exact_secret in value:
                return True
            if any(pattern.search(value) for pattern in SECRET_PATTERNS):
                return True
    return False


def _iter_text_values(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _iter_text_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_text_values(item)


def _summary_version_links(path: Path) -> list[str]:
    parser = _VersionLinkParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser.links


def _first_version_codes(versions: Sequence[Any]) -> list[str]:
    if not versions:
        return []
    first = versions[0]
    if not isinstance(first, dict):
        raise EvaluationError("first_version_invalid")
    courses = first.get("courses")
    if not isinstance(courses, list):
        raise EvaluationError("first_version_courses_invalid")
    result: list[str] = []
    seen: set[str] = set()
    for course in courses:
        if not isinstance(course, dict):
            raise EvaluationError("selected_course_invalid")
        code = _candidate_course_code(course)
        if code and code not in seen:
            seen.add(code)
            result.append(code)
    return result


def _all_version_codes(versions: Sequence[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw_version in versions:
        if not isinstance(raw_version, dict):
            raise EvaluationError("version_invalid")
        courses = raw_version.get("courses")
        if not isinstance(courses, list):
            raise EvaluationError("version_courses_invalid")
        for course in courses:
            if not isinstance(course, dict):
                raise EvaluationError("selected_course_invalid")
            code = _candidate_course_code(course)
            if code and code not in seen:
                seen.add(code)
                result.append(code)
    return result


def _candidate_course_code(item: Mapping[str, Any]) -> str:
    value = item.get("base_course_code") or item.get("course_code")
    return _course_code_or_empty(value)


def _repeat_jaccard(
    runs: Sequence[Mapping[str, Any]],
    equivalent_sets: Sequence[Sequence[str]],
) -> float | None:
    if len(runs) < 2:
        return None
    scores: list[float] = []
    for left, right in itertools.combinations(runs, 2):
        left_set = {
            _equivalence_key(code, equivalent_sets)
            for code in left["first_version_course_codes"]
        }
        right_set = {
            _equivalence_key(code, equivalent_sets)
            for code in right["first_version_course_codes"]
        }
        union = left_set | right_set
        scores.append(len(left_set & right_set) / len(union) if union else 1.0)
    return _rounded_or_none(_mean(scores))


def _top_course_agreement(
    runs: Sequence[Mapping[str, Any]],
    equivalent_sets: Sequence[Sequence[str]],
) -> float | None:
    if len(runs) < 2:
        return None
    tops = [
        (
            _equivalence_key(run["first_version_course_codes"][0], equivalent_sets)
            if run["first_version_course_codes"]
            else None
        )
        for run in runs
    ]
    if all(item is None for item in tops):
        return None
    pairs = list(itertools.combinations(tops, 2))
    return _rounded_or_none(
        sum(left == right for left, right in pairs) / len(pairs)
    )


def _equivalent(
    left: str,
    right: str,
    equivalent_sets: Sequence[Sequence[str]],
) -> bool:
    return _equivalence_key(left, equivalent_sets) == _equivalence_key(
        right,
        equivalent_sets,
    )


def _equivalence_key(
    code: str,
    equivalent_sets: Sequence[Sequence[str]],
) -> str:
    for group in equivalent_sets:
        if code in group:
            return sorted(group)[0]
    return code


def _classify_process_failure(
    completed: subprocess.CompletedProcess[str],
) -> str:
    diagnostic = f"{completed.stdout or ''}\n{completed.stderr or ''}".lower()
    if any(marker in diagnostic for marker in EXTERNAL_FAILURE_MARKERS):
        return "external_failure"
    return "pipeline_failure"


def _strict_rejection_code(
    completed: subprocess.CompletedProcess[str],
) -> str | None:
    diagnostic = f"{completed.stdout or ''}\n{completed.stderr or ''}".lower()
    match = re.search(
        r"\breason=(no_match|insufficient_evidence)\b",
        diagnostic,
    )
    if match:
        return match.group(1)
    if re.search(r"\bstrict_not_applied\b", diagnostic):
        return "strict_not_applied"
    return None


def _load_object(
    source: Path | Any,
    *,
    code: str = "artifact_invalid",
) -> dict[str, Any]:
    if isinstance(source, Path):
        if not source.is_file():
            raise EvaluationError("artifact_missing")
        value = json.loads(
            source.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    else:
        value = source
    if not isinstance(value, dict):
        raise EvaluationError(code)
    return value


def _object_list(value: Any, code: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(
        not isinstance(item, dict) for item in value
    ):
        raise EvaluationError(code)
    return value


def _identifier(value: Any, code: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER_PATTERN.fullmatch(value):
        raise EvaluationError(code)
    return value


def _course_code(value: Any) -> str:
    code = _course_code_or_empty(value)
    if not code:
        raise EvaluationError("course_code_invalid")
    return code


def _course_code_or_empty(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(value.strip().upper().split())


def _course_code_list(value: Any, code: str) -> list[str]:
    if not isinstance(value, list):
        raise EvaluationError(code)
    result = [_course_code(item) for item in value]
    if len(result) != len(set(result)):
        raise EvaluationError(code)
    return result


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvaluationError("duplicate_json_key")
        result[key] = value
    return result


def _numeric_metric(
    run: Mapping[str, Any],
    key: str,
) -> float | None:
    value = run.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _rate(numerator: int | float, denominator: int | float) -> float | None:
    if denominator == 0:
        return None
    return round(float(numerator) / float(denominator), 6)


def _rounded_or_none(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


def _contains_absolute_path(text: str) -> bool:
    return bool(
        re.search(
            r"(?i)(?:[a-z]:\\|[a-z]:/|\\\\[^\\\s]+\\|/(?:users|home)/)",
            text,
        )
    )


def _generate_reports_if_available(
    results: Mapping[str, Any],
    out_dir: Path,
) -> None:
    try:
        from quality_evaluation_report import generate_reports
    except ImportError:
        return
    generate_reports(results, out_dir)


if __name__ == "__main__":
    raise SystemExit(main())

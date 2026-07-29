#!/usr/bin/env python3
"""Run the USTC planner from normalized input to rendered timetable HTML."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import degree_audit
import ingest_paike
import ingest_training_plan
from llm_contract import CONTRACT_DETAIL_CODES, SAFE_FAILURE_PATHS
import planner_core
import planner_schema
import planner_sources
import request_cli
import render_timetable


YAML_ERROR = (
    planner_core.yaml.YAMLError
    if planner_core.yaml is not None
    else ValueError
)
LLM_PROVIDER = "deepseek"
LLM_MODELS = ("deepseek-v4-flash", "deepseek-v4-pro")
DEFAULT_LLM_MODEL = "deepseek-v4-flash"
LLM_ARTIFACTS = (
    ("catalog-digest.json", "catalog_digest"),
    ("llm-intent.json", "intent"),
    ("llm-match-report.json", "match_report"),
    ("llm-advice.json", "advice"),
    ("llm-run-report.json", "run_report"),
)
LLM_ERROR_STATUSES = {"error", "failed", "fallback"}
LLM_ERROR_REASON_CODES = {
    "authentication_failed",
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
LLM_FAILURE_STAGES = frozenset({"intent", "advice"})
LLM_FAILURE_DETAIL_CODES = CONTRACT_DETAIL_CODES | frozenset(
    {"truncated_output", "unexpected_finish_reason"}
)


class PipelineArgumentError(ValueError):
    """Raised for CLI combinations that cannot select one input mode."""


def main(
    argv: list[str] | None = None,
    *,
    advisory_runner: Callable[..., Mapping[str, Any]] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="run_pipeline.py",
        description="Run USTC course planning end to end.",
    )
    parser.add_argument("input", nargs="?", help="Normalized planner JSON/YAML input.")
    parser.add_argument("--catalog", help="Catalog JSON/YAML/CSV/XLSX source.")
    parser.add_argument("--catalog-sheet", help="Catalog worksheet for XLSX source input.")
    parser.add_argument("--request", help="Request JSON/YAML owned by the planner user.")
    request_cli.add_request_arguments(parser)
    target_credit_help = {
        "target_credits": (
            "Exact final-term total credits, including credits from the existing "
            "schedule (sets min, preferred, and max)."
        ),
        "target_min": (
            "Minimum final-term total credits, including credits from the existing schedule."
        ),
        "target_preferred": (
            "Preferred final-term total credits, including credits from the existing schedule."
        ),
        "target_max": (
            "Maximum final-term total credits, including credits from the existing schedule."
        ),
    }
    for action in parser._actions:
        if action.dest in target_credit_help:
            action.help = target_credit_help[action.dest]
    parser.add_argument("--existing-schedule", help="Existing-schedule JSON/YAML/CSV/XLSX source.")
    parser.add_argument(
        "--existing-sheet",
        "--existing-schedule-sheet",
        dest="existing_sheet",
        help="Existing-schedule worksheet for XLSX source input.",
    )
    parser.add_argument("--training-plan", help="Training-plan JSON/YAML/CSV/XLSX source.")
    parser.add_argument("--training-plan-sheet", help="Training-plan worksheet for XLSX source input.")
    parser.add_argument("--substitutions", help="Substitution-relations JSON/YAML source.")
    parser.add_argument("--transcript", help="Transcript JSON/YAML source.")
    parser.add_argument("--out-dir", required=True, help="Directory for intermediate files and rendered HTML.")
    parser.add_argument("--limit", type=int, default=3, help="Number of recommendation versions to render.")
    parser.add_argument("--skip-paike", action="store_true", help="Do not download or ingest paike ratings.")
    parser.add_argument("--paike-data", help="Local paike data.js/JSON file. Overrides download.")
    parser.add_argument("--paike-url", default=ingest_paike.DEFAULT_PAIKE_DATA_URL, help="paike data URL used when --paike-data is omitted.")
    parser.add_argument("--refresh-paike", action="store_true", help="Refresh downloaded paike_data.js cache.")
    parser.add_argument("--with-png", action="store_true", help="Also render PNG overview files.")
    parser.add_argument(
        "--llm-provider",
        choices=(LLM_PROVIDER,),
        help="Enable the official DeepSeek advisory provider.",
    )
    parser.add_argument(
        "--llm-model",
        choices=LLM_MODELS,
        help="DeepSeek advisory model; requires --llm-provider.",
    )
    parser.add_argument(
        "--llm-advice",
        help="Local offline LLM advice bundle; mutually exclusive with --llm-provider.",
    )
    parser.add_argument(
        "--require-llm",
        action="store_true",
        help="Fail without outputs unless an attempted advisory run is applied.",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        try:
            validate_llm_arguments(args)
            run_mode = select_run_mode(args)
            loaded, input_report, resolved_request = load_planner_input(
                args,
                run_mode,
            )
        except (
            PipelineArgumentError,
            request_cli.RequestCLIArgumentError,
        ) as exc:
            parser.error(str(exc))
        data, errors = normalize_and_collect_errors(loaded)
        if errors:
            print_errors(errors)
            return 1
        prepared_paike = None
        if not args.skip_paike:
            prepared_paike = prepare_paike_quality(
                data,
                paike_data=args.paike_data,
                paike_url=args.paike_url,
                refresh=args.refresh_paike,
            )
            data = apply_paike_quality(data, prepared_paike["items"])
            data, errors = normalize_and_collect_errors(data)
            if errors:
                print_errors(errors)
                return 1
        audit = degree_audit.audit_planner_data(data)
        advisory_attempted = bool(args.llm_provider or args.llm_advice)
        advisory_result = None
        advisory_applied = False
        if advisory_attempted:
            advisory_mode = "deepseek" if args.llm_provider else "offline"
            advisory_model = (
                args.llm_model
                if args.llm_provider
                else DEFAULT_LLM_MODEL
            ) or DEFAULT_LLM_MODEL
            try:
                offline_bundle = (
                    load_offline_advice_bundle(args.llm_advice)
                    if args.llm_advice
                    else None
                )
                runner = advisory_runner or load_default_advisory_runner()
                advisory_result = normalize_advisory_result(
                    runner(
                        data,
                        audit,
                        mode=advisory_mode,
                        model=advisory_model,
                        offline_bundle=offline_bundle,
                    )
                )
            except (
                ImportError,
                json.JSONDecodeError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ):
                advisory_result = fallback_advisory_result(
                    mode=advisory_mode,
                    model=advisory_model,
            )
            advisory_applied = advisory_result_is_applied(advisory_result)
            if args.require_llm and not advisory_applied:
                failure_reason = advisory_failure_reason(advisory_result)
                failure_stage, failure_detail, failure_path = (
                    advisory_failure_diagnostic(advisory_result)
                )
                print(
                    "ERROR: required LLM advisory was not applied "
                    f"(reason={failure_reason}; "
                    f"stage={failure_stage or 'none'}; "
                    f"detail={failure_detail or 'none'}; "
                    f"path={failure_path or 'none'})",
                    file=sys.stderr,
                )
                return 1
    except SystemExit as exc:
        return int(exc.code)
    except (OSError, RuntimeError, ValueError, YAML_ERROR) as exc:
        print(f"ERROR: {exc}")
        return 1

    out_dir = Path(args.out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        if prepared_paike is not None and prepared_paike["downloaded_bytes"] is not None:
            (out_dir / prepared_paike["downloaded_name"]).write_bytes(
                prepared_paike["downloaded_bytes"]
            )
        if prepared_paike is not None:
            (out_dir / "paike_quality.json").write_text(
                json.dumps(
                    paike_quality_payload(
                        prepared_paike["items"],
                        paike_data=args.paike_data,
                        paike_url=args.paike_url,
                    ),
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        normalized_path = out_dir / "normalized_with_paike.json"
        normalized_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        input_report_path = out_dir / "input-report.json"
        input_report_path.write_text(
            json.dumps(input_report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        resolved_request_path = None
        if resolved_request is not None:
            resolved_request_path = out_dir / "resolved-request.json"
            resolved_request_path.write_text(
                json.dumps(
                    resolved_request,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        audit_path = out_dir / "degree_audit.json"
        audit_path.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        if advisory_attempted:
            write_llm_artifacts(out_dir, advisory_result)
        if advisory_applied:
            recommendations = planner_core.generate_recommendation_result(
                data,
                limit=args.limit,
                validated_advice_by_course_id=advisory_result[
                    "advice_by_course_id"
                ],
            )
        else:
            recommendations = planner_core.generate_recommendation_result(
                data,
                limit=args.limit,
            )
        if advisory_attempted:
            recommendations["llm_advisory"] = llm_advisory_summary(
                advisory_result,
                applied=advisory_applied,
            )
        versions = recommendations["versions"]
        recommendations_path = out_dir / "recommendations.json"
        recommendations_path.write_text(
            json.dumps(recommendations, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        summary_path = out_dir / "recommendation-summary.html"
        summary_path.write_text(
            render_timetable.render_recommendation_summary_html(
                recommendations,
                audit,
            ),
            encoding="utf-8",
        )

        for index, version in enumerate(versions, start=1):
            schedule = render_timetable.build_schedule(data, version)
            html_path = out_dir / f"version-{index:03d}.html"
            html_path.write_text(
                render_timetable.render_html(
                    schedule,
                    version,
                    index,
                    llm_advisory=recommendations.get("llm_advisory"),
                ),
                encoding="utf-8",
            )
            print(f"Wrote {html_path}")
            if args.with_png:
                png_path = out_dir / f"version-{index:03d}.png"
                render_timetable.render_png(schedule, version, png_path)
                print(f"Wrote {png_path}")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 1

    print(f"Wrote {summary_path}")
    print(f"Wrote {recommendations_path}")
    print(f"Wrote {normalized_path}")
    print(f"Wrote {audit_path}")
    print(f"Wrote {input_report_path}")
    if resolved_request_path is not None:
        print(f"Wrote {resolved_request_path}")
    return 0


def validate_llm_arguments(args: argparse.Namespace) -> None:
    """Validate optional LLM switches before any output path is created."""
    if args.llm_provider and args.llm_advice:
        raise PipelineArgumentError(
            "--llm-provider and --llm-advice are mutually exclusive"
        )
    if args.llm_model and not args.llm_provider:
        raise PipelineArgumentError("--llm-model requires --llm-provider")
    if args.require_llm and not (args.llm_provider or args.llm_advice):
        raise PipelineArgumentError(
            "--require-llm requires --llm-provider or --llm-advice"
        )


def load_default_advisory_runner() -> Callable[..., Mapping[str, Any]]:
    """Import the optional advisory pipeline only after deterministic preflight."""
    from llm_pipeline import run_advisory_pipeline

    return run_advisory_pipeline


def load_offline_advice_bundle(path: str) -> dict[str, Any]:
    loaded = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("--llm-advice must contain a JSON object")
    return loaded


def normalize_advisory_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and detach the frozen advisory result before output mutation."""
    if not isinstance(result, Mapping):
        raise TypeError("advisory runner must return an object")
    if not isinstance(result.get("applied"), bool):
        raise ValueError("advisory result applied must be a boolean")
    normalized: dict[str, Any] = {"applied": result["applied"]}
    for _, key in LLM_ARTIFACTS:
        value = result.get(key)
        if not isinstance(value, Mapping):
            raise ValueError(f"advisory result {key} must be an object")
        normalized[key] = json.loads(
            json.dumps(
                dict(value),
                ensure_ascii=False,
                allow_nan=False,
            )
        )
    advice_by_course_id = result.get("advice_by_course_id")
    if not isinstance(advice_by_course_id, Mapping):
        raise ValueError("advisory result advice_by_course_id must be an object")
    normalized["advice_by_course_id"] = json.loads(
        json.dumps(
            dict(advice_by_course_id),
            ensure_ascii=False,
            allow_nan=False,
        )
    )
    return normalized


def advisory_result_is_applied(result: Mapping[str, Any]) -> bool:
    if result.get("applied") is not True:
        return False
    run_report = result.get("run_report")
    if not isinstance(run_report, Mapping):
        return False
    status = str(run_report.get("status", "")).strip().casefold()
    if status in LLM_ERROR_STATUSES:
        return False
    reason_code = str(run_report.get("reason_code", "")).strip()
    if reason_code in LLM_ERROR_REASON_CODES:
        return False
    reason_codes = run_report.get("reason_codes", [])
    if isinstance(reason_codes, list) and any(
        str(code) in LLM_ERROR_REASON_CODES for code in reason_codes
    ):
        return False
    return True


def advisory_failure_reason(result: Mapping[str, Any]) -> str:
    """Return one fixed, leak-safe reason for strict-mode diagnostics."""
    run_report = result.get("run_report")
    if not isinstance(run_report, Mapping):
        return "provider_failure"
    reason_codes = run_report.get("reason_codes")
    if isinstance(reason_codes, list):
        for reason in reason_codes:
            normalized = str(reason).strip()
            if (
                normalized in LLM_ERROR_REASON_CODES
                and normalized != "v0_4_fallback"
            ):
                return normalized
    reason_code = str(run_report.get("reason_code", "")).strip()
    if (
        reason_code in LLM_ERROR_REASON_CODES
        and reason_code != "v0_4_fallback"
    ):
        return reason_code
    return "provider_failure"


def advisory_failure_diagnostic(
    result: Mapping[str, Any],
) -> tuple[str | None, str | None, str | None]:
    """Return only allowlisted, value-free strict-mode diagnostics."""
    run_report = result.get("run_report")
    if not isinstance(run_report, Mapping):
        return None, None, None
    stage = run_report.get("failure_stage")
    detail = run_report.get("failure_detail_code")
    path = run_report.get("failure_path")
    return (
        stage if isinstance(stage, str) and stage in LLM_FAILURE_STAGES else None,
        (
            detail
            if isinstance(detail, str) and detail in LLM_FAILURE_DETAIL_CODES
            else None
        ),
        path if isinstance(path, str) and path in SAFE_FAILURE_PATHS else None,
    )


def fallback_advisory_result(*, mode: str, model: str) -> dict[str, Any]:
    """Return a leak-safe, explicit deterministic fallback artifact set."""
    public_mode = {
        "provider": "deepseek",
        "offline_advice": "offline",
    }.get(mode, mode)
    primary_reason = (
        "provider_failure"
        if public_mode == "deepseek"
        else "contract_rejected"
    )
    provider = (
        "deepseek"
        if public_mode == "deepseek"
        else "offline"
        if public_mode == "offline"
        else "none"
    )
    return {
        "applied": False,
        "catalog_digest": {},
        "intent": {
            "schema_version": "1.0",
            "status": "insufficient_evidence",
            "strategy_summary": "",
            "course_intents": [],
        },
        "match_report": {
            "schema_version": "1.0",
            "status": "no_match",
            "candidate_catalog_refs": [],
            "intents": [],
        },
        "advice": {
            "schema_version": "1.0",
            "status": "insufficient_evidence",
            "strategy_summary": "",
            "course_preferences": [],
        },
        "advice_by_course_id": {},
        "run_report": {
            "schema_version": "1.0",
            "status": "fallback",
            "mode": public_mode,
            "provider": provider,
            "model": model,
            "provider_alias": LLM_PROVIDER,
            "model_alias": model,
            "applied": False,
            "reason_code": "v0_4_fallback",
            "reason_codes": [primary_reason, "v0_4_fallback"],
            "call_count": 0,
            "retry_count": 0,
            "token_bucket": "unknown",
            "latency_bucket": "unknown",
            "completed_stages": [],
            "failure_stage": None,
            "failure_detail_code": None,
            "failure_path": None,
            "ranking_policy": "v0.4_deterministic",
        },
    }


def write_llm_artifacts(
    out_dir: Path,
    advisory_result: Mapping[str, Any],
) -> None:
    for filename, key in LLM_ARTIFACTS:
        (out_dir / filename).write_text(
            json.dumps(
                advisory_result[key],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


def llm_advisory_summary(
    advisory_result: Mapping[str, Any],
    *,
    applied: bool,
) -> dict[str, Any]:
    run_report = advisory_result["run_report"]
    provider = run_report.get("provider") or run_report.get("provider_alias") or ""
    model = run_report.get("model") or run_report.get("model_alias") or ""
    reason_codes = run_report.get("reason_codes")
    if not isinstance(reason_codes, list):
        reason_codes = []
    else:
        reason_codes = list(reason_codes)
    reason_code = run_report.get("reason_code")
    if reason_code and reason_code not in reason_codes:
        reason_codes.insert(0, reason_code)
    summary: dict[str, Any] = {
        "attempted": True,
        "applied": applied,
        "status": run_report.get("status")
        or ("applied" if applied else "fallback"),
        "provider": provider,
        "model": model,
        "reason_codes": json.loads(
            json.dumps(reason_codes, ensure_ascii=False, allow_nan=False)
        ),
        "ranking_policy": run_report.get("ranking_policy")
        or ("llm_advisory_v1" if applied else "v0.4_deterministic"),
        "advice_by_course_id": json.loads(
            json.dumps(
                advisory_result["advice_by_course_id"] if applied else {},
                ensure_ascii=False,
                allow_nan=False,
            )
        ),
    }
    for key in (
        "mode",
        "provider_alias",
        "model_alias",
        "reason_code",
        "failure_stage",
        "failure_detail_code",
        "failure_path",
    ):
        if key in run_report:
            summary[key] = json.loads(
                json.dumps(
                    run_report[key],
                    ensure_ascii=False,
                    allow_nan=False,
                )
            )
    return summary


def select_run_mode(args: argparse.Namespace) -> str:
    if args.limit < 1:
        raise PipelineArgumentError("--limit must be at least 1")
    source_values = (
        args.catalog,
        args.catalog_sheet,
        args.request,
        args.existing_schedule,
        args.existing_sheet,
        args.training_plan,
        args.training_plan_sheet,
        args.substitutions,
        args.transcript,
    )
    source_mode_requested = (
        any(value is not None for value in source_values)
        or request_cli.direct_request_flags_present(args)
    )
    if args.input and source_mode_requested:
        raise PipelineArgumentError(
            "normalized positional input is mutually exclusive with source-mode arguments"
        )
    if args.input:
        return "normalized"
    if not source_mode_requested:
        raise PipelineArgumentError(
            "provide normalized positional input or source mode with --catalog "
            "and a request target"
        )
    if not args.catalog:
        raise PipelineArgumentError("source mode requires --catalog")
    request_cli.validate_direct_request_args(args)
    if not args.request and not request_cli.direct_target_flags_present(args):
        raise PipelineArgumentError(
            "source mode without --request requires at least one target flag"
        )
    if args.existing_sheet and not args.existing_schedule:
        raise PipelineArgumentError(
            "--existing-sheet requires --existing-schedule"
        )
    if args.training_plan_sheet and not args.training_plan:
        raise PipelineArgumentError(
            "--training-plan-sheet requires --training-plan"
        )
    return "sources"


def load_planner_input(
    args: argparse.Namespace,
    run_mode: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    if run_mode == "normalized":
        loaded = planner_core.load_data(args.input)
        return loaded, normalized_input_report(loaded, args.input), None

    request_resolution = request_cli.resolve_request(args)
    if args.request and not request_resolution.overrides:
        loaded, source_report = _assemble_source_input(args, args.request)
    else:
        with tempfile.TemporaryDirectory(
            prefix="ustc-course-planner-request-"
        ) as temporary:
            materialized_request = Path(temporary) / "resolved-request.json"
            materialized_request.write_text(
                json.dumps(
                    request_resolution.request,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            loaded, source_report = _assemble_source_input(
                args,
                str(materialized_request),
            )
    source_report["sources"]["request"] = request_resolution.source_entry
    if args.training_plan:
        training_report = ingest_training_plan.load_training_plan_with_report(
            args.training_plan,
            sheet=args.training_plan_sheet,
        )
        loaded["training_requirements"] = training_report["requirements"]
        training_source = {
            "path": str(Path(args.training_plan).resolve()),
            "format": training_report["source_format"],
            "provided": True,
            "count": len(training_report["requirements"]),
            "available_sheets": list(training_report["available_sheets"]),
            "selected_sheet": training_report["selected_sheet"],
            "skipped_sheets": list(training_report["skipped_sheets"]),
            "warnings": list(training_report["warnings"]),
            "column_mapping": dict(training_report["column_mapping"]),
        }
    else:
        training_source = missing_training_source()
    return (
        loaded,
        source_input_report(
            source_report,
            training_source,
            transcript_explicitly_provided=args.transcript is not None,
        ),
        request_resolution.request,
    )


def _assemble_source_input(
    args: argparse.Namespace,
    request_path: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    return planner_sources.assemble_planner_input(
        args.catalog,
        request_path,
        args.existing_schedule,
        args.substitutions,
        args.transcript,
        catalog_sheet=args.catalog_sheet,
        existing_schedule_sheet=args.existing_sheet,
    )


def normalize_and_collect_errors(
    loaded: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    data, schema_errors = planner_schema.normalize_and_validate(loaded)
    errors = planner_schema.format_validation_errors(schema_errors)
    errors.extend(planner_core.validate_data(data))
    return data, errors


def normalized_input_report(
    loaded: dict[str, Any],
    input_path: str,
) -> dict[str, Any]:
    transcript_explicit = any(
        key in loaded for key in ("transcript", "completed_courses", "learned_courses")
    )
    return {
        "schema_version": "1.0",
        "run_mode": "normalized",
        "transcript_explicitly_provided": transcript_explicit,
        "source_counts": planner_collection_counts(loaded),
        "sources": {
            "normalized_input": {
                "path": str(Path(input_path).resolve()),
                "format": Path(input_path).suffix.lower().lstrip("."),
                "provided": True,
                "count": len(loaded),
                "available_sheets": [],
                "selected_sheet": None,
                "skipped_sheets": [],
                "warnings": [],
            }
        },
        "warnings": [],
    }


def source_input_report(
    source_report: dict[str, Any],
    training_source: dict[str, Any],
    *,
    transcript_explicitly_provided: bool,
) -> dict[str, Any]:
    original_sources = source_report["sources"]
    sources = {
        "request": original_sources["request"],
        "catalog": original_sources["catalog"],
        "existing_schedule": original_sources["existing_schedule"],
        "training_plan": training_source,
        "substitutions": original_sources["substitutions"],
        "transcript": original_sources["transcript"],
    }
    source_counts = source_report["source_counts"]
    counts = {
        "catalog": source_counts["catalog"],
        "existing_schedule": source_counts["existing_schedule"],
        "training_plan": training_source["count"],
        "substitutions": source_counts["substitutions"],
        "transcript": source_counts["transcript"],
    }
    return {
        "schema_version": "1.0",
        "run_mode": "sources",
        "transcript_explicitly_provided": transcript_explicitly_provided,
        "source_counts": counts,
        "sources": sources,
        "warnings": aggregate_source_warnings(sources),
    }


def planner_collection_counts(data: dict[str, Any]) -> dict[str, int]:
    transcript = None
    for key in ("transcript", "completed_courses", "learned_courses"):
        if key in data:
            transcript = data[key]
            break
    return {
        "catalog": list_count(data.get("candidate_courses")),
        "existing_schedule": list_count(data.get("existing_courses")),
        "training_plan": list_count(data.get("training_requirements")),
        "substitutions": list_count(data.get("substitution_relations")),
        "transcript": transcript_count(transcript),
    }


def list_count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def transcript_count(value: Any) -> int:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        for key in ("completed_courses", "learned_courses", "courses"):
            collection = value.get(key)
            if isinstance(collection, list):
                return len(collection)
    return 0


def missing_training_source() -> dict[str, Any]:
    return {
        "path": None,
        "format": None,
        "provided": False,
        "count": 0,
        "available_sheets": [],
        "selected_sheet": None,
        "skipped_sheets": [],
        "warnings": [],
        "column_mapping": {},
    }


def aggregate_source_warnings(
    sources: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    warnings = []
    for source_name, report in sources.items():
        for message in report.get("warnings", []):
            warnings.append({"source": source_name, "message": str(message)})
    return warnings


def print_errors(errors: list[str]) -> None:
    for error in errors:
        print(f"ERROR: {error}")


def prepare_paike_quality(
    data: dict[str, Any],
    *,
    paike_data: str | None,
    paike_url: str,
    refresh: bool,
) -> dict[str, Any]:
    downloaded_name = None
    downloaded_bytes = None
    if paike_data:
        paike_path = Path(paike_data)
        records = ingest_paike.load_paike_records(str(paike_path))
    else:
        with tempfile.TemporaryDirectory(prefix="ustc-course-planner-paike-") as tmp:
            paike_path = ingest_paike.download_paike_data(
                paike_url,
                Path(tmp),
                refresh=refresh,
            )
            records = ingest_paike.load_paike_records(str(paike_path))
            downloaded_name = paike_path.name
            downloaded_bytes = paike_path.read_bytes()
    return {
        "items": ingest_paike.build_quality_items(
            data.get("candidate_courses", []),
            records,
        ),
        "downloaded_name": downloaded_name,
        "downloaded_bytes": downloaded_bytes,
    }


def apply_paike_quality(
    data: dict[str, Any],
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    merged = json.loads(json.dumps(data, ensure_ascii=False))
    existing = [
        item
        for item in merged.get("course_quality_signals", [])
        if isinstance(item, dict) and item.get("source") != "paike"
    ]
    merged["course_quality_signals"] = existing + items
    return merged


def paike_quality_payload(
    items: list[dict[str, Any]],
    *,
    paike_data: str | None,
    paike_url: str,
) -> dict[str, Any]:
    return {
        "source": "paike",
        "source_url": "" if paike_data else paike_url,
        "source_project": "feixukeji/paike",
        "source_project_url": "https://github.com/feixukeji/paike",
        "generated_by": "ustc-course-planner/scripts/run_pipeline.py",
        "items": items,
    }


def merge_paike_quality(
    data: dict[str, Any],
    *,
    paike_data: str | None,
    paike_url: str,
    out_dir: Path,
    refresh: bool,
) -> dict[str, Any]:
    prepared = prepare_paike_quality(
        data,
        paike_data=paike_data,
        paike_url=paike_url,
        refresh=refresh,
    )
    if prepared["downloaded_bytes"] is not None:
        (out_dir / prepared["downloaded_name"]).write_bytes(
            prepared["downloaded_bytes"]
        )
    items = prepared["items"]

    quality_path = out_dir / "paike_quality.json"
    quality_path.write_text(
        json.dumps(
            paike_quality_payload(
                items,
                paike_data=paike_data,
                paike_url=paike_url,
            ),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return apply_paike_quality(data, items)


if __name__ == "__main__":
    raise SystemExit(main())

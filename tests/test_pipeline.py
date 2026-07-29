import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import run_pipeline


SOURCE_FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "source-assembly"
TRAINING_FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "training-plan"
SENSITIVE_FAILURE_TEXT = (
    "RAW_PROVIDER_RESPONSE "
    "https://api.deepseek.com/v1/chat/completions "
    "Authorization: Bearer synthetic-secret-value "
    "X-API-Key: synthetic-key-value "
    r"C:\Users\Anonymous\Desktop\provider-key.txt"
)
SENSITIVE_FAILURE_FRAGMENTS = (
    "raw_provider_response",
    "api.deepseek.com",
    "authorization",
    "synthetic-secret-value",
    "x-api-key",
    "synthetic-key-value",
    r"c:\users\anonymous\desktop",
)


class PipelineTests(unittest.TestCase):
    def test_help_defines_target_credits_as_final_total_including_existing_schedule(self):
        stdout = io.StringIO()

        with redirect_stdout(stdout):
            exit_code = run_pipeline.main(["--help"])

        help_text = stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertEqual(help_text.count("final-term total credits"), 4)
        self.assertIn("existing schedule", help_text)

    def test_pipeline_downloads_paike_merges_quality_and_renders_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            paike_source = tmp_path / "remote_paike_data.js"
            out_dir = tmp_path / "out"
            input_path.write_text(json.dumps(sample_input(), ensure_ascii=False), encoding="utf-8")
            paike_source.write_text(
                "window.courseRating = ["
                "{course_code:'TEST101', course_name:'交叉专题甲', teacher:'测试老师', rating:4.8, review_count:8},"
                "{course_code:'TEST102', course_name:'交叉专题乙', teacher:'测试老师', rating:9.4, review_count:10}"
                "];",
                encoding="utf-8",
            )

            exit_code = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(out_dir),
                    "--paike-url",
                    paike_source.as_uri(),
                    "--limit",
                    "1",
                ]
            )

            self.assertEqual(exit_code, 0)
            self.assertTrue((out_dir / "paike_data.js").exists())
            self.assertTrue((out_dir / "paike_quality.json").exists())
            normalized = json.loads((out_dir / "normalized_with_paike.json").read_text(encoding="utf-8"))
            self.assertEqual(normalized["schema_version"], "2.0")
            self.assertEqual(len(normalized["course_quality_signals"]), 2)
            audit = json.loads((out_dir / "degree_audit.json").read_text(encoding="utf-8"))
            self.assertEqual(audit["credit_accounting_policy"], "independent_requirements")
            self.assertEqual(audit["assessment"]["status"], "not_assessable")
            self.assertIsNone(audit["remaining_credits"])
            recommendations = json.loads((out_dir / "recommendations.json").read_text(encoding="utf-8"))
            self.assertIn("search_summary", recommendations)
            self.assertIn("constraints_summary", recommendations)
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertEqual(recommendations["versions"][0]["courses"][0]["id"], "STRONG-01")
            summary = (out_dir / "recommendation-summary.html").read_text(encoding="utf-8")
            self.assertIn('data-feasibility-status="feasible"', summary)
            self.assertIn('data-assessment-status="not_assessable"', summary)
            html = (out_dir / "version-001.html").read_text(encoding="utf-8")
            self.assertIn("推荐课表 Version 1", html)
            self.assertIn("总学分：2", html)
            self.assertIn("交叉专题乙", html)

            input_report = json.loads(
                (out_dir / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(input_report["run_mode"], "normalized")
            self.assertFalse(input_report["transcript_explicitly_provided"])
            self.assertEqual(input_report["source_counts"]["catalog"], 2)
            self.assertEqual(
                input_report["sources"]["normalized_input"]["path"],
                str(input_path.resolve()),
            )

    def test_pipeline_keeps_legal_infeasible_result_successful_and_renders_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            out_dir = tmp_path / "out"
            data = sample_input()
            data["settings"]["target_credits"] = {
                "min": 6,
                "preferred": 6,
                "max": 6,
            }
            input_path.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )

            exit_code = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(out_dir),
                    "--skip-paike",
                ]
            )

            self.assertEqual(exit_code, 0)
            recommendations = json.loads(
                (out_dir / "recommendations.json").read_text(encoding="utf-8")
            )
            self.assertEqual(recommendations["versions"], [])
            self.assertEqual(recommendations["feasibility"]["status"], "infeasible")
            self.assertIn(
                "target_credits_unreachable",
                recommendations["feasibility"]["reason_codes"],
            )
            self.assertFalse((out_dir / "version-001.html").exists())
            summary = (out_dir / "recommendation-summary.html").read_text(
                encoding="utf-8"
            )
            self.assertIn('data-feasibility-status="infeasible"', summary)
            self.assertIn("target_credits_unreachable", summary)
            self.assertIn("settings.target_credits", summary)

    def test_source_mode_minimal_and_full_reports_are_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            minimal_out = tmp_path / "minimal"
            full_out = tmp_path / "full"

            minimal_exit = run_pipeline.main(
                [
                    "--catalog",
                    str(SOURCE_FIXTURES / "catalog.json"),
                    "--request",
                    str(SOURCE_FIXTURES / "request.json"),
                    "--out-dir",
                    str(minimal_out),
                    "--skip-paike",
                ]
            )
            full_exit = run_pipeline.main(
                [
                    "--catalog",
                    str(SOURCE_FIXTURES / "catalog.json"),
                    "--request",
                    str(SOURCE_FIXTURES / "request.json"),
                    "--existing-schedule",
                    str(SOURCE_FIXTURES / "existing.json"),
                    "--training-plan",
                    str(TRAINING_FIXTURES / "plan.json"),
                    "--substitutions",
                    str(SOURCE_FIXTURES / "substitutions.yaml"),
                    "--transcript",
                    str(SOURCE_FIXTURES / "transcript.json"),
                    "--out-dir",
                    str(full_out),
                    "--skip-paike",
                ]
            )

            self.assertEqual(minimal_exit, 0)
            self.assertEqual(full_exit, 0)
            minimal_report = json.loads(
                (minimal_out / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(minimal_report["run_mode"], "sources")
            self.assertFalse(minimal_report["transcript_explicitly_provided"])
            self.assertEqual(
                list(minimal_report["sources"]),
                [
                    "request",
                    "catalog",
                    "existing_schedule",
                    "training_plan",
                    "substitutions",
                    "transcript",
                ],
            )
            self.assertEqual(minimal_report["source_counts"]["training_plan"], 0)
            full_report = json.loads(
                (full_out / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertTrue(full_report["transcript_explicitly_provided"])
            self.assertEqual(full_report["source_counts"]["existing_schedule"], 1)
            self.assertEqual(full_report["source_counts"]["training_plan"], 2)
            self.assertEqual(full_report["source_counts"]["substitutions"], 1)
            self.assertEqual(
                full_report["sources"]["training_plan"]["column_mapping"],
                {},
            )

    def test_source_mode_forwards_all_three_sheet_parameters(self):
        assembled = sample_input()
        request_path = str(SOURCE_FIXTURES / "request.json")
        assembly_report = {
            "source_counts": {
                "catalog": 2,
                "existing_schedule": 0,
                "substitutions": 0,
                "transcript": 0,
            },
            "sources": {
                "request": source_entry("request.json", "json", count=4),
                "catalog": source_entry(
                    "catalog.xlsx",
                    "xlsx",
                    count=2,
                    selected_sheet="Catalog",
                ),
                "existing_schedule": source_entry(
                    "existing.xlsx",
                    "xlsx",
                    selected_sheet="Existing",
                ),
                "substitutions": source_entry(None, None, provided=False),
                "transcript": source_entry(None, None, provided=False),
            },
            "warnings": [],
        }
        training_report = {
            "requirements": [],
            "source_format": "xlsx",
            "available_sheets": ["Training"],
            "selected_sheet": "Training",
            "skipped_sheets": [],
            "warnings": [],
            "column_mapping": {"requirement_type": "type"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            with mock.patch.object(
                run_pipeline.planner_sources,
                "assemble_planner_input",
                return_value=(assembled, assembly_report),
            ) as assemble, mock.patch.object(
                run_pipeline.ingest_training_plan,
                "load_training_plan_with_report",
                return_value=training_report,
            ) as load_training:
                exit_code = run_pipeline.main(
                    [
                        "--catalog",
                        "catalog.xlsx",
                        "--catalog-sheet",
                        "Catalog",
                        "--request",
                        request_path,
                        "--existing-schedule",
                        "existing.xlsx",
                        "--existing-sheet",
                        "Existing",
                        "--training-plan",
                        "training.xlsx",
                        "--training-plan-sheet",
                        "Training",
                        "--out-dir",
                        str(out_dir),
                        "--skip-paike",
                    ]
                )

            self.assertEqual(exit_code, 0)
            assemble.assert_called_once_with(
                "catalog.xlsx",
                request_path,
                "existing.xlsx",
                None,
                None,
                catalog_sheet="Catalog",
                existing_schedule_sheet="Existing",
            )
            load_training.assert_called_once_with(
                "training.xlsx",
                sheet="Training",
            )
            report = json.loads(
                (out_dir / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                report["sources"]["training_plan"]["selected_sheet"],
                "Training",
            )
            self.assertEqual(
                report["sources"]["training_plan"]["column_mapping"],
                {"requirement_type": "type"},
            )

    def test_transcript_missing_and_explicit_empty_are_distinct_in_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing_input = tmp_path / "missing.json"
            explicit_input = tmp_path / "explicit.json"
            missing_input.write_text(json.dumps(sample_input()), encoding="utf-8")
            explicit = sample_input()
            explicit["learned_courses"] = []
            explicit_input.write_text(json.dumps(explicit), encoding="utf-8")

            self.assertEqual(
                run_pipeline.main(
                    [
                        str(missing_input),
                        "--out-dir",
                        str(tmp_path / "missing-out"),
                        "--skip-paike",
                    ]
                ),
                0,
            )
            self.assertEqual(
                run_pipeline.main(
                    [
                        str(explicit_input),
                        "--out-dir",
                        str(tmp_path / "explicit-out"),
                        "--skip-paike",
                    ]
                ),
                0,
            )

            missing_report = json.loads(
                (tmp_path / "missing-out" / "input-report.json").read_text(
                    encoding="utf-8"
                )
            )
            explicit_report = json.loads(
                (tmp_path / "explicit-out" / "input-report.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertFalse(missing_report["transcript_explicitly_provided"])
            self.assertTrue(explicit_report["transcript_explicitly_provided"])
            self.assertEqual(explicit_report["source_counts"]["transcript"], 0)

    def test_invalid_inputs_return_nonzero_without_creating_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            normalized = tmp_path / "normalized.json"
            normalized.write_text("{invalid", encoding="utf-8")
            normalized_out = tmp_path / "normalized-out"
            self.assertNotEqual(
                run_pipeline.main(
                    [
                        str(normalized),
                        "--out-dir",
                        str(normalized_out),
                        "--skip-paike",
                    ]
                ),
                0,
            )
            self.assertFalse(normalized_out.exists())

            overreach_request = tmp_path / "overreach.json"
            overreach_request.write_text(
                json.dumps(
                    {
                        "settings": {
                            "target_credits": {
                                "min": 2,
                                "preferred": 2,
                                "max": 2,
                            }
                        },
                        "candidate_courses": [],
                    }
                ),
                encoding="utf-8",
            )
            overreach_out = tmp_path / "overreach-out"
            self.assertNotEqual(
                run_pipeline.main(
                    [
                        "--catalog",
                        str(SOURCE_FIXTURES / "catalog.json"),
                        "--request",
                        str(overreach_request),
                        "--out-dir",
                        str(overreach_out),
                        "--skip-paike",
                    ]
                ),
                0,
            )
            self.assertFalse(overreach_out.exists())

            missing_target = tmp_path / "missing-target.json"
            missing_target.write_text(
                json.dumps({"settings": {"target_credits": {}}}),
                encoding="utf-8",
            )
            missing_target_out = tmp_path / "missing-target-out"
            self.assertNotEqual(
                run_pipeline.main(
                    [
                        "--catalog",
                        str(SOURCE_FIXTURES / "catalog.json"),
                        "--request",
                        str(missing_target),
                        "--out-dir",
                        str(missing_target_out),
                        "--skip-paike",
                    ]
                ),
                0,
            )
            self.assertFalse(missing_target_out.exists())

            mixed_out = tmp_path / "mixed-out"
            self.assertNotEqual(
                run_pipeline.main(
                    [
                        str(normalized),
                        "--catalog",
                        str(SOURCE_FIXTURES / "catalog.json"),
                        "--request",
                        str(SOURCE_FIXTURES / "request.json"),
                        "--out-dir",
                        str(mixed_out),
                        "--skip-paike",
                    ]
                ),
                0,
            )
            self.assertFalse(mixed_out.exists())

    def test_llm_flag_dependencies_fail_before_output_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            advice_path = tmp_path / "advice.json"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            advice_path.write_text("{}", encoding="utf-8")
            invalid_argument_sets = [
                [
                    "--llm-provider",
                    "deepseek",
                    "--llm-advice",
                    str(advice_path),
                ],
                ["--llm-model", "deepseek-v4-pro"],
                ["--require-llm"],
                ["--llm-provider", "unsupported"],
                ["--llm-provider", "deepseek_official"],
                [
                    "--llm-provider",
                    "deepseek",
                    "--llm-model",
                    "unsupported",
                ],
            ]

            for index, arguments in enumerate(invalid_argument_sets):
                with self.subTest(arguments=arguments):
                    out_dir = tmp_path / f"invalid-llm-{index}"
                    exit_code = run_pipeline.main(
                        [
                            str(input_path),
                            "--out-dir",
                            str(out_dir),
                            "--skip-paike",
                            *arguments,
                        ]
                    )
                    self.assertNotEqual(exit_code, 0)
                    self.assertFalse(out_dir.exists())

    def test_disabled_mode_is_byte_compatible_and_never_calls_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            out_dir = tmp_path / "out"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            runner = mock.Mock(side_effect=AssertionError("runner must stay disabled"))

            exit_code = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(out_dir),
                    "--skip-paike",
                ],
                advisory_runner=runner,
            )

            self.assertEqual(exit_code, 0)
            runner.assert_not_called()
            for filename, _ in run_pipeline.LLM_ARTIFACTS:
                self.assertFalse((out_dir / filename).exists())
            normalized = json.loads(
                (out_dir / "normalized_with_paike.json").read_text(
                    encoding="utf-8"
                )
            )
            expected = run_pipeline.planner_core.generate_recommendation_result(
                normalized,
                limit=3,
            )
            recommendations_path = out_dir / "recommendations.json"
            self.assertEqual(
                recommendations_path.read_text(encoding="utf-8"),
                json.dumps(expected, ensure_ascii=False, indent=2),
            )
            self.assertNotIn(
                "llm_advisory",
                json.loads(recommendations_path.read_text(encoding="utf-8")),
            )

    def test_public_deepseek_provider_writes_artifacts_and_forwards_advice(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            out_dir = tmp_path / "out"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            captured = {}

            def fake_runner(
                planner_input,
                audit,
                *,
                mode,
                model,
                offline_bundle=None,
                env=None,
                request_fn=None,
            ):
                captured.update(
                    {
                        "schema_version": planner_input.get("schema_version"),
                        "audit_status": audit["assessment"]["status"],
                        "mode": mode,
                        "model": model,
                        "offline_bundle": offline_bundle,
                    }
                )
                return fake_advisory_result(
                    applied=True,
                    mode=mode,
                    model=model,
                )

            original_solver = (
                run_pipeline.planner_core.generate_recommendation_result
            )
            original_renderer = run_pipeline.render_timetable.render_html
            with mock.patch.object(
                run_pipeline.planner_core,
                "generate_recommendation_result",
                wraps=original_solver,
            ) as solver, mock.patch.object(
                run_pipeline.render_timetable,
                "render_html",
                wraps=original_renderer,
            ) as detail_renderer:
                exit_code = run_pipeline.main(
                    [
                        str(input_path),
                        "--out-dir",
                        str(out_dir),
                        "--skip-paike",
                        "--llm-provider",
                        "deepseek",
                        "--llm-model",
                        "deepseek-v4-pro",
                    ],
                    advisory_runner=fake_runner,
                )

            self.assertEqual(exit_code, 0)
            self.assertEqual(
                captured,
                {
                    "schema_version": "2.0",
                    "audit_status": "not_assessable",
                    "mode": "deepseek",
                    "model": "deepseek-v4-pro",
                    "offline_bundle": None,
                },
            )
            solver.assert_called_once()
            self.assertEqual(
                solver.call_args.kwargs["validated_advice_by_course_id"],
                {
                    "WEAK-01": {
                        "priority": "must_consider",
                        "utility_score": 95,
                    }
                },
            )
            for filename, _ in run_pipeline.LLM_ARTIFACTS:
                self.assertTrue((out_dir / filename).exists())
            recommendations = json.loads(
                (out_dir / "recommendations.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                recommendations["llm_advisory"],
                {
                    "attempted": True,
                    "applied": True,
                    "status": "completed",
                    "provider": "deepseek",
                    "model": "deepseek-v4-pro",
                    "advice_by_course_id": {
                        "WEAK-01": {
                            "priority": "must_consider",
                            "utility_score": 95,
                        }
                    },
                    "mode": "deepseek",
                    "provider_alias": "deepseek",
                    "model_alias": "deepseek-v4-pro",
                    "reason_code": "completed",
                    "reason_codes": ["completed"],
                    "ranking_policy": "llm_advisory_v1",
                },
            )
            self.assertGreater(detail_renderer.call_count, 0)
            for detail_call in detail_renderer.call_args_list:
                self.assertEqual(
                    detail_call.kwargs["llm_advisory"],
                    recommendations["llm_advisory"],
                )

    def test_provider_defaults_model_and_offline_passes_loaded_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            calls = []

            def fake_runner(
                planner_input,
                audit,
                *,
                mode,
                model,
                offline_bundle=None,
                env=None,
                request_fn=None,
            ):
                calls.append(
                    {
                        "mode": mode,
                        "model": model,
                        "offline_bundle": offline_bundle,
                    }
                )
                return fake_advisory_result(
                    applied=True,
                    mode=mode,
                    model=model,
                )

            provider_exit = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(tmp_path / "provider"),
                    "--skip-paike",
                    "--llm-provider",
                    "deepseek",
                ],
                advisory_runner=fake_runner,
            )
            bundle = {"schema_version": "1.0", "advice": {"status": "advised"}}
            bundle_path = tmp_path / "offline.json"
            bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
            offline_exit = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(tmp_path / "offline"),
                    "--skip-paike",
                    "--llm-advice",
                    str(bundle_path),
                ],
                advisory_runner=fake_runner,
            )

            self.assertEqual(provider_exit, 0)
            self.assertEqual(offline_exit, 0)
            self.assertEqual(
                calls,
                [
                    {
                        "mode": "deepseek",
                        "model": "deepseek-v4-flash",
                        "offline_bundle": None,
                    },
                    {
                        "mode": "offline",
                        "model": "deepseek-v4-flash",
                        "offline_bundle": bundle,
                    },
                ],
            )

    def test_require_llm_rejects_non_applied_result_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            non_applied = fake_advisory_result(
                applied=False,
                mode="deepseek",
                model="deepseek-v4-flash",
            )
            error = fake_advisory_result(
                applied=True,
                mode="deepseek",
                model="deepseek-v4-flash",
            )
            error["run_report"]["status"] = "error"

            for label, result in (
                ("non-applied", non_applied),
                ("error", error),
            ):
                with self.subTest(label=label):
                    out_dir = tmp_path / label
                    exit_code = run_pipeline.main(
                        [
                            str(input_path),
                            "--out-dir",
                            str(out_dir),
                            "--skip-paike",
                            "--llm-provider",
                            "deepseek",
                            "--require-llm",
                        ],
                        advisory_runner=lambda *args, result=result, **kwargs: result,
                    )

                    self.assertNotEqual(exit_code, 0)
                    self.assertFalse(out_dir.exists())

    def test_strict_provider_and_offline_failures_emit_one_safe_causal_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")
            malformed_bundle = tmp_path / "malformed-offline.json"
            malformed_bundle.write_text(
                SENSITIVE_FAILURE_TEXT,
                encoding="utf-8",
            )
            provider_runner = mock.Mock(
                side_effect=RuntimeError(SENSITIVE_FAILURE_TEXT)
            )
            offline_runner = mock.Mock(
                side_effect=AssertionError("malformed bundle must fail first")
            )
            cases = (
                (
                    "provider",
                    [
                        "--llm-provider",
                        "deepseek",
                    ],
                    provider_runner,
                    "provider_failure",
                ),
                (
                    "offline",
                    [
                        "--llm-advice",
                        str(malformed_bundle),
                    ],
                    offline_runner,
                    "contract_rejected",
                ),
            )

            for label, mode_arguments, runner, expected_code in cases:
                with self.subTest(mode=label):
                    out_dir = tmp_path / f"strict-{label}"
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        exit_code = run_pipeline.main(
                            [
                                str(input_path),
                                "--out-dir",
                                str(out_dir),
                                "--skip-paike",
                                "--require-llm",
                                *mode_arguments,
                            ],
                            advisory_runner=runner,
                        )

                    self.assertEqual(exit_code, 1)
                    self.assertFalse(out_dir.exists())
                    self.assertIn(
                        expected_code,
                        run_pipeline.LLM_ERROR_REASON_CODES,
                    )
                    self.assertEqual(
                        stdout.getvalue(),
                        "",
                    )
                    self.assertEqual(
                        stderr.getvalue(),
                        "ERROR: required LLM advisory was not applied "
                        f"(reason={expected_code}; stage=none; "
                        "detail=none; path=none)\n",
                    )
                    combined = (
                        stdout.getvalue() + stderr.getvalue()
                    ).casefold()
                    self.assertEqual(
                        sum(
                            combined.count(f"reason={code}")
                            for code in run_pipeline.LLM_ERROR_REASON_CODES
                        ),
                        1,
                    )
                    for fragment in SENSITIVE_FAILURE_FRAGMENTS:
                        self.assertNotIn(fragment, combined)

            provider_runner.assert_called_once()
            offline_runner.assert_not_called()

    def test_strict_failure_emits_only_allowlisted_stage_detail_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")

            cases = (
                (
                    "safe",
                    "intent",
                    "enum_mismatch",
                    "/course_intents/*/priority",
                    "intent",
                    "enum_mismatch",
                    "/course_intents/*/priority",
                ),
                (
                    "unsafe",
                    "provider-secret",
                    "raw-secret",
                    "/course_intents/actual-secret/priority",
                    None,
                    None,
                    None,
                ),
            )
            for (
                label,
                stage,
                detail,
                path,
                expected_stage,
                expected_detail,
                expected_path,
            ) in cases:
                with self.subTest(label=label):
                    result = fake_advisory_result(
                        applied=False,
                        mode="deepseek",
                        model="deepseek-v4-flash",
                    )
                    result["run_report"].update(
                        {
                            "reason_codes": [
                                "schema_rejected",
                                "v0_4_fallback",
                            ],
                            "failure_stage": stage,
                            "failure_detail_code": detail,
                            "failure_path": path,
                        }
                    )
                    out_dir = tmp_path / label
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        exit_code = run_pipeline.main(
                            [
                                str(input_path),
                                "--out-dir",
                                str(out_dir),
                                "--skip-paike",
                                "--llm-provider",
                                "deepseek",
                                "--require-llm",
                            ],
                            advisory_runner=lambda *args, result=result, **kwargs: result,
                        )

                    self.assertEqual(exit_code, 1)
                    self.assertFalse(out_dir.exists())
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertEqual(
                        stderr.getvalue(),
                        "ERROR: required LLM advisory was not applied "
                        "(reason=schema_rejected; "
                        f"stage={expected_stage or 'none'}; "
                        f"detail={expected_detail or 'none'}; "
                        f"path={expected_path or 'none'})\n",
                    )
                    self.assertNotIn("provider-secret", stderr.getvalue())
                    self.assertNotIn("raw-secret", stderr.getvalue())
                    self.assertNotIn("actual-secret", stderr.getvalue())

    def test_non_strict_runner_failure_writes_fallback_and_deterministic_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            out_dir = tmp_path / "out"
            input_path.write_text(json.dumps(sample_input()), encoding="utf-8")

            def failing_runner(*args, **kwargs):
                raise RuntimeError("synthetic provider failure")

            exit_code = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(out_dir),
                    "--skip-paike",
                    "--llm-provider",
                    "deepseek",
                ],
                advisory_runner=failing_runner,
            )

            self.assertEqual(exit_code, 0)
            for filename, _ in run_pipeline.LLM_ARTIFACTS:
                self.assertTrue((out_dir / filename).exists())
            report = json.loads(
                (out_dir / "llm-run-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(report["status"], "fallback")
            self.assertEqual(report["reason_code"], "v0_4_fallback")
            self.assertEqual(
                report["reason_codes"],
                ["provider_failure", "v0_4_fallback"],
            )
            recommendations = json.loads(
                (out_dir / "recommendations.json").read_text(encoding="utf-8")
            )
            self.assertFalse(recommendations["llm_advisory"]["applied"])
            summary = recommendations.pop("llm_advisory")
            self.assertEqual(
                summary["ranking_policy"], "v0.4_deterministic"
            )
            normalized = json.loads(
                (out_dir / "normalized_with_paike.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                recommendations,
                run_pipeline.planner_core.generate_recommendation_result(
                    normalized,
                    limit=3,
                ),
            )


def sample_input():
    base_candidate = {
        "class_code": "01",
        "teacher": "测试老师",
        "credits": 2,
        "hours": 40,
        "course_type": "interest",
        "campus": "west",
        "location": "3A101",
        "meetings": [
            {"weekday": 7, "periods": [3, 4], "weeks": [1, 2, 3], "location": "3A101", "campus": "west"}
        ],
        "source": "catalog",
        "confidence": "high",
    }
    return {
        "student_profile": {"primary_plan": {}, "additional_plans": []},
        "existing_courses": [],
        "candidate_courses": [
            {**base_candidate, "id": "WEAK-01", "course_code": "TEST101", "course_name": "交叉专题甲"},
            {**base_candidate, "id": "STRONG-01", "course_code": "TEST102", "course_name": "交叉专题乙"},
        ],
        "training_requirements": [],
        "substitution_relations": [],
        "preferences": {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
        "settings": {
            "allow_conflicts": True,
            "high_tech_adjacent_transfer": "ban",
            "heavy_credit_threshold": 24,
            "target_credits": {"min": 2, "preferred": 2, "max": 2},
        },
    }


def fake_advisory_result(*, applied, mode, model):
    status = "completed" if applied else "fallback"
    provider = (
        "deepseek"
        if mode in {"deepseek", "provider"}
        else "offline"
        if mode in {"offline", "offline_advice"}
        else "none"
    )
    root_reason = "provider_failure" if provider == "deepseek" else "contract_rejected"
    return {
        "applied": applied,
        "catalog_digest": {
            "schema_version": "1.0",
            "courses": [],
        },
        "intent": {
            "schema_version": "1.0",
            "status": "advised" if applied else "insufficient_evidence",
            "strategy_summary": "",
            "course_intents": [],
        },
        "match_report": {
            "schema_version": "1.0",
            "status": "matched" if applied else "no_match",
            "candidate_catalog_refs": [],
            "intents": [],
        },
        "advice": {
            "schema_version": "1.0",
            "status": "advised" if applied else "insufficient_evidence",
            "strategy_summary": "",
            "course_preferences": [],
        },
        "advice_by_course_id": (
            {
                "WEAK-01": {
                    "priority": "must_consider",
                    "utility_score": 95,
                }
            }
            if applied
            else {}
        ),
        "run_report": {
            "schema_version": "1.0",
            "status": status,
            "mode": mode,
            "provider": provider,
            "model": model,
            "provider_alias": "deepseek",
            "model_alias": model,
            "applied": applied,
            "reason_code": "completed" if applied else "v0_4_fallback",
            "reason_codes": (
                ["completed"]
                if applied
                else [root_reason, "v0_4_fallback"]
            ),
            "ranking_policy": (
                "llm_advisory_v1"
                if applied
                else "v0.4_deterministic"
            ),
        },
    }


def source_entry(
    path,
    source_format,
    *,
    provided=True,
    count=0,
    selected_sheet=None,
):
    return {
        "path": path,
        "format": source_format,
        "provided": provided,
        "count": count,
        "available_sheets": [] if selected_sheet is None else [selected_sheet],
        "selected_sheet": selected_sheet,
        "skipped_sheets": [],
        "warnings": [],
    }


if __name__ == "__main__":
    unittest.main()

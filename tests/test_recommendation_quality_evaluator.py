import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import evaluate_recommendation_quality as evaluator


COURSES = {
    "C1": "CAT-000000000001",
    "C2": "CAT-000000000002",
    "C3": "CAT-000000000003",
    "C0": "CAT-000000000000",
}


class FakePipelineRunner:
    def __init__(
        self,
        *,
        baseline_selection=None,
        llm_selections=None,
        failure=None,
        feasibility="feasible",
        recalled=("C1", "C2"),
    ):
        self.baseline_selection = baseline_selection or ["C3"]
        self.llm_selections = llm_selections or [["C1", "C2"]]
        self.failure = failure
        self.feasibility = feasibility
        self.recalled = list(recalled)
        self.calls = []

    def __call__(self, command, *, cwd, env):
        command = list(command)
        self.calls.append(
            {
                "command": command,
                "cwd": Path(cwd),
                "has_key": bool(env.get("DEEPSEEK_API_KEY")),
            }
        )
        out_dir = Path(command[command.index("--out-dir") + 1])
        if "--llm-provider" in command:
            kind = "deepseek"
        elif "--llm-advice" in command:
            kind = "offline"
        else:
            kind = "baseline"
        repeat = int(out_dir.name)
        if self.failure is not None:
            failed = self.failure(kind, repeat)
            if failed is not None:
                return subprocess.CompletedProcess(
                    command,
                    failed[0],
                    stdout=failed[1],
                    stderr=failed[2],
                )
        if kind == "baseline":
            selected = self.baseline_selection
        else:
            selected = self.llm_selections[
                min(repeat - 1, len(self.llm_selections) - 1)
            ]
        self._write_output(
            out_dir,
            selected=selected,
            llm=kind != "baseline",
        )
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="pipeline completed but raw text is not retained",
            stderr="",
        )

    def _write_output(self, out_dir, *, selected, llm):
        out_dir.mkdir(parents=True, exist_ok=True)
        candidates = [
            {
                "id": f"{code}-01",
                "course_code": code,
                "base_course_code": code,
                "credits": 2,
                "campus": "west",
                "meetings": [],
            }
            for code in COURSES
        ]
        self._write_json(
            out_dir / "normalized_with_paike.json",
            {
                "candidate_courses": candidates,
                "existing_courses": [],
                "settings": {
                    "target_credits": {
                        "min": 0,
                        "preferred": 4,
                        "max": 8,
                    },
                    "allow_conflicts": False,
                },
                "constraints": {
                    "must_include": [],
                    "must_exclude": [],
                    "allowed_campuses": ["west"],
                    "avoid_time_windows": [],
                },
            },
        )
        versions = []
        if self.feasibility == "feasible":
            versions = [
                {
                    "courses": [
                        {
                            "id": f"{code}-01",
                            "course_code": code,
                            "base_course_code": code,
                        }
                        for code in selected
                    ],
                    "selected_course_ids": [
                        f"{code}-01" for code in selected
                    ],
                }
            ]
        recommendations = {
            "versions": versions,
            "feasibility": {
                "status": self.feasibility,
                "reason_codes": [],
                "relaxation_suggestions": [],
            },
        }
        if llm:
            recommendations["llm_advisory"] = {
                "attempted": True,
                "applied": True,
                "ranking_policy": "llm_advisory_v1",
                "advice_by_course_id": {
                    f"{code}-01": {
                        "catalog_ref": COURSES[code],
                        "priority": "prefer",
                        "utility_score": 80,
                        "confidence": "high",
                        "reasons": [
                            {
                                "type": "intent_alignment",
                                "message": "Synthetic grounded reason.",
                                "evidence_refs": [
                                    "request:preferences",
                                    f"catalog:{COURSES[code]}",
                                ],
                            }
                        ],
                    }
                    for code in selected
                },
            }
        self._write_json(out_dir / "recommendations.json", recommendations)
        self._write_json(out_dir / "degree_audit.json", {})
        links = "".join(
            f'<a href="version-{index:03d}.html">version</a>'
            for index in range(1, len(versions) + 1)
        )
        (out_dir / "recommendation-summary.html").write_text(
            f"<html><body>{links}</body></html>",
            encoding="utf-8",
        )
        for index in range(1, len(versions) + 1):
            (out_dir / f"version-{index:03d}.html").write_text(
                "<html><body>synthetic schedule</body></html>",
                encoding="utf-8",
            )
        if llm:
            digest_courses = [
                {
                    "catalog_ref": catalog_ref,
                    "course_code": code,
                    "section_ids": [f"{code}-01"],
                }
                for code, catalog_ref in COURSES.items()
            ]
            self._write_json(
                out_dir / "catalog-digest.json",
                {
                    "schema_version": "1.0",
                    "courses": digest_courses,
                },
            )
            self._write_json(
                out_dir / "llm-intent.json",
                {
                    "schema_version": "1.0",
                    "status": "advised",
                    "course_intents": [],
                },
            )
            candidate_refs = [COURSES[code] for code in self.recalled]
            self._write_json(
                out_dir / "llm-match-report.json",
                {
                    "schema_version": "1.0",
                    "candidate_catalog_refs": candidate_refs,
                    "intents": [],
                },
            )
            preferences = [
                {
                    "catalog_ref": COURSES[code],
                    "priority": "prefer",
                    "utility_score": 80,
                    "confidence": "high",
                    "reasons": [
                        {
                            "type": "intent_alignment",
                            "message": "Synthetic grounded reason.",
                            "evidence_refs": [
                                "request:preferences",
                                f"catalog:{COURSES[code]}",
                            ],
                        }
                    ],
                }
                for code in selected
                if code in self.recalled
            ]
            self._write_json(
                out_dir / "llm-advice.json",
                {
                    "schema_version": "1.0",
                    "status": "advised",
                    "course_preferences": preferences,
                },
            )
            self._write_json(
                out_dir / "llm-run-report.json",
                {
                    "schema_version": "1.0",
                    "status": "completed",
                    "applied": True,
                },
            )

    @staticmethod
    def _write_json(path, value):
        path.write_text(
            json.dumps(value, ensure_ascii=False),
            encoding="utf-8",
        )


class RecommendationQualityEvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.suite_path = self._write_suite()
        self.provider_acceptance = mock.patch.object(
            evaluator,
            "_provider_acceptance",
            return_value=True,
        )
        self.provider_acceptance.start()

    def tearDown(self):
        self.provider_acceptance.stop()
        self.temporary.cleanup()

    def test_load_suite_strictly_validates_fields_paths_and_gold(self):
        suite = evaluator.load_suite(self.suite_path)
        self.assertEqual(suite["suite_id"], "synthetic-quality")
        self.assertEqual(suite["cases"][0]["course_weights"]["C1"], 3)
        self.assertEqual(suite["cases"][0]["expected_llm_outcome"], "applied")

        payload = json.loads(self.suite_path.read_text(encoding="utf-8"))
        payload["unknown"] = True
        invalid = self.root / "unknown.json"
        invalid.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(
            evaluator.EvaluationError,
            "suite_fields_invalid",
        ):
            evaluator.load_suite(invalid)

        payload.pop("unknown")
        payload["cases"][0]["catalog"] = str(
            (self.root / "catalog.xlsx").resolve()
        )
        invalid.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(
            evaluator.EvaluationError,
            "case_input_path_absolute",
        ):
            evaluator.load_suite(invalid)

        payload["cases"][0]["catalog"] = "catalog.xlsx"
        payload["cases"][0]["course_weights"]["C1"] = 4
        invalid.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(
            evaluator.EvaluationError,
            "course_weight_invalid",
        ):
            evaluator.load_suite(invalid)

    def test_loads_frozen_v052_quality_suite(self):
        suite = evaluator.load_suite(
            SKILL_ROOT
            / "tests"
            / "fixtures"
            / "v052-quality"
            / "suite.json"
        )
        self.assertEqual(suite["suite_id"], "v052-quality-20260729")
        self.assertEqual(len(suite["cases"]), 8)
        self.assertEqual(
            {case["split"] for case in suite["cases"]},
            {"development", "locked"},
        )
        self.assertEqual(
            sum(
                case["expected_llm_outcome"] == "strict_no_match"
                for case in suite["cases"]
            ),
            1,
        )

    def test_frozen_exact_target_case_runs_public_offline_pipeline(self):
        suite = evaluator.load_suite(
            SKILL_ROOT
            / "tests"
            / "fixtures"
            / "v052-quality"
            / "suite.json"
        )
        suite["cases"] = [suite["cases"][0]]
        results = evaluator.run_evaluation(
            suite,
            mode="offline",
            repeats=1,
            runs_root=self.root / "real-exact-target-runs",
            env={},
        )
        self.assertEqual(results["status"], "completed")
        self.assertEqual(
            results["cases"][0]["baseline"]["runs"][0]["status"],
            "completed",
        )
        llm_run = results["cases"][0]["llm"]["runs"][0]
        self.assertEqual(llm_run["status"], "completed")
        if not llm_run["hard_checks"]["no_sensitive_leak"]:
            matches = []
            for path in (self.root / "real-exact-target-runs").rglob("*"):
                if not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                for pattern in evaluator.SECRET_PATTERNS:
                    match = pattern.search(text)
                    if match:
                        matches.append((path.name, match.group(0)))
            self.fail(f"unexpected leak matches: {matches}")
        self.assertTrue(
            llm_run["hard_checks"]["forbidden_courses_absent"],
            llm_run,
        )
        self.assertTrue(all(llm_run["hard_checks"].values()), llm_run)
        self.assertEqual(llm_run["required_recall_hits"], 2)

    def test_infeasible_runs_do_not_receive_a_fabricated_utility_score(self):
        suite = evaluator.load_suite(self.suite_path)
        case = suite["cases"][0]
        case["expected_feasibility"] = "infeasible"
        runner = FakePipelineRunner(feasibility="infeasible")
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            results = evaluator.run_evaluation(
                suite,
                mode="offline",
                repeats=2,
                runs_root=self.root / "infeasible-runs",
                runner=runner,
                env={},
            )

        result = results["cases"][0]
        self.assertIsNone(
            result["baseline"]["runs"][0]["normalized_utility"]
        )
        self.assertTrue(
            all(
                run["normalized_utility"] is None
                for run in result["llm"]["runs"]
            )
        )
        self.assertIsNone(
            result["metrics"]["baseline_normalized_utility"]
        )
        self.assertIsNone(
            result["metrics"]["llm_mean_normalized_utility"]
        )
        self.assertIsNone(result["metrics"]["utility_delta"])

    def test_baseline_offline_and_compare_build_public_commands_without_secret(self):
        suite = evaluator.load_suite(self.suite_path)
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            baseline_runner = FakePipelineRunner()
            baseline = evaluator.run_evaluation(
                suite,
                mode="baseline",
                repeats=9,
                runs_root=self.root / "baseline-runs",
                runner=baseline_runner,
                env={"DEEPSEEK_API_KEY": "secret-value-not-a-real-key"},
            )
            offline_runner = FakePipelineRunner()
            offline = evaluator.run_evaluation(
                suite,
                mode="offline",
                repeats=2,
                runs_root=self.root / "offline-runs",
                runner=offline_runner,
                env={"DEEPSEEK_API_KEY": "secret-value-not-a-real-key"},
            )
            compare_runner = FakePipelineRunner()
            compare = evaluator.run_evaluation(
                suite,
                mode="compare",
                repeats=2,
                runs_root=self.root / "compare-runs",
                runner=compare_runner,
                env={"DEEPSEEK_API_KEY": "secret-value-not-a-real-key"},
            )

        self.assertEqual(len(baseline_runner.calls), 1)
        self.assertEqual(len(offline_runner.calls), 3)
        self.assertEqual(len(compare_runner.calls), 3)
        self.assertEqual(baseline["mode"], "baseline")
        self.assertEqual(offline["mode"], "offline")
        self.assertEqual(compare["mode"], "compare")
        self.assertTrue(
            all("--skip-paike" in item["command"] for item in compare_runner.calls)
        )
        self.assertFalse(baseline_runner.calls[0]["has_key"])
        self.assertFalse(offline_runner.calls[0]["has_key"])
        self.assertFalse(offline_runner.calls[1]["has_key"])
        self.assertFalse(compare_runner.calls[0]["has_key"])
        self.assertTrue(compare_runner.calls[1]["has_key"])
        self.assertIn("--llm-advice", offline_runner.calls[1]["command"])
        self.assertIn("--require-llm", offline_runner.calls[1]["command"])
        self.assertIn("--llm-provider", compare_runner.calls[1]["command"])
        flattened = json.dumps(
            [item["command"] for item in compare_runner.calls]
        )
        self.assertNotIn("secret-value-not-a-real-key", flattened)

    def test_compare_requires_key_before_creating_runs(self):
        suite = evaluator.load_suite(self.suite_path)
        destination = self.root / "must-not-exist"
        with self.assertRaisesRegex(
            evaluator.EvaluationError,
            "deepseek_api_key_missing",
        ):
            evaluator.run_evaluation(
                suite,
                mode="compare",
                runs_root=destination,
                runner=FakePipelineRunner(),
                env={},
            )
        self.assertFalse(destination.exists())

    def test_metrics_recall_stability_and_positive_classification(self):
        suite = evaluator.load_suite(self.suite_path)
        runner = FakePipelineRunner(
            baseline_selection=["C3"],
            llm_selections=[["C1", "C2"], ["C2", "C1"]],
        )
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            results = evaluator.run_evaluation(
                suite,
                mode="offline",
                repeats=2,
                runs_root=self.root / "metric-runs",
                runner=runner,
                env={},
            )

        case = results["cases"][0]
        self.assertEqual(case["metrics"]["baseline_normalized_utility"], 0.0)
        self.assertEqual(case["metrics"]["llm_mean_normalized_utility"], 1.0)
        self.assertEqual(case["metrics"]["utility_delta"], 1.0)
        self.assertEqual(case["metrics"]["required_recall_rate"], 1.0)
        self.assertEqual(case["metrics"]["negative_selection_rate"], 0.0)
        self.assertEqual(case["metrics"]["evidence_quality_rate"], 1.0)
        self.assertEqual(case["metrics"]["repeat_jaccard"], 1.0)
        self.assertEqual(case["metrics"]["top_course_agreement"], 0.0)
        aggregate = results["aggregate"]
        self.assertEqual(aggregate["hard_correctness_rate"], 1.0)
        self.assertEqual(aggregate["required_recall_rate"], 1.0)
        self.assertEqual(aggregate["mean_repeat_jaccard"], 1.0)
        self.assertEqual(aggregate["top_course_agreement_rate"], 0.0)
        self.assertEqual(
            aggregate["quality_classification"],
            "positive_signal",
        )

    def test_external_failure_remains_in_denominator_and_is_insufficient(self):
        suite = evaluator.load_suite(self.suite_path)

        def failure(kind, repeat):
            if kind == "deepseek" and repeat == 2:
                return 1, "", "ERROR: reason=provider_failure"
            return None

        runner = FakePipelineRunner(failure=failure)
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            results = evaluator.run_evaluation(
                suite,
                mode="compare",
                repeats=2,
                runs_root=self.root / "failed-runs",
                runner=runner,
                env={"DEEPSEEK_API_KEY": "private-eval-secret"},
            )

        self.assertEqual(results["status"], "external_failed")
        self.assertEqual(len(results["cases"][0]["llm"]["runs"]), 2)
        failed = results["cases"][0]["llm"]["runs"][1]
        self.assertEqual(failed["failure_class"], "external_failure")
        self.assertEqual(failed["required_recall_total"], 1)
        self.assertEqual(results["aggregate"]["expected_llm_run_count"], 2)
        self.assertEqual(results["aggregate"]["valid_llm_run_count"], 1)
        self.assertEqual(
            results["aggregate"]["quality_classification"],
            "insufficient",
        )

    def test_quality_failure_is_invalid_not_silently_dropped(self):
        suite = evaluator.load_suite(self.suite_path)
        suite["cases"][0]["forbidden_selected_course_codes"] = ["C0"]
        runner = FakePipelineRunner(
            llm_selections=[["C1", "C0"], ["C1", "C0"]],
            recalled=("C1", "C0"),
        )
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            results = evaluator.run_evaluation(
                suite,
                mode="offline",
                repeats=2,
                runs_root=self.root / "invalid-runs",
                runner=runner,
                env={},
            )
        self.assertEqual(results["cases"][0]["llm"]["runs"][0]["status"], "completed")
        self.assertEqual(
            results["cases"][0]["llm"]["runs"][0]["failure_class"],
            "quality_failure",
        )
        self.assertEqual(
            results["aggregate"]["quality_classification"],
            "invalid",
        )
        self.assertGreater(len(results["cases"][0]["failures"]), 0)

    def test_expected_strict_no_match_is_accepted_without_partial_output(self):
        suite = evaluator.load_suite(self.suite_path)
        suite["cases"][0]["expected_llm_outcome"] = "strict_no_match"
        suite["cases"][0]["required_recall_course_codes"] = []

        def failure(kind, repeat):
            if kind == "offline":
                return (
                    1,
                    "",
                    "ERROR: required LLM advisory was not applied "
                    "(reason=no_match; stage=advice)",
                )
            return None

        runner = FakePipelineRunner(failure=failure)
        with mock.patch.object(
            evaluator,
            "_independent_solver_check",
            return_value=True,
        ):
            results = evaluator.run_evaluation(
                suite,
                mode="offline",
                repeats=2,
                runs_root=self.root / "no-match-runs",
                runner=runner,
                env={},
            )

        llm_runs = results["cases"][0]["llm"]["runs"]
        self.assertTrue(
            all(run["status"] == "expected_rejection" for run in llm_runs)
        )
        self.assertTrue(
            all(run["failure_class"] == "none" for run in llm_runs)
        )
        self.assertEqual(results["aggregate"]["expected_rejection_count"], 2)
        self.assertEqual(results["aggregate"]["valid_llm_run_count"], 2)
        self.assertNotEqual(
            results["aggregate"]["quality_classification"],
            "insufficient",
        )
        self.assertEqual(results["cases"][0]["failures"], [])

    def test_existing_offline_no_match_fixture_is_a_black_box_rejection(self):
        fixture_root = SKILL_ROOT / "tests" / "fixtures" / "v05-llm"
        source_names = {
            "catalog.xlsx": "catalog.xlsx",
            "request.json": "request-no-match.json",
            "existing.json": "existing-schedule.json",
            "training.json": "training-plan.json",
            "offline.json": "offline-bundle-no-match.json",
        }
        for target_name, source_name in source_names.items():
            shutil.copy2(
                fixture_root / source_name,
                self.root / target_name,
            )
        payload = json.loads(self.suite_path.read_text(encoding="utf-8"))
        case = payload["cases"][0]
        case["expected_llm_outcome"] = "strict_no_match"
        case["course_weights"] = {}
        case["required_recall_course_codes"] = []
        case["oracle_max_utility"] = 0
        self.suite_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        results = evaluator.run_evaluation(
            evaluator.load_suite(self.suite_path),
            mode="offline",
            repeats=1,
            runs_root=self.root / "real-no-match-runs",
            env={},
        )

        self.assertEqual(results["status"], "completed")
        run = results["cases"][0]["llm"]["runs"][0]
        self.assertEqual(run["status"], "expected_rejection")
        self.assertEqual(run["return_code"], 1)
        self.assertTrue(all(run["hard_checks"].values()))
        self.assertEqual(results["aggregate"]["expected_rejection_count"], 1)

    def test_main_publishes_atomically_and_failed_strict_run_leaves_no_output(self):
        success_dir = self.root / "published"
        success_runner = FakePipelineRunner()
        with (
            mock.patch.object(
                evaluator,
                "_independent_solver_check",
                return_value=True,
            ),
            mock.patch.object(
                evaluator,
                "_generate_reports_if_available",
            ),
        ):
            return_code = evaluator.main(
                [
                    "--suite",
                    str(self.suite_path),
                    "--mode",
                    "offline",
                    "--repeats",
                    "2",
                    "--out-dir",
                    str(success_dir),
                ],
                runner=success_runner,
                environ={},
            )
        self.assertEqual(return_code, 0)
        result_path = success_dir / "evaluation-results.json"
        self.assertTrue(result_path.is_file())
        result_text = result_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), result_text)
        self.assertNotIn("pipeline completed but raw text", result_text)

        def external_failure(kind, repeat):
            if kind == "deepseek":
                return 1, "", "ERROR: reason=authentication_failed"
            return None

        failed_dir = self.root / "not-published"
        with (
            mock.patch.object(
                evaluator,
                "_independent_solver_check",
                return_value=True,
            ),
            mock.patch.object(
                evaluator,
                "_generate_reports_if_available",
            ),
        ):
            return_code = evaluator.main(
                [
                    "--suite",
                    str(self.suite_path),
                    "--mode",
                    "compare",
                    "--repeats",
                    "2",
                    "--out-dir",
                    str(failed_dir),
                ],
                runner=FakePipelineRunner(failure=external_failure),
                environ={"DEEPSEEK_API_KEY": "never-persist-this-secret"},
            )
        self.assertEqual(return_code, 1)
        self.assertFalse(failed_dir.exists())
        self.assertEqual(
            list(self.root.glob(".not-published.staging-*")),
            [],
        )

    def _write_suite(self):
        for name in (
            "catalog.xlsx",
            "request.json",
            "existing.json",
            "training.json",
            "offline.json",
        ):
            (self.root / name).write_text("{}", encoding="utf-8")
        payload = {
            "schema_version": "1.0",
            "suite_id": "synthetic-quality",
            "blind_seed": 20260729,
            "cases": [
                {
                    "id": "explicit-target",
                    "split": "locked",
                    "expected_llm_outcome": "applied",
                    "catalog": "catalog.xlsx",
                    "request": "request.json",
                    "existing_schedule": "existing.json",
                    "training_plan": "training.json",
                    "offline_bundle": "offline.json",
                    "expected_feasibility": "feasible",
                    "course_weights": {
                        "C1": 3,
                        "C2": 2,
                        "C3": 0,
                        "C0": 0,
                    },
                    "required_recall_course_codes": ["C1"],
                    "forbidden_selected_course_codes": [],
                    "oracle_max_utility": 5,
                    "acceptable_equivalent_sets": [],
                }
            ],
        }
        path = self.root / "suite.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path


if __name__ == "__main__":
    unittest.main()

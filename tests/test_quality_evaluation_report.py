import csv
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import quality_evaluation_report as reporting


def run(
    codes,
    utility,
    *,
    status="completed",
    hard=True,
    evidence=True,
):
    return {
        "status": status,
        "first_version_course_codes": list(codes),
        "normalized_utility": utility,
        "hard_checks": {
            "catalog_membership": hard,
            "hard_constraints": hard,
        },
        "evidence_valid": evidence,
    }


def case(
    case_id,
    *,
    baseline=0.5,
    llm=(0.75, 0.75),
    failures=None,
    special_split="holdout",
):
    return {
        "id": case_id,
        "split": special_split,
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "baseline": {"runs": [run(["SYN1001"], baseline)]},
        "llm": {
            "runs": [
                run(["SYN2001", "课程|甲"], value)
                for value in llm
            ]
        },
        "metrics": {
            "baseline_normalized_utility": baseline,
            "llm_mean_normalized_utility": sum(llm) / len(llm),
            "utility_delta": sum(llm) / len(llm) - baseline,
            "required_recall_rate": 1.0,
            "negative_selection_rate": 0.0,
            "evidence_quality_rate": 1.0,
            "repeat_jaccard": 1.0,
            "top_course_agreement": 1.0,
        },
        "failures": failures or [],
    }


def results(cases):
    return {
        "schema_version": "1.0",
        "suite_id": "anonymous-quality-v1",
        "mode": "compare",
        "repeats": 2,
        "status": "completed",
        "cases": list(cases),
        "aggregate": {},
    }


class QualityEvaluationReportTests(unittest.TestCase):
    def test_writes_three_stable_artifacts_with_empty_blind_scores(self):
        payload = results([case("case-1"), case("case-2", baseline=0.6)])
        with tempfile.TemporaryDirectory() as temporary:
            written = reporting.generate_reports(payload, temporary)
            self.assertEqual(
                {path.name for path in written.values()},
                {"comparison-summary.md", "blind-review.csv", "blind-key.json"},
            )
            self.assertFalse((Path(temporary) / "evaluation-results.json").exists())

            with (Path(temporary) / "blind-review.csv").open(
                encoding="utf-8", newline=""
            ) as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            self.assertEqual(tuple(rows[0]), reporting.BLIND_FIELDS)
            score_fields = [
                name
                for name in reporting.BLIND_FIELDS
                if name.startswith(("A_explanation_", "B_explanation_"))
            ]
            for row in rows:
                self.assertEqual(row["reason_hidden_schedule_choice"], "")
                self.assertEqual(row["notes"], "")
                self.assertTrue(all(row[name] == "" for name in score_fields))
                self.assertNotIn("baseline", json.dumps(row))
                self.assertNotIn("llm", json.dumps(row).casefold())

    def test_blind_mapping_is_independent_of_case_order_and_key_is_separate(self):
        cases = [case("alpha"), case("beta"), case("gamma")]
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            reporting.generate_reports(results(cases), first)
            reporting.generate_reports(results(reversed(cases)), second)
            first_key = json.loads(
                (Path(first) / "blind-key.json").read_text(encoding="utf-8")
            )
            second_key = json.loads(
                (Path(second) / "blind-key.json").read_text(encoding="utf-8")
            )
            self.assertEqual(first_key, second_key)
            for mapping in first_key["mappings"].values():
                self.assertEqual(set(mapping), {"A", "B"})
                self.assertEqual(set(mapping.values()), {"baseline", "llm"})

            summary = (Path(first) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
            self.assertNotIn('"A": "baseline"', summary)
            self.assertNotIn('"A": "llm"', summary)

    def test_markdown_separates_health_correctness_quality_and_failures(self):
        payload = results(
            [
                case("case|one"),
                case(
                    "case-two",
                    baseline=0.8,
                    llm=(0.6, 0.7),
                    failures=[
                        {
                            "category": "external",
                            "reason_code": "provider_server_error",
                        }
                    ],
                ),
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(payload, temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        for heading in (
            "## Pipeline health",
            "## Hard correctness",
            "## Recommendation quality",
            "## Stability",
            "## External failures",
            "## Blind review",
        ):
            self.assertIn(heading, summary)
        self.assertIn("Completed runs: 6/6", summary)
        self.assertIn("Expected conservative rejections: 0", summary)
        self.assertIn("Unexpected run failures: 0", summary)
        self.assertIn("Passed checks: 12/12", summary)
        self.assertIn("External failures: 1", summary)
        self.assertIn("provider_server_error", summary)
        self.assertIn("case\\|one", summary)
        self.assertIn("n=2", summary)
        self.assertIn("pending", summary)

    def test_completed_blind_review_status_is_distinct(self):
        payload = results([case("case-1")])
        payload["aggregate"]["blind_review_status"] = "completed"
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(payload, temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("Status: **completed**", summary)

    def test_evaluator_failure_class_is_recognized_as_external(self):
        payload = results(
            [
                case(
                    "case-1",
                    failures=[
                        {
                            "failure_class": "external_failure",
                            "return_code": 1,
                        }
                    ],
                )
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(payload, temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("External failures: 1", summary)
        self.assertIn("`external_failure`: 1", summary)

    def test_reports_escape_unicode_csv_and_do_not_copy_untrusted_fields(self):
        payload = results([case("中文|场景", special_split="锁定,分组")])
        payload["raw_response"] = "DEEPSEEK_API_KEY=should-never-be-copied"
        payload["cases"][0]["source_path"] = r"C:\Users\private\catalog.xlsx"
        payload["cases"][0]["metrics"]["raw_prompt"] = "https://example.invalid/"
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(payload, temporary)
            texts = [
                path.read_text(encoding="utf-8")
                for path in Path(temporary).iterdir()
            ]
            combined = "\n".join(texts)
            self.assertIn("中文", combined)
            self.assertNotIn("should-never-be-copied", combined)
            self.assertNotIn(r"C:\Users", combined)
            self.assertNotRegex(combined, r"https?://")
            self.assertNotIn("raw_prompt", combined)

    def test_rejects_selected_absolute_paths_or_secret_markers(self):
        for case_id in (
            r"C:\Users\private\case",
            "/home/private/case",
            "DEEPSEEK_API_KEY",
        ):
            with self.subTest(case_id=case_id), tempfile.TemporaryDirectory() as temporary:
                with self.assertRaises(ValueError):
                    reporting.generate_reports(results([case(case_id)]), temporary)

    def test_classification_uses_frozen_thresholds_and_hard_failures(self):
        scenarios = {
            "positive signal": [case("one", baseline=0.5, llm=(0.7, 0.7))],
            "mixed or broadly tied": [
                case("one", baseline=0.5, llm=(0.55, 0.55))
            ],
            "regression or unacceptable": [
                case("one", baseline=0.8, llm=(0.5, 0.5))
            ],
        }
        for expected, cases in scenarios.items():
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temporary:
                reporting.generate_reports(results(cases), temporary)
                summary = (Path(temporary) / "comparison-summary.md").read_text(
                    encoding="utf-8"
                )
                self.assertIn(f"**{expected}**", summary)

        failed = case("hard-failure")
        failed["llm"]["runs"][0]["hard_checks"]["catalog_membership"] = False
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(results([failed]), temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("**regression or unacceptable**", summary)

    def test_positive_classification_only_applies_large_regression_guard_to_locked_cases(self):
        calibration = case(
            "calibration-regression",
            baseline=0.8,
            llm=(0.6, 0.6),
            special_split="calibration",
        )
        locked = case(
            "locked-gain",
            baseline=0.2,
            llm=(0.7, 0.7),
            special_split="locked",
        )
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(
                results([calibration, locked]),
                temporary,
            )
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("**positive signal**", summary)

    def test_minimal_metrics_are_derived_from_runs_with_explicit_denominators(self):
        payload = results([case("case-1")])
        payload["cases"][0]["metrics"] = {}
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(payload, temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("Mean baseline normalized utility: 0.500 (n=1)", summary)
        self.assertIn("Mean LLM normalized utility: 0.750 (n=1)", summary)
        self.assertIn("Mean recall rate: unavailable (n=0)", summary)

    def test_expected_no_match_rejection_is_not_an_external_or_quality_failure(self):
        no_match = case("no-match", llm=(0.0, 0.0))
        no_match["expected_llm_outcome"] = "strict_no_match"
        no_match["llm"]["runs"] = [
            run([], None, status="expected_rejection", hard=True, evidence=True),
            run([], None, status="expected_rejection", hard=True, evidence=True),
        ]
        no_match["metrics"] = {}
        with tempfile.TemporaryDirectory() as temporary:
            reporting.generate_reports(results([no_match]), temporary)
            summary = (Path(temporary) / "comparison-summary.md").read_text(
                encoding="utf-8"
            )
        self.assertIn("Expected conservative rejections: 2", summary)
        self.assertIn("Unexpected run failures: 0", summary)
        self.assertIn("External failures: 0", summary)
        self.assertIn("Mean LLM normalized utility: unavailable (n=0)", summary)
        self.assertIn("strict_no_match", summary)

    def test_rejects_invalid_minimum_result_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "schema_version"):
                reporting.generate_reports({"schema_version": "2.0"}, temporary)
        payload = results([case("duplicate"), case("duplicate")])
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "duplicate"):
                reporting.generate_reports(payload, temporary)


if __name__ == "__main__":
    unittest.main()

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v03-e2e"
SAMPLE_INPUT = SKILL_ROOT / "tests" / "fixtures" / "sample_input.json"
PIPELINE = SKILL_ROOT / "scripts" / "run_pipeline.py"
BUILD_INDEXES = SKILL_ROOT / "scripts" / "build_indexes.py"
RECOMMEND_FROM_INDEXES = SKILL_ROOT / "scripts" / "recommend_from_indexes.py"

sys.path.insert(0, str(SKILL_ROOT / "tests"))

import v03_fixture_factory


class V03EndToEndTests(unittest.TestCase):
    def test_legacy_normalized_mode_keeps_complete_output_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "normalized-output"
            result = self._run(
                PIPELINE,
                str(SAMPLE_INPUT),
                "--skip-paike",
                "--limit",
                "1",
                "--out-dir",
                str(out_dir),
            )

            self._assert_success(result)
            self._assert_output_contract(
                out_dir,
                normalized_name="normalized_with_paike.json",
            )
            report = self._load_json(out_dir / "input-report.json")
            self.assertEqual(report["run_mode"], "normalized")
            self.assertFalse(report["transcript_explicitly_provided"])

    def test_minimal_sources_without_training_plan_are_not_assessable(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "minimal-output"
            result = self._run(
                PIPELINE,
                "--catalog",
                str(FIXTURES / "catalog.json"),
                "--request",
                str(FIXTURES / "request-feasible.json"),
                "--skip-paike",
                "--out-dir",
                str(out_dir),
            )

            self._assert_success(result)
            self._assert_output_contract(
                out_dir,
                normalized_name="normalized_with_paike.json",
            )
            report = self._load_json(out_dir / "input-report.json")
            audit = self._load_json(out_dir / "degree_audit.json")
            recommendations = self._load_json(out_dir / "recommendations.json")
            self.assertEqual(report["run_mode"], "sources")
            self.assertEqual(report["source_counts"]["training_plan"], 0)
            self.assertFalse(report["transcript_explicitly_provided"])
            self.assertEqual(audit["assessment"]["status"], "not_assessable")
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")

    def test_mixed_sources_without_transcript_are_provisional(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            catalog = v03_fixture_factory.write_catalog_xlsx(temporary_path)
            out_dir = temporary_path / "mixed-output"
            result = self._run(
                PIPELINE,
                "--catalog",
                str(catalog),
                "--catalog-sheet",
                "开课数据",
                "--request",
                str(FIXTURES / "request-feasible.json"),
                "--existing-schedule",
                str(FIXTURES / "existing.csv"),
                "--training-plan",
                str(FIXTURES / "training.yaml"),
                "--substitutions",
                str(FIXTURES / "substitutions.json"),
                "--skip-paike",
                "--out-dir",
                str(out_dir),
            )

            self._assert_success(result)
            self._assert_output_contract(
                out_dir,
                normalized_name="normalized_with_paike.json",
            )
            report = self._load_json(out_dir / "input-report.json")
            audit = self._load_json(out_dir / "degree_audit.json")
            self.assertFalse(report["transcript_explicitly_provided"])
            self.assertEqual(report["sources"]["catalog"]["selected_sheet"], "开课数据")
            self.assertEqual(report["source_counts"]["existing_schedule"], 1)
            self.assertEqual(report["source_counts"]["training_plan"], 3)
            self.assertEqual(report["source_counts"]["substitutions"], 1)
            self.assertEqual(audit["assessment"]["status"], "provisional")
            self.assertFalse(audit["assessment"]["transcript_provided"])

    def test_full_xlsx_sources_with_empty_transcript_are_assessed(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            catalog = v03_fixture_factory.write_catalog_xlsx(
                temporary_path,
                multiple_valid=True,
            )
            existing = v03_fixture_factory.write_existing_schedule_xlsx(
                temporary_path
            )
            training = v03_fixture_factory.write_training_plan_xlsx(
                temporary_path,
                multiple_valid=True,
            )
            out_dir = temporary_path / "full-output"
            result = self._run(
                PIPELINE,
                "--catalog",
                str(catalog),
                "--catalog-sheet",
                "开课数据",
                "--request",
                str(FIXTURES / "request-feasible.json"),
                "--existing-schedule",
                str(existing),
                "--existing-sheet",
                "已有课程",
                "--training-plan",
                str(training),
                "--training-plan-sheet",
                "培养方案",
                "--substitutions",
                str(FIXTURES / "substitutions.json"),
                "--transcript",
                str(FIXTURES / "transcript-empty.json"),
                "--skip-paike",
                "--out-dir",
                str(out_dir),
            )

            self._assert_success(result)
            versions = self._assert_output_contract(
                out_dir,
                normalized_name="normalized_with_paike.json",
            )
            report = self._load_json(out_dir / "input-report.json")
            audit = self._load_json(out_dir / "degree_audit.json")
            recommendations = self._load_json(out_dir / "recommendations.json")
            self.assertEqual(
                {
                    source: report["sources"][source]["selected_sheet"]
                    for source in (
                        "catalog",
                        "existing_schedule",
                        "training_plan",
                    )
                },
                {
                    "catalog": "开课数据",
                    "existing_schedule": "已有课程",
                    "training_plan": "培养方案",
                },
            )
            self.assertTrue(report["transcript_explicitly_provided"])
            self.assertEqual(
                report["source_counts"],
                {
                    "catalog": 4,
                    "existing_schedule": 1,
                    "training_plan": 3,
                    "substitutions": 1,
                    "transcript": 0,
                },
            )
            self.assertEqual(audit["assessment"]["status"], "assessed")
            self.assertTrue(audit["assessment"]["transcript_provided"])
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertEqual(len(versions), 3)

    def test_infeasible_and_truncated_runs_return_diagnostics_without_versions(self):
        cases = {
            "infeasible": (
                "request-infeasible.json",
                "infeasible",
                "target_credits_unreachable",
            ),
            "truncated": (
                "request-truncated.json",
                "unknown_due_to_truncation",
                "search_truncated_before_feasibility_proven",
            ),
        }
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            for name, (request_name, status, reason) in cases.items():
                with self.subTest(case=name):
                    out_dir = temporary_path / name
                    result = self._run(
                        PIPELINE,
                        "--catalog",
                        str(FIXTURES / "catalog.json"),
                        "--request",
                        str(FIXTURES / request_name),
                        "--skip-paike",
                        "--out-dir",
                        str(out_dir),
                    )

                    self._assert_success(result)
                    versions = self._assert_output_contract(
                        out_dir,
                        normalized_name="normalized_with_paike.json",
                    )
                    recommendations = self._load_json(
                        out_dir / "recommendations.json"
                    )
                    summary = (out_dir / "recommendation-summary.html").read_text(
                        encoding="utf-8"
                    )
                    self.assertEqual(versions, [])
                    self.assertEqual(
                        recommendations["feasibility"]["status"],
                        status,
                    )
                    self.assertIn(
                        reason,
                        recommendations["feasibility"]["reason_codes"],
                    )
                    self.assertNotRegex(
                        summary,
                        r'href="version-\d{3}\.html"',
                    )

    def test_index_workflow_emits_index_report_and_complete_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            training = v03_fixture_factory.write_training_plan_xlsx(
                temporary_path,
                multiple_valid=True,
            )
            index_dir = temporary_path / "indexes"
            out_dir = temporary_path / "index-output"
            build_result = self._run(
                BUILD_INDEXES,
                "--catalog",
                str(FIXTURES / "catalog.json"),
                "--existing-schedule",
                str(FIXTURES / "existing.json"),
                "--training-plan",
                str(training),
                "--training-plan-sheet",
                "培养方案",
                "--substitutions",
                str(FIXTURES / "substitutions.json"),
                "--transcript",
                str(FIXTURES / "transcript-empty.json"),
                "--skip-paike",
                "--out-dir",
                str(index_dir),
            )
            self._assert_success(build_result)

            recommend_result = self._run(
                RECOMMEND_FROM_INDEXES,
                "--index-dir",
                str(index_dir),
                "--request",
                str(FIXTURES / "request-feasible.json"),
                "--out-dir",
                str(out_dir),
            )

            self._assert_success(recommend_result)
            self._assert_output_contract(
                out_dir,
                normalized_name="normalized_from_indexes.json",
            )
            manifest = self._load_json(index_dir / "manifest.json")
            report = self._load_json(out_dir / "input-report.json")
            audit = self._load_json(out_dir / "degree_audit.json")
            self.assertEqual(manifest["schema"], "ustc-course-planner-indexes/v1")
            self.assertEqual(
                manifest["source_diagnostics"]["training_plan"]["selected_sheet"],
                "培养方案",
            )
            self.assertEqual(report["run_mode"], "indexes")
            self.assertTrue(report["transcript_explicitly_provided"])
            self.assertEqual(audit["assessment"]["status"], "assessed")

    def test_source_error_returns_nonzero_without_partial_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            catalog = v03_fixture_factory.write_catalog_xlsx(temporary_path)
            out_dir = temporary_path / "invalid-output"
            result = self._run(
                PIPELINE,
                "--catalog",
                str(catalog),
                "--catalog-sheet",
                "不存在的工作表",
                "--request",
                str(FIXTURES / "request-feasible.json"),
                "--skip-paike",
                "--out-dir",
                str(out_dir),
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(out_dir.exists())
            self.assertIn("does not exist", result.stdout)

    def _run(self, script, *arguments):
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                str(script),
                *arguments,
            ],
            cwd=SKILL_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def _assert_success(self, result):
        self.assertEqual(
            result.returncode,
            0,
            msg=(
                f"command failed with {result.returncode}\n"
                f"stdout:\n{result.stdout}\n"
                f"stderr:\n{result.stderr}"
            ),
        )

    def _assert_output_contract(self, out_dir, *, normalized_name):
        required = {
            "input-report.json",
            normalized_name,
            "degree_audit.json",
            "recommendations.json",
            "recommendation-summary.html",
        }
        self.assertTrue(required.issubset({path.name for path in out_dir.iterdir()}))
        recommendations = self._load_json(out_dir / "recommendations.json")
        version_files = sorted(
            path.name for path in out_dir.glob("version-*.html")
        )
        self.assertEqual(len(version_files), len(recommendations["versions"]))
        summary = (out_dir / "recommendation-summary.html").read_text(
            encoding="utf-8"
        )
        summary_links = re.findall(
            r'href="(version-\d{3}\.html)"',
            summary,
        )
        self.assertEqual(summary_links, version_files)
        for filename in summary_links:
            self.assertTrue((out_dir / filename).is_file())
        return version_files

    @staticmethod
    def _load_json(path):
        return json.loads(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

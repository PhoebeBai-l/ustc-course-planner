import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import build_indexes
import recommend_from_indexes
from tests.test_training_plan_ingestion import _table_rows, _write_xlsx


TRAINING_FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "training-plan"


class IndexPipelineTests(unittest.TestCase):
    def test_build_indexes_and_recommend_from_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog_path = tmp_path / "catalog.json"
            existing_path = tmp_path / "existing.json"
            training_path = tmp_path / "training.json"
            substitutions_path = tmp_path / "substitutions.json"
            transcript_path = tmp_path / "transcript.json"
            paike_path = tmp_path / "paike_data.js"
            request_path = tmp_path / "request.json"
            index_dir = tmp_path / "indexes"
            out_dir = tmp_path / "out"

            catalog_path.write_text(json.dumps(catalog_courses(), ensure_ascii=False), encoding="utf-8")
            existing_path.write_text(json.dumps(existing_courses(), ensure_ascii=False), encoding="utf-8")
            training_path.write_text(json.dumps(training_requirements(), ensure_ascii=False), encoding="utf-8")
            substitutions_path.write_text(json.dumps([], ensure_ascii=False), encoding="utf-8")
            transcript_path.write_text(json.dumps({"learned_courses": [{"course_code": "DONE1001"}]}, ensure_ascii=False), encoding="utf-8")
            paike_path.write_text(
                "window.courseRating = ["
                "{course_code:'TEST101', course_name:'交叉专题甲', teacher:'测试老师', rating:4.8, review_count:8},"
                "{course_code:'TEST102', course_name:'交叉专题乙', teacher:'测试老师', rating:9.4, review_count:10}"
                "];",
                encoding="utf-8",
            )
            request_path.write_text(
                json.dumps(
                    {
                        "student_profile": {"planning_term": "2026秋", "grade": "2023级", "major": "信息与计算科学"},
                        "preferences": {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
                        "settings": {
                            "allow_conflicts": True,
                            "high_tech_adjacent_transfer": "ban",
                            "heavy_credit_threshold": 24,
                            "target_credits": {"min": 2, "preferred": 2, "max": 2},
                        },
                        "constraints": {},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            build_exit = build_indexes.main(
                [
                    "--catalog",
                    str(catalog_path),
                    "--existing-schedule",
                    str(existing_path),
                    "--training-plan",
                    str(training_path),
                    "--substitutions",
                    str(substitutions_path),
                    "--transcript",
                    str(transcript_path),
                    "--paike-data",
                    str(paike_path),
                    "--out-dir",
                    str(index_dir),
                ]
            )

            self.assertEqual(build_exit, 0)
            for filename in [
                "catalog_index.json",
                "paike_index.json",
                "training_plan_index.json",
                "substitution_index.json",
                "transcript_index.json",
                "existing_schedule.json",
                "manifest.json",
            ]:
                self.assertTrue((index_dir / filename).exists(), filename)
            manifest = json.loads((index_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema"], "ustc-course-planner-indexes/v1")
            self.assertEqual(manifest["counts"]["candidate_courses"], 2)
            self.assertEqual(manifest["counts"]["paike_quality_signals"], 2)
            self.assertEqual(manifest["counts"]["training_requirements"], 1)
            self.assertEqual(
                manifest["source_diagnostics"]["training_plan"]["format"],
                "json",
            )
            self.assertEqual(
                manifest["source_diagnostics"]["training_plan"]["column_mapping"],
                {},
            )

            recommend_exit = recommend_from_indexes.main(
                [
                    "--index-dir",
                    str(index_dir),
                    "--request",
                    str(request_path),
                    "--out-dir",
                    str(out_dir),
                    "--limit",
                    "1",
                ]
            )

            self.assertEqual(recommend_exit, 0)
            recommendations = json.loads((out_dir / "recommendations.json").read_text(encoding="utf-8"))
            self.assertIn("search_summary", recommendations)
            self.assertIn("constraints_summary", recommendations)
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertEqual(recommendations["versions"][0]["courses"][0]["id"], "STRONG-01")
            normalized = json.loads((out_dir / "normalized_from_indexes.json").read_text(encoding="utf-8"))
            self.assertEqual(normalized["schema_version"], "2.0")
            self.assertEqual(len(normalized["course_quality_signals"]), 2)
            audit = json.loads((out_dir / "degree_audit.json").read_text(encoding="utf-8"))
            self.assertEqual(audit["credit_accounting_policy"], "independent_requirements")
            self.assertEqual(audit["assessment"]["status"], "assessed")
            summary = (out_dir / "recommendation-summary.html").read_text(encoding="utf-8")
            self.assertIn('data-feasibility-status="feasible"', summary)
            self.assertIn('data-assessment-status="assessed"', summary)
            self.assertTrue((out_dir / "version-001.html").exists())
            input_report = json.loads(
                (out_dir / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(input_report["run_mode"], "indexes")
            self.assertTrue(input_report["transcript_explicitly_provided"])
            self.assertEqual(
                input_report["source_counts"],
                manifest["counts"],
            )
            self.assertEqual(
                input_report["sources"],
                manifest["sources"],
            )

    def test_training_plan_formats_and_sheet_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog_path = tmp_path / "catalog.json"
            catalog_path.write_text(
                json.dumps(catalog_courses(), ensure_ascii=False),
                encoding="utf-8",
            )
            workbook = tmp_path / "training.xlsx"
            _write_xlsx(
                workbook,
                [
                    ("Cover", [["Training plan"]]),
                    ("Plan", _table_rows("REQ-XLSX", "TEST102")),
                ],
            )
            cases = [
                ("json", TRAINING_FIXTURES / "plan.json", None),
                ("yaml", TRAINING_FIXTURES / "plan.yaml", None),
                ("csv", TRAINING_FIXTURES / "plan.csv", None),
                ("xlsx", workbook, "Plan"),
            ]

            for source_format, training_path, sheet in cases:
                with self.subTest(source_format=source_format):
                    out_dir = tmp_path / f"indexes-{source_format}"
                    argv = [
                        "--catalog",
                        str(catalog_path),
                        "--training-plan",
                        str(training_path),
                        "--skip-paike",
                        "--out-dir",
                        str(out_dir),
                    ]
                    if sheet:
                        argv.extend(["--training-plan-sheet", sheet])
                    self.assertEqual(build_indexes.main(argv), 0)
                    manifest = json.loads(
                        (out_dir / "manifest.json").read_text(encoding="utf-8")
                    )
                    diagnostics = manifest["source_diagnostics"]["training_plan"]
                    self.assertEqual(diagnostics["format"], source_format)
                    self.assertGreater(diagnostics["count"], 0)
                    if sheet:
                        self.assertEqual(diagnostics["selected_sheet"], sheet)
                        self.assertEqual(
                            diagnostics["available_sheets"],
                            ["Cover", "Plan"],
                        )
                        self.assertTrue(diagnostics["column_mapping"])

    def test_recommend_indexes_keeps_request_without_target_and_reports_missing_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog_path = tmp_path / "catalog.json"
            request_path = tmp_path / "request.json"
            index_dir = tmp_path / "indexes"
            out_dir = tmp_path / "out"
            catalog_path.write_text(
                json.dumps(catalog_courses(), ensure_ascii=False),
                encoding="utf-8",
            )
            request_path.write_text(
                json.dumps(
                    {
                        "student_profile": {},
                        "preferences": {},
                        "settings": {
                            "allow_conflicts": True,
                            "high_tech_adjacent_transfer": "ban",
                            "heavy_credit_threshold": 24,
                        },
                    }
                ),
                encoding="utf-8",
            )

            self.assertEqual(
                build_indexes.main(
                    [
                        "--catalog",
                        str(catalog_path),
                        "--skip-paike",
                        "--out-dir",
                        str(index_dir),
                    ]
                ),
                0,
            )
            self.assertEqual(
                recommend_from_indexes.main(
                    [
                        "--index-dir",
                        str(index_dir),
                        "--request",
                        str(request_path),
                        "--out-dir",
                        str(out_dir),
                    ]
                ),
                0,
            )
            report = json.loads(
                (out_dir / "input-report.json").read_text(encoding="utf-8")
            )
            self.assertFalse(report["transcript_explicitly_provided"])
            audit = json.loads(
                (out_dir / "degree_audit.json").read_text(encoding="utf-8")
            )
            self.assertFalse(audit["assessment"]["transcript_provided"])


def catalog_courses():
    base = {
        "class_code": "01",
        "teacher": "测试老师",
        "credits": 2,
        "hours": 40,
        "course_type": "interest",
        "campus": "west",
        "location": "3A101",
        "meetings": [{"weekday": 7, "periods": [3, 4], "weeks": [1, 2, 3], "location": "3A101", "campus": "west"}],
        "source": "catalog",
        "confidence": "high",
    }
    return [
        {**base, "id": "WEAK-01", "course_code": "TEST101", "course_name": "交叉专题甲"},
        {**base, "id": "STRONG-01", "course_code": "TEST102", "course_name": "交叉专题乙"},
    ]


def existing_courses():
    return []


def training_requirements():
    return [
        {
            "id": "REQ-TEST102",
            "requirement_type": "course",
            "course_code": "TEST102",
            "course_name": "TEST102",
            "required": True,
            "required_credits": 2,
        }
    ]


if __name__ == "__main__":
    unittest.main()

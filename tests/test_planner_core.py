import json
import subprocess
import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_core


class PlannerCoreTests(unittest.TestCase):
    def test_sample_input_is_valid(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        self.assertEqual(planner_core.validate_data(data), [])

    def test_infer_west_campus_from_3a_3b_3c(self):
        self.assertEqual(planner_core.infer_campus("3A102"), "west")
        self.assertEqual(planner_core.infer_campus("3B204"), "west")
        self.assertEqual(planner_core.infer_campus("3C203"), "west")

    def test_infer_high_tech_and_remote_campuses_from_building_aliases(self):
        self.assertEqual(planner_core.infer_campus("GT-B110"), "high_tech")
        self.assertEqual(planner_core.infer_campus("GB-A101"), "high_tech")
        self.assertEqual(planner_core.infer_campus("G3-101"), "high_tech")
        self.assertEqual(planner_core.infer_campus("高新校区图书馆教学中心"), "high_tech")
        self.assertEqual(planner_core.infer_campus("国金院报告厅"), "remote")
        self.assertEqual(planner_core.infer_campus("国际金融研究院"), "remote")

    def test_parse_week_ranges_and_commas(self):
        self.assertEqual(planner_core.parse_weeks("1-3,5,7-8"), {1, 2, 3, 5, 7, 8})

    def test_meetings_conflict_only_when_week_day_period_overlap(self):
        left = {"weekday": 3, "weeks": [1, 2, 3], "periods": [3, 4, 5]}
        right = {"weekday": 3, "weeks": [3, 4], "periods": [5, 6]}
        conflict = planner_core.meetings_conflict(left, right)
        self.assertEqual(conflict["weeks"], [3])
        self.assertEqual(conflict["periods"], [5])

    def test_validation_reports_missing_top_level_fields(self):
        errors = planner_core.validate_data({})
        self.assertIn("missing top-level field: student_profile", errors)

    def test_validation_reports_invalid_course_and_meeting(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        broken = json.loads(json.dumps(data))
        broken["candidate_courses"][0]["id"] = ""
        broken["candidate_courses"][0]["campus"] = "moon"
        broken["candidate_courses"][0]["meetings"][0]["weekday"] = 9
        errors = planner_core.validate_data(broken)
        self.assertIn("candidate_courses[0].id is required", errors)
        self.assertTrue(any("candidate_courses[0].campus" in error for error in errors))
        self.assertTrue(any("candidate_courses[0].meetings[0].weekday" in error for error in errors))

    def test_normalize_course_list_adds_contract_defaults(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            raw = temp_path / "raw.json"
            out = temp_path / "normalized.json"
            raw.write_text(
                json.dumps(
                    [
                        {
                            "course_code": "STAT1001",
                            "course_name": "统计学习",
                            "teacher": "张三",
                            "weeks": "1-8",
                            "weekday": 2,
                            "periods": [3, 4],
                            "location": "3A102",
                            "credits": 3,
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "scripts/normalize_courses.py", str(raw), "--output", str(out)],
                cwd=SKILL_ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = planner_core.load_data(str(out))
            self.assertEqual(planner_core.validate_data(data), [])

    def test_scrape_catalog_rejects_unrecognized_html(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            html = temp_path / "bad.html"
            out = temp_path / "out.json"
            html.write_text("<html><body>nothing useful</body></html>", encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/scrape_catalog.py",
                    "--source",
                    "lesson",
                    "--html",
                    str(html),
                    "--output",
                    str(out),
                ],
                cwd=SKILL_ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("not recognized", result.stderr)


if __name__ == "__main__":
    unittest.main()

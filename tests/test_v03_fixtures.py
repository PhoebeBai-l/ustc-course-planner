import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v03-e2e"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import ingest_catalog_excel
import ingest_training_plan
import planner_sources
import v03_fixture_factory


class V03FixtureAcceptanceTests(unittest.TestCase):
    def test_text_fixtures_are_utf8_anonymous_and_loader_readable(self):
        expected = {
            "catalog.csv",
            "catalog.json",
            "catalog.yaml",
            "existing.csv",
            "existing.json",
            "existing.yaml",
            "request-feasible.json",
            "request-infeasible.json",
            "request-truncated.json",
            "substitutions.json",
            "training.csv",
            "training.json",
            "training.yaml",
            "transcript-empty.json",
        }
        self.assertEqual({path.name for path in FIXTURES.iterdir()}, expected)
        for path in FIXTURES.iterdir():
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                text = raw.decode("utf-8")
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertNotIn(b"\r\n", raw)
                self.assertNotIn("学号", text)
                self.assertNotIn("成绩", text)
                self.assertNotIn("student_id", text.casefold())
                self.assertNotIn("gpa", text.casefold())

        expected_ids = ["SYN1001-01", "SYN1002-01", "SYN1003-01", "SYN1004-01"]
        for filename in ("catalog.json", "catalog.yaml", "catalog.csv"):
            with self.subTest(catalog=filename):
                data, report = planner_sources.assemble_planner_input(
                    FIXTURES / filename,
                    FIXTURES / "request-feasible.json",
                )
                self.assertEqual([course["id"] for course in data["candidate_courses"]], expected_ids)
                self.assertEqual(report["source_counts"]["catalog"], 4)

    def test_request_ownership_target_contract_and_explicit_empty_transcript(self):
        requests = {}
        for filename in (
            "request-feasible.json",
            "request-infeasible.json",
            "request-truncated.json",
        ):
            with self.subTest(request=filename):
                request = planner_sources.load_request(FIXTURES / filename)
                self.assertLessEqual(set(request), set(planner_sources.REQUEST_FIELDS))
                target = request["settings"]["target_credits"]
                self.assertEqual(set(target), {"min", "preferred", "max"})
                self.assertTrue(any(value is not None for value in target.values()))
                requests[filename] = request

        assembled, report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request-feasible.json",
            FIXTURES / "existing.json",
            FIXTURES / "substitutions.json",
            FIXTURES / "transcript-empty.json",
        )
        self.assertEqual(assembled["transcript"], {"completed_courses": []})
        self.assertTrue(report["sources"]["transcript"]["provided"])
        self.assertEqual(report["source_counts"]["transcript"], 0)
        self.assertEqual(report["source_counts"]["substitutions"], 1)

        truncated, _ = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request-truncated.json",
        )
        truncated_settings = requests["request-truncated.json"]["settings"]
        target_min = truncated_settings["target_credits"]["min"]
        self.assertEqual(truncated_settings["solver_candidate_limit"], 1)
        self.assertLess(max(course["credits"] for course in truncated["candidate_courses"]), target_min)
        self.assertGreaterEqual(
            sum(course["credits"] for course in truncated["candidate_courses"]),
            target_min,
        )
        first_three = truncated["candidate_courses"][:3]
        self.assertGreaterEqual(sum(course["credits"] for course in first_three), target_min)
        self.assertEqual(
            len({course["meetings"][0]["weekday"] for course in first_three}),
            len(first_three),
        )

    def test_catalog_xlsx_cover_scan_explicit_sheet_and_first_valid_warning(self):
        with tempfile.TemporaryDirectory() as temporary:
            workbook = v03_fixture_factory.write_catalog_xlsx(
                temporary,
                multiple_valid=True,
            )
            automatic = ingest_catalog_excel.load_catalog_with_report(workbook)
            explicit = ingest_catalog_excel.load_catalog_with_report(
                workbook,
                sheet="备用开课数据",
            )

        self.assertEqual(
            automatic["available_sheets"],
            ["封面", "开课数据", "备用开课数据"],
        )
        self.assertEqual(automatic["selected_sheet"], "开课数据")
        self.assertEqual(
            [course["course_code"] for course in automatic["courses"]],
            ["SYN1001", "SYN1002", "SYN1003", "SYN1004"],
        )
        self.assertEqual(automatic["skipped_sheets"][0]["sheet"], "封面")
        self.assertIn("multiple valid catalog worksheets", automatic["warnings"][0])
        self.assertEqual(explicit["selected_sheet"], "备用开课数据")
        self.assertEqual(explicit["courses"][0]["course_code"], "ALT2001")
        self.assertEqual(explicit["warnings"], [])

    def test_existing_schedule_json_yaml_csv_and_factory_xlsx_parse(self):
        with tempfile.TemporaryDirectory() as temporary:
            generated_csv = v03_fixture_factory.write_existing_schedule_csv(temporary)
            generated_xlsx = v03_fixture_factory.write_existing_schedule_xlsx(temporary)
            sources = [
                FIXTURES / "existing.json",
                FIXTURES / "existing.yaml",
                FIXTURES / "existing.csv",
                generated_csv,
                generated_xlsx,
            ]
            for source in sources:
                with self.subTest(existing=source.suffix):
                    data, report = planner_sources.assemble_planner_input(
                        FIXTURES / "catalog.json",
                        FIXTURES / "request-feasible.json",
                        source,
                        existing_schedule_sheet=(
                            "已有课程" if source.suffix == ".xlsx" else None
                        ),
                    )
                    self.assertEqual(
                        [course["course_code"] for course in data["existing_courses"]],
                        ["BASE1001"],
                    )
                    self.assertEqual(report["source_counts"]["existing_schedule"], 1)
            self.assertEqual(
                generated_csv.read_bytes(),
                (FIXTURES / "existing.csv").read_bytes(),
            )

    def test_training_formats_and_xlsx_selection_have_equivalent_semantics(self):
        with tempfile.TemporaryDirectory() as temporary:
            workbook = v03_fixture_factory.write_training_plan_xlsx(
                temporary,
                multiple_valid=True,
            )
            reports = [
                ingest_training_plan.load_training_plan_with_report(
                    FIXTURES / filename
                )
                for filename in ("training.json", "training.yaml", "training.csv")
            ]
            automatic = ingest_training_plan.load_training_plan_with_report(workbook)
            explicit = ingest_training_plan.load_training_plan_with_report(
                workbook,
                sheet="备用培养方案",
            )

        expected = _requirement_semantics(reports[0]["requirements"])
        for report in reports[1:]:
            self.assertEqual(_requirement_semantics(report["requirements"]), expected)
        self.assertEqual(_requirement_semantics(automatic["requirements"]), expected)
        self.assertEqual(
            automatic["available_sheets"],
            ["封面", "培养方案", "备用培养方案"],
        )
        self.assertEqual(automatic["selected_sheet"], "培养方案")
        self.assertEqual(automatic["skipped_sheets"][0]["sheet"], "封面")
        self.assertIn(
            "multiple valid training-plan worksheets",
            automatic["warnings"][0],
        )
        self.assertEqual(explicit["selected_sheet"], "备用培养方案")
        self.assertEqual(explicit["requirements"][0]["course_code"], "ALT2001")
        self.assertEqual(explicit["warnings"], [])

    def test_factory_xlsx_outputs_are_deterministic_and_caller_scoped(self):
        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / "first"
            second = Path(temporary) / "second"
            first.mkdir()
            second.mkdir()
            writers = (
                v03_fixture_factory.write_catalog_xlsx,
                v03_fixture_factory.write_existing_schedule_xlsx,
                v03_fixture_factory.write_training_plan_xlsx,
            )
            for writer in writers:
                with self.subTest(writer=writer.__name__):
                    first_path = writer(first)
                    second_path = writer(second)
                    self.assertEqual(first_path.parent, first)
                    self.assertEqual(second_path.parent, second)
                    self.assertEqual(first_path.read_bytes(), second_path.read_bytes())


def _requirement_semantics(requirements):
    fields = (
        "id",
        "requirement_type",
        "course_codes",
        "course_code",
        "course_name",
        "required",
        "required_credits",
        "term_sensitivity",
    )
    return [
        {field: requirement[field] for field in fields if field in requirement}
        for requirement in requirements
    ]


if __name__ == "__main__":
    unittest.main()

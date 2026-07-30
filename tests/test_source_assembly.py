import json
import sys
import tempfile
import unittest
import zipfile
from html import escape
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests/fixtures/source-assembly"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_core
import planner_schema
import planner_sources


class PlannerSourceAssemblyTests(unittest.TestCase):
    def test_minimal_catalog_and_request_build_complete_legacy_compatible_input(self):
        data, report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request.json",
        )

        self.assertEqual(data["schema_version"], "2.0")
        self.assertTrue(planner_core.REQUIRED_TOP_LEVEL.issubset(data))
        self.assertEqual(data["candidate_courses"][0]["id"], "CAT-JSON-01")
        self.assertEqual(data["existing_courses"], [])
        self.assertEqual(data["training_requirements"], [])
        self.assertEqual(data["substitution_relations"], [])
        self.assertNotIn("transcript", data)
        normalized, schema_errors = planner_schema.normalize_and_validate(data)
        self.assertEqual(schema_errors, [])
        self.assertEqual(planner_core.validate_data(normalized), [])
        self.assertEqual(
            report["source_counts"],
            {
                "catalog": 1,
                "existing_schedule": 0,
                "substitutions": 0,
                "transcript": 0,
            },
        )
        self.assertFalse(report["sources"]["transcript"]["provided"])

    def test_all_optional_sources_are_loaded_with_stable_counts(self):
        data, report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request.json",
            FIXTURES / "existing.json",
            FIXTURES / "substitutions.yaml",
            FIXTURES / "transcript.json",
        )

        self.assertEqual(data["existing_courses"][0]["id"], "EXIST-01")
        self.assertEqual(
            data["substitution_relations"][0]["source_course_code"],
            "FIN1001",
        )
        self.assertEqual(data["transcript"]["completed_courses"][0]["credits"], 3)
        self.assertEqual(
            report["source_counts"],
            {
                "catalog": 1,
                "existing_schedule": 1,
                "substitutions": 1,
                "transcript": 1,
            },
        )
        self.assertEqual(
            list(report["sources"]),
            [
                "request",
                "catalog",
                "existing_schedule",
                "substitutions",
                "transcript",
            ],
        )
        self.assertEqual(report["warnings"], [])

    def test_request_rejects_every_non_owned_top_level_collection(self):
        fields = (
            "candidate_courses",
            "existing_courses",
            "courses",
            "transcript",
            "completed_courses",
            "training_requirements",
            "training_plan",
            "substitution_relations",
            "grades",
            "learned_courses",
        )
        with tempfile.TemporaryDirectory() as tmp:
            for field in fields:
                with self.subTest(field=field):
                    path = Path(tmp) / f"{field}.json"
                    request = self._request()
                    request[field] = []
                    path.write_text(
                        json.dumps(request, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        planner_sources.PlannerSourceError,
                        rf"^request\.{field} is not allowed",
                    ):
                        planner_sources.load_request(path)

    def test_request_requires_a_nonempty_target_credit_value(self):
        cases = (
            {},
            {"settings": {}},
            {
                "settings": {
                    "target_credits": {
                        "min": None,
                        "preferred": "",
                        "max": " ",
                    }
                }
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            for index, request in enumerate(cases):
                with self.subTest(index=index):
                    path = Path(tmp) / f"request-{index}.json"
                    path.write_text(json.dumps(request), encoding="utf-8")
                    with self.assertRaisesRegex(
                        planner_sources.PlannerSourceError,
                        r"^request\.settings\.target_credits",
                    ):
                        planner_sources.load_request(path)

    def test_transcript_missing_and_explicit_empty_remain_distinct(self):
        missing, missing_report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request.json",
        )
        explicit, explicit_report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.json",
            FIXTURES / "request.json",
            None,
            None,
            FIXTURES / "transcript-empty.json",
        )

        self.assertNotIn("transcript", missing)
        self.assertEqual(explicit["transcript"], [])
        self.assertFalse(missing_report["sources"]["transcript"]["provided"])
        self.assertTrue(explicit_report["sources"]["transcript"]["provided"])
        self.assertEqual(explicit_report["source_counts"]["transcript"], 0)

    def test_json_yaml_and_csv_course_collections_preserve_order(self):
        cases = (
            ("catalog.json", "CAT-JSON-01", "json"),
            ("catalog.yaml", "CAT-YAML-01", "yaml"),
            ("catalog.csv", "CAT1003-01", "csv"),
        )
        for filename, expected_id, expected_format in cases:
            with self.subTest(filename=filename):
                data, report = planner_sources.assemble_planner_input(
                    FIXTURES / filename,
                    FIXTURES / "request.json",
                )
                self.assertEqual(data["candidate_courses"][0]["id"], expected_id)
                self.assertEqual(report["sources"]["catalog"]["format"], expected_format)
                self.assertEqual(report["source_counts"]["catalog"], 1)

    def test_xlsx_uses_catalog_report_for_sheet_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "catalog.xlsx"
            _write_xlsx(
                workbook,
                [
                    ("说明", [["说明"], ["合成测试"]]),
                    ("开课数据", _catalog_rows("CAT1004", "XLSX目录课程")),
                    ("备用数据", _catalog_rows("CAT1005", "备用目录课程")),
                ],
            )

            data, report = planner_sources.assemble_planner_input(
                workbook,
                FIXTURES / "request.json",
            )

        catalog_report = report["sources"]["catalog"]
        self.assertEqual(data["candidate_courses"][0]["id"], "CAT1004-01")
        self.assertEqual(catalog_report["available_sheets"], ["说明", "开课数据", "备用数据"])
        self.assertEqual(catalog_report["selected_sheet"], "开课数据")
        self.assertEqual(
            catalog_report["skipped_sheets"][0]["sheet"],
            "说明",
        )
        self.assertIn(
            "missing columns",
            catalog_report["skipped_sheets"][0]["reason"],
        )
        self.assertEqual(
            catalog_report["skipped_sheets"][1],
            {
                "sheet": "备用数据",
                "reason": "additional_valid_sheet_not_merged",
            },
        )
        self.assertEqual(report["warnings"][0]["source"], "catalog")
        self.assertIn("multiple valid catalog worksheets", report["warnings"][0]["message"])

    def test_named_xlsx_sheet_is_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "catalog.xlsx"
            _write_xlsx(
                workbook,
                [
                    ("第一数据", _catalog_rows("CAT1006", "第一课程")),
                    ("指定数据", _catalog_rows("CAT1007", "指定课程")),
                ],
            )

            data, report = planner_sources.assemble_planner_input(
                workbook,
                FIXTURES / "request.json",
                catalog_sheet="指定数据",
            )

        self.assertEqual(data["candidate_courses"][0]["course_code"], "CAT1007")
        self.assertEqual(report["sources"]["catalog"]["selected_sheet"], "指定数据")
        self.assertEqual(
            report["sources"]["catalog"]["skipped_sheets"],
            [{"sheet": "第一数据", "reason": "not_selected"}],
        )

    def test_collection_errors_use_stable_source_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_catalog = Path(tmp) / "bad.json"
            bad_catalog.write_text(
                json.dumps({"courses": {"not": "a list"}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                planner_sources.PlannerSourceError,
                r"^catalog\.courses must be a list$",
            ):
                planner_sources.assemble_planner_input(
                    bad_catalog,
                    FIXTURES / "request.json",
                )

            bad_transcript = Path(tmp) / "transcript.json"
            bad_transcript.write_text(
                json.dumps({"completed_courses": {}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                planner_sources.PlannerSourceError,
                r"^transcript\.completed_courses must be a list$",
            ):
                planner_sources.assemble_planner_input(
                    FIXTURES / "catalog.json",
                    FIXTURES / "request.json",
                    None,
                    None,
                    bad_transcript,
                )

    @staticmethod
    def _request():
        return {
            "student_profile": {},
            "preferences": {},
            "settings": {
                "target_credits": {
                    "min": 12,
                    "preferred": None,
                    "max": None,
                }
            },
            "constraints": {},
        }


def _catalog_rows(course_code, course_name):
    return [
        [
            "课程号",
            "课堂号",
            "课程名称",
            "教师姓名",
            "学分",
            "总学时",
            "上课时间",
            "上课地点",
            "校区",
        ],
        [
            course_code,
            "01",
            course_name,
            "测试教师",
            "2",
            "32",
            "星期五1-2节 1-3周",
            "西区3A101",
            "西区",
        ],
    ]


def _write_xlsx(path, sheets):
    content_type_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml"/>'
        f"{content_type_overrides}</Types>"
    )
    root_relationships = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    sheet_entries = "".join(
        f'<sheet name="{escape(name, quote=True)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, (name, _) in enumerate(sheets, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_entries}</sheets></workbook>"
    )
    relationships = "".join(
        f'<Relationship Id="rId{index}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    workbook_relationships = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{relationships}</Relationships>"
    )

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_relationships)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_relationships)
        for index, (_, rows) in enumerate(sheets, start=1):
            archive.writestr(
                f"xl/worksheets/sheet{index}.xml",
                _worksheet_xml(rows),
            )


def _worksheet_xml(rows):
    xml_rows = []
    for row_number, row in enumerate(rows, start=1):
        cells = []
        for column_number, value in enumerate(row, start=1):
            reference = f"{_column_name(column_number)}{row_number}"
            cells.append(
                f'<c r="{reference}" t="inlineStr"><is><t>'
                f"{escape(str(value))}</t></is></c>"
            )
        xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )


def _column_name(number):
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(ord("A") + remainder) + result
    return result


if __name__ == "__main__":
    unittest.main()

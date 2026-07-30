import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "training-plan"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import ingest_training_plan


class TrainingPlanIngestionTests(unittest.TestCase):
    def test_json_object_normalizes_course_and_credit_bucket(self):
        report = ingest_training_plan.load_training_plan_with_report(FIXTURES / "plan.json")

        self.assertEqual(report["source_format"], "json")
        self.assertEqual(report["available_sheets"], [])
        self.assertEqual(report["column_mapping"], {})
        course, bucket = report["requirements"]
        self.assertEqual(course["requirement_type"], "course")
        self.assertEqual(course["course_codes"], ["MATH1001"])
        self.assertEqual(course["course_code"], "MATH1001")
        self.assertTrue(course["required"])
        self.assertEqual(course["required_credits"], 4)
        self.assertEqual(course["term_sensitivity"], {"recommended_term": 1})
        self.assertEqual(course["source"], "json")
        self.assertEqual(course["source_record"]["row"], 1)
        self.assertEqual(course["source_record"]["column_mapping"]["course_code"], "course_code")
        self.assertEqual(bucket["requirement_type"], "credit_bucket")
        self.assertEqual(bucket["course_codes"], ["HUM1001", "HUM1002"])
        self.assertEqual(bucket["term_sensitivity"], {"required_by_term": 6})

    def test_json_top_level_list_is_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "requirements.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": "LIST-1",
                            "type": "course",
                            "course_name": "明确类型但暂无课程号",
                            "required": "yes",
                            "required_credits": 1.5,
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            requirements = ingest_training_plan.load_training_plan(path)

        self.assertEqual(requirements[0]["id"], "LIST-1")
        self.assertEqual(requirements[0]["course_codes"], [])
        self.assertTrue(requirements[0]["required"])
        self.assertEqual(requirements[0]["required_credits"], 1.5)

    def test_yaml_requirements_and_nested_term_fields_are_supported(self):
        requirements = ingest_training_plan.load_training_plan(FIXTURES / "plan.yaml")

        course, group = requirements
        self.assertEqual(course["requirement_type"], "course")
        self.assertTrue(course["required"])
        self.assertEqual(
            course["term_sensitivity"],
            {"recommended_term": 2, "applies_to_terms": ["2026秋"]},
        )
        self.assertEqual(group["requirement_type"], "group")
        self.assertEqual(group["course_codes"], ["PHY1001", "PHY1002"])
        self.assertFalse(group["required"])
        self.assertEqual(group["term_sensitivity"], {"required_by_term": 4})
        self.assertEqual(group["source"], "yaml")

    def test_csv_maps_columns_and_parses_separators_booleans_credits_and_terms(self):
        report = ingest_training_plan.load_training_plan_with_report(FIXTURES / "plan.csv")

        self.assertEqual(report["source_format"], "csv")
        self.assertIsNone(report["selected_sheet"])
        self.assertEqual(report["column_mapping"]["requirement_type"], "要求类型")
        course, group, bucket = report["requirements"]
        self.assertEqual(course["course_codes"], ["MATH1001", "MATH1002"])
        self.assertTrue(course["required"])
        self.assertEqual(course["term_sensitivity"], {"recommended_term": 1, "required_by_term": 2})
        self.assertEqual(group["course_codes"], ["CS1001", "CS1002", "CS1003"])
        self.assertFalse(group["required"])
        self.assertEqual(bucket["course_codes"], ["HUM1001", "HUM1002"])
        self.assertFalse(bucket["required"])
        self.assertEqual(bucket["required_credits"], 2)
        self.assertEqual(group["source_record"]["row"], 3)
        self.assertEqual(
            group["source_record"]["column_mapping"]["course_codes"],
            "允许课程号列表",
        )
        self.assertEqual(group["source_record"]["raw_row"]["课程名称"], "计算机基础课程组")

    def test_xlsx_scans_past_cover_sheet(self):
        rows = [
            ["培养方案导出说明"],
            ["要求编号", "要求类型", "课程号", "课程名称", "是否必修", "要求学分"],
            ["XLSX-1", "", "CS2001", "数据结构（匿名）", "是", "3"],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "cover-first.xlsx"
            _write_xlsx(
                workbook,
                [
                    ("封面", [["培养方案封面"], ["不含要求数据"]]),
                    ("要求数据", rows),
                ],
            )

            report = ingest_training_plan.load_training_plan_with_report(workbook)

        self.assertEqual(report["available_sheets"], ["封面", "要求数据"])
        self.assertEqual(report["selected_sheet"], "要求数据")
        self.assertEqual(report["requirements"][0]["requirement_type"], "course")
        self.assertEqual(report["requirements"][0]["source_record"]["sheet"], "要求数据")
        self.assertEqual(report["requirements"][0]["source_record"]["row"], 3)
        self.assertEqual(report["skipped_sheets"][0]["sheet"], "封面")

    def test_xlsx_multiple_valid_sheets_selects_first_warns_and_does_not_merge(self):
        first = _table_rows("FIRST", "MATH2001")
        second = _table_rows("SECOND", "CS2002")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "multiple.xlsx"
            _write_xlsx(workbook, [("数据甲", first), ("数据乙", second)])

            report = ingest_training_plan.load_training_plan_with_report(workbook)

        self.assertEqual(report["selected_sheet"], "数据甲")
        self.assertEqual([item["id"] for item in report["requirements"]], ["FIRST"])
        self.assertEqual(
            report["skipped_sheets"],
            [{"sheet": "数据乙", "reason": "additional_valid_sheet_not_merged"}],
        )
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("multiple valid training-plan worksheets", report["warnings"][0])
        self.assertIn("did not merge worksheets", report["warnings"][0])

    def test_xlsx_explicit_sheet_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "selected.xlsx"
            _write_xlsx(
                workbook,
                [
                    ("第一张", _table_rows("FIRST", "MATH2001")),
                    ("指定表", _table_rows("SECOND", "CS2002")),
                ],
            )

            report = ingest_training_plan.load_training_plan_with_report(
                workbook,
                sheet="指定表",
            )

        self.assertEqual(report["selected_sheet"], "指定表")
        self.assertEqual(report["requirements"][0]["course_code"], "CS2002")
        self.assertEqual(
            report["skipped_sheets"],
            [{"sheet": "第一张", "reason": "not_selected"}],
        )
        self.assertEqual(report["warnings"], [])

    def test_required_boolean_values_are_deterministic(self):
        cases = [
            (True, True),
            (False, False),
            (1, True),
            (0, False),
            ("yes", True),
            ("no", False),
            ("必修", True),
            ("选修", False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for index, (raw, expected) in enumerate(cases):
                path = Path(tmp) / f"bool-{index}.json"
                path.write_text(
                    json.dumps(
                        [
                            {
                                "id": f"BOOL-{index}",
                                "course_code": f"TEST{index}",
                                "required": raw,
                            }
                        ],
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                with self.subTest(raw=raw):
                    self.assertIs(
                        ingest_training_plan.load_training_plan(path)[0]["required"],
                        expected,
                    )

    def test_invalid_requirement_type_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid-type.json"
            path.write_text(
                json.dumps([{"id": "BAD", "type": "bundle", "course_code": "BAD1001"}]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ingest_training_plan.TrainingPlanIngestionError,
                "invalid requirement type.*bundle",
            ):
                ingest_training_plan.load_training_plan(path)

    def test_invalid_credit_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid-credit.json"
            path.write_text(
                json.dumps(
                    [
                        {
                            "id": "BAD-CREDIT",
                            "type": "course",
                            "course_code": "BAD1002",
                            "required_credits": "三学分",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ingest_training_plan.TrainingPlanIngestionError,
                "invalid required_credits.*三学分",
            ):
                ingest_training_plan.load_training_plan(path)

    def test_row_without_explicit_semantics_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "no-semantics.csv"
            path.write_text(
                "要求类型,课程号,要求学分,课程名称\n,,,仅凭名称无法判断\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ingest_training_plan.TrainingPlanIngestionError,
                "row 2 has no course code, requirement type, or explicit required-credit value",
            ):
                ingest_training_plan.load_training_plan(path)

    def test_group_members_are_not_inferred_from_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing-members.csv"
            path.write_text(
                "要求类型,允许课程号列表,课程名称,要求学分\n"
                "group,,人工智能课程组,3\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ingest_training_plan.TrainingPlanIngestionError,
                "group requires explicit course_codes.*never inferred",
            ):
                ingest_training_plan.load_training_plan(path)

    def test_credit_without_type_does_not_imply_credit_bucket(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "credit-only.json"
            path.write_text(
                json.dumps([{"id": "CREDIT-ONLY", "required_credits": 6}]),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ingest_training_plan.TrainingPlanIngestionError,
                "requires an explicit requirement type.*do not imply",
            ):
                ingest_training_plan.load_training_plan(path)


def _table_rows(requirement_id: str, course_code: str) -> list[list[str]]:
    return [
        ["要求编号", "要求类型", "课程号", "课程名称", "是否必修", "要求学分"],
        [requirement_id, "course", course_code, f"{requirement_id}课程", "true", "3"],
    ]


def _write_xlsx(path: Path, sheets: list[tuple[str, list[list[str]]]]) -> None:
    worksheet_documents = []
    for _, sheet_rows in sheets:
        xml_rows = []
        for row_number, row in enumerate(sheet_rows, start=1):
            cells = []
            for column_number, value in enumerate(row, start=1):
                reference = f"{_column_name(column_number)}{row_number}"
                cells.append(
                    f'<c r="{reference}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
                )
            xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
        worksheet_documents.append(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
        )

    worksheet_overrides = "\n".join(
        f'  <Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    content_types = f"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
{worksheet_overrides}
</Types>"""
    root_relationships = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
    sheet_entries = "".join(
        f'<sheet name="{_xml_attribute(name)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, (name, _) in enumerate(sheets, start=1)
    )
    workbook = f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>{sheet_entries}</sheets>
</workbook>"""
    worksheet_relationships = "\n".join(
        f'  <Relationship Id="rId{index}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    workbook_relationships = f"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
{worksheet_relationships}
</Relationships>"""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_relationships)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_relationships)
        for index, worksheet in enumerate(worksheet_documents, start=1):
            archive.writestr(f"xl/worksheets/sheet{index}.xml", worksheet)


def _column_name(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(ord("A") + remainder) + result
    return result


def _xml_attribute(value: str) -> str:
    return escape(value, {'"': "&quot;"})


if __name__ == "__main__":
    unittest.main()

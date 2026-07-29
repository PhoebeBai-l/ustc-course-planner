import csv
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from xml.sax.saxutils import escape


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "input-adapters"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import ingest_catalog_excel
import normalize_courses


class InputAdapterTests(unittest.TestCase):
    def test_csv_fixture_generates_auditable_course_objects(self):
        courses = ingest_catalog_excel.load_catalog(FIXTURES / "catalog.csv")

        self.assertEqual(len(courses), 2)
        first = courses[0]
        self.assertEqual(first["id"], "MATH1001-01")
        self.assertEqual(first["course_code"], "MATH1001")
        self.assertEqual(first["class_code"], "01")
        self.assertEqual(first["course_name"], "高等数学（匿名）")
        self.assertEqual(first["teacher"], "匿名教师甲")
        self.assertEqual(first["credits"], 4)
        self.assertEqual(first["hours"], 80)
        self.assertEqual(first["campus"], "west")
        self.assertEqual(first["location"], "西区3A101")
        self.assertEqual(first["source"], "csv")
        self.assertEqual(first["confidence"], "high")
        self.assertEqual(first["meetings"][0]["weekday"], 1)
        self.assertEqual(first["meetings"][0]["periods"], [1, 2])
        self.assertEqual(first["meetings"][0]["weeks"], list(range(1, 17)))
        self.assertEqual(first["source_record"]["row"], 2)
        self.assertEqual(first["source_record"]["column_mapping"]["course_code"], "课程号")
        self.assertEqual(first["source_record"]["raw_row"]["教师姓名"], "匿名教师甲")

        second = courses[1]
        self.assertEqual(second["campus"], "high_tech")
        self.assertEqual(len(second["meetings"]), 2)
        self.assertEqual(second["meetings"][0]["weekday"], 2)
        self.assertEqual(second["meetings"][0]["periods"], [3, 4])
        self.assertEqual(second["meetings"][0]["weeks"], [1, 3, 5, 7])
        self.assertEqual(second["meetings"][1]["weekday"], 4)
        self.assertEqual(second["meetings"][1]["weeks"], [2, 4, 6, 8])

    def test_csv_report_keeps_compatibility_without_a_selected_sheet(self):
        report = ingest_catalog_excel.load_catalog_with_report(FIXTURES / "catalog.csv")

        self.assertEqual(
            [course["id"] for course in report["courses"]],
            [course["id"] for course in ingest_catalog_excel.load_catalog(FIXTURES / "catalog.csv")],
        )
        self.assertEqual(report["available_sheets"], [])
        self.assertIsNone(report["selected_sheet"])
        self.assertEqual(report["skipped_sheets"], [])
        self.assertEqual(report["warnings"], [])

    def test_xlsx_fixture_generates_same_verifiable_fields(self):
        rows = _fixture_rows(FIXTURES / "catalog.csv")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "anonymous-catalog.xlsx"
            _write_xlsx(workbook, [["匿名开课数据"], *rows])

            courses = ingest_catalog_excel.load_catalog(workbook)

        self.assertEqual([course["id"] for course in courses], ["MATH1001-01", "CS2001-02"])
        self.assertEqual(courses[0]["source"], "xlsx")
        self.assertEqual(courses[0]["source_record"]["sheet"], "匿名开课")
        self.assertEqual(courses[0]["source_record"]["row"], 3)
        self.assertEqual(courses[1]["meetings"][1]["periods"], [6, 7])
        self.assertEqual(courses[1]["source_record"]["raw_row"]["课程名称"], "数据结构（匿名）")

    def test_xlsx_scans_past_cover_sheet_and_reports_source(self):
        rows = _fixture_rows(FIXTURES / "catalog.csv")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "cover-first.xlsx"
            _write_xlsx(
                workbook,
                sheets=[
                    ("封面", [["匿名导出封面"], ["此表不含开课数据"]]),
                    ("空模板", [rows[0]]),
                    ("开课数据", [["匿名开课数据"], *rows]),
                ],
            )

            report = ingest_catalog_excel.load_catalog_with_report(workbook)

        self.assertEqual(report["available_sheets"], ["封面", "空模板", "开课数据"])
        self.assertEqual(report["selected_sheet"], "开课数据")
        self.assertEqual(report["skipped_sheets"][0]["sheet"], "封面")
        self.assertIn("missing columns", report["skipped_sheets"][0]["reason"])
        self.assertEqual(report["skipped_sheets"][1]["sheet"], "空模板")
        self.assertIn("no course rows found after header", report["skipped_sheets"][1]["reason"])
        self.assertEqual(report["courses"][0]["source_record"]["sheet"], "开课数据")
        self.assertEqual(report["courses"][0]["source_record"]["row"], 3)
        self.assertEqual(report["courses"][0]["source_record"]["raw_row"]["课程号"], "MATH1001")

    def test_cli_and_normalizer_select_named_worksheet(self):
        first_rows = _fixture_rows(FIXTURES / "catalog.csv")
        second_rows = _catalog_rows_with_prefix("ALT")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "named-sheet.xlsx"
            ingested_output = Path(tmp) / "ingested.json"
            normalized_output = Path(tmp) / "normalized.json"
            _write_xlsx(
                workbook,
                sheets=[
                    ("第一数据表", first_rows),
                    ("指定数据表", second_rows),
                ],
            )

            ingest_exit = ingest_catalog_excel.main(
                [
                    str(workbook),
                    "--sheet",
                    "指定数据表",
                    "--output",
                    str(ingested_output),
                ]
            )
            normalize_exit = normalize_courses.main(
                [
                    str(workbook),
                    "--sheet",
                    "指定数据表",
                    "--output",
                    str(normalized_output),
                ]
            )

            ingested = json.loads(ingested_output.read_text(encoding="utf-8"))
            normalized = json.loads(normalized_output.read_text(encoding="utf-8"))

        self.assertEqual(ingest_exit, 0)
        self.assertEqual(ingested["selected_sheet"], "指定数据表")
        self.assertEqual(ingested["courses"][0]["course_code"], "ALTMATH1001")
        self.assertEqual(ingested["skipped_sheets"], [{"sheet": "第一数据表", "reason": "not_selected"}])
        self.assertEqual(normalize_exit, 0)
        self.assertEqual(normalized["candidate_courses"][0]["course_code"], "ALTMATH1001")
        self.assertEqual(normalized["candidate_courses"][0]["source_record"]["sheet"], "指定数据表")

    def test_cli_rejects_missing_or_incomplete_named_worksheet(self):
        rows = _fixture_rows(FIXTURES / "catalog.csv")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "invalid-sheet-selection.xlsx"
            output = Path(tmp) / "out.json"
            _write_xlsx(
                workbook,
                sheets=[
                    ("封面", [["课程号", "课程名称", "上课时间"], ["MISS1", "缺列课程", "星期一1-2节 1-16周"]]),
                    ("开课数据", rows),
                ],
            )

            with redirect_stdout(io.StringIO()) as captured:
                missing_exit = ingest_catalog_excel.main(
                    [str(workbook), "--sheet", "不存在", "--output", str(output)]
                )
            missing_message = captured.getvalue()
            with self.assertRaisesRegex(
                ingest_catalog_excel.CatalogIngestionError,
                "worksheet '封面' is not a valid catalog data sheet.*missing columns",
            ):
                ingest_catalog_excel.load_catalog_with_report(workbook, sheet="封面")

        self.assertEqual(missing_exit, 1)
        self.assertIn("worksheet '不存在' does not exist", missing_message)
        self.assertFalse(output.exists())

    def test_multiple_valid_worksheets_warn_and_do_not_merge(self):
        first_rows = _fixture_rows(FIXTURES / "catalog.csv")
        second_rows = _catalog_rows_with_prefix("ALT")
        with tempfile.TemporaryDirectory() as tmp:
            workbook = Path(tmp) / "multiple-valid.xlsx"
            _write_xlsx(
                workbook,
                sheets=[
                    ("数据甲", first_rows),
                    ("数据乙", second_rows),
                ],
            )

            report = ingest_catalog_excel.load_catalog_with_report(workbook)

        self.assertEqual(report["selected_sheet"], "数据甲")
        self.assertEqual([course["course_code"] for course in report["courses"]], ["MATH1001", "CS2001"])
        self.assertEqual(
            report["skipped_sheets"],
            [{"sheet": "数据乙", "reason": "additional_valid_sheet_not_merged"}],
        )
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("multiple valid catalog worksheets", report["warnings"][0])
        self.assertIn("did not merge worksheets", report["warnings"][0])

    def test_normalizer_accepts_csv_and_preserves_source_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "normalized.json"

            exit_code = normalize_courses.main(
                [str(FIXTURES / "catalog.csv"), "--output", str(output)]
            )

            self.assertEqual(exit_code, 0)
            normalized = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(normalized["candidate_courses"]), 2)
            course = normalized["candidate_courses"][0]
            self.assertEqual(course["source"], "csv")
            self.assertEqual(course["source_record"]["row"], 2)
            self.assertEqual(course["meetings"][0]["weekday"], 1)

    def test_unparseable_time_is_rejected_without_default_meeting(self):
        with self.assertRaisesRegex(
            ingest_catalog_excel.CatalogIngestionError,
            "cannot parse meeting.*weekday",
        ):
            ingest_catalog_excel.load_catalog(FIXTURES / "catalog_bad_time.csv")

    def test_missing_columns_are_reported(self):
        with self.assertRaisesRegex(
            ingest_catalog_excel.CatalogIngestionError,
            "missing columns: class_code, teacher, credits, hours, location",
        ):
            ingest_catalog_excel.load_catalog(FIXTURES / "catalog_missing_columns.csv")

    def test_json_course_without_time_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "courses.json"
            output = Path(tmp) / "normalized.json"
            source.write_text(
                json.dumps([{"course_code": "NO-TIME", "course_name": "待确认课程"}], ensure_ascii=False),
                encoding="utf-8",
            )

            exit_code = normalize_courses.main([str(source), "--output", str(output)])

            self.assertEqual(exit_code, 1)
            self.assertFalse(output.exists())

    def test_legacy_json_top_level_meeting_fields_remain_supported(self):
        course = normalize_courses.normalize_course(
            {
                "course_code": "LEGACY1001",
                "class_code": "01",
                "course_name": "兼容课程",
                "meetings": [],
                "weekday": 3,
                "periods": [5, 6],
                "weeks": "1-3,5",
                "location": "东区2201",
            },
            1,
        )

        self.assertEqual(course["meetings"][0]["weekday"], 3)
        self.assertEqual(course["meetings"][0]["periods"], [5, 6])
        self.assertEqual(course["meetings"][0]["weeks"], [1, 2, 3, 5])
        self.assertEqual(course["meetings"][0]["campus"], "east")


def _fixture_rows(path: Path) -> list[list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [list(row) for row in csv.reader(handle)]


def _catalog_rows_with_prefix(prefix: str) -> list[list[str]]:
    rows = _fixture_rows(FIXTURES / "catalog.csv")
    copied = [list(row) for row in rows]
    for row in copied[1:]:
        row[0] = prefix + row[0]
    return copied


def _write_xlsx(
    path: Path,
    rows: list[list[str]] | None = None,
    *,
    sheets: list[tuple[str, list[list[str]]]] | None = None,
) -> None:
    if sheets is None:
        if rows is None:
            raise ValueError("rows or sheets is required")
        sheets = [("匿名开课", rows)]
    elif rows is not None:
        raise ValueError("provide rows or sheets, not both")

    strings: list[str] = []
    indexes: dict[str, int] = {}
    worksheet_documents = []
    for _, sheet_rows in sheets:
        xml_rows = []
        for row_number, row in enumerate(sheet_rows, start=1):
            cells = []
            for column_number, value in enumerate(row, start=1):
                if value not in indexes:
                    indexes[value] = len(strings)
                    strings.append(value)
                reference = f"{_column_name(column_number)}{row_number}"
                cells.append(f'<c r="{reference}" t="s"><v>{indexes[value]}</v></c>')
            xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
        worksheet_documents.append(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            + "".join(xml_rows)
            + "</sheetData></worksheet>"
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
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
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
  <Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>"""
    shared_strings = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f"<si><t>{escape(value)}</t></si>" for value in strings)
        + "</sst>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_relationships)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_relationships)
        archive.writestr("xl/sharedStrings.xml", shared_strings)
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

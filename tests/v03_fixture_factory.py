"""Standard-library factories for anonymous v0.3 source workbooks."""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape


CATALOG_ROWS = [
    ["课程号", "课堂号", "课程名称", "教师", "学分", "总学时", "上课时间", "上课地点", "校区"],
    ["SYN1001", "01", "合成课程甲", "匿名教师甲", "2", "32", "星期一1-2节 1-4周", "西区合成教室101", "西区"],
    ["SYN1002", "01", "合成课程乙", "匿名教师乙", "2", "32", "星期二1-2节 1-4周", "西区合成教室102", "西区"],
    ["SYN1003", "01", "合成课程丙", "匿名教师丙", "2", "32", "星期三1-2节 1-4周", "西区合成教室103", "西区"],
    ["SYN1004", "01", "合成课程丁", "匿名教师丁", "2", "32", "星期四1-2节 1-4周", "西区合成教室104", "西区"],
]

ALTERNATE_CATALOG_ROWS = [
    CATALOG_ROWS[0],
    ["ALT2001", "01", "合成备用课程", "匿名教师己", "2", "32", "星期六1-2节 1-4周", "西区合成教室301", "西区"],
]

EXISTING_ROWS = [
    CATALOG_ROWS[0],
    ["BASE1001", "01", "合成已有课程", "匿名教师戊", "2", "32", "星期五1-2节 1-4周", "西区合成教室201", "西区"],
]

TRAINING_ROWS = [
    [
        "id",
        "requirement_type",
        "course_code",
        "course_codes",
        "course_name",
        "required",
        "required_credits",
        "recommended_term",
        "required_by_term",
    ],
    ["TR-COURSE", "course", "SYN1001", "", "合成必修课程", "true", "2", "1", ""],
    ["TR-GROUP", "group", "", "SYN1002;SYN1003", "合成课程组", "false", "2", "", "2"],
    ["TR-BUCKET", "credit_bucket", "", "SYN1003;SYN1004", "合成学分桶", "false", "2", "", "4"],
]

ALTERNATE_TRAINING_ROWS = [
    TRAINING_ROWS[0],
    ["TR-ALT", "course", "ALT2001", "", "合成备用要求", "true", "2", "2", ""],
]

_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def write_catalog_xlsx(output_dir: str | Path, *, multiple_valid: bool = False) -> Path:
    """Write a cover-first catalog workbook inside an existing caller directory."""
    sheets = [
        ("封面", [["匿名合成开课数据"], ["此工作表不含开课记录"]]),
        ("开课数据", CATALOG_ROWS),
    ]
    if multiple_valid:
        sheets.append(("备用开课数据", ALTERNATE_CATALOG_ROWS))
    return _write_xlsx(_output_path(output_dir, "catalog.xlsx"), sheets)


def write_existing_schedule_csv(output_dir: str | Path) -> Path:
    """Write the synthetic existing schedule as deterministic UTF-8 CSV."""
    path = _output_path(output_dir, "existing.csv")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerows(EXISTING_ROWS)
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="\n")
    return path


def write_existing_schedule_xlsx(output_dir: str | Path) -> Path:
    """Write a cover-first existing-schedule workbook."""
    return _write_xlsx(
        _output_path(output_dir, "existing.xlsx"),
        [
            ("封面", [["匿名合成已有课表"], ["此工作表不含课程记录"]]),
            ("已有课程", EXISTING_ROWS),
        ],
    )


def write_training_plan_xlsx(
    output_dir: str | Path,
    *,
    multiple_valid: bool = False,
) -> Path:
    """Write a cover-first training-plan workbook with optional second valid table."""
    sheets = [
        ("封面", [["匿名合成培养方案"], ["此工作表不含培养要求"]]),
        ("培养方案", TRAINING_ROWS),
    ]
    if multiple_valid:
        sheets.append(("备用培养方案", ALTERNATE_TRAINING_ROWS))
    return _write_xlsx(_output_path(output_dir, "training.xlsx"), sheets)


def _output_path(output_dir: str | Path, filename: str) -> Path:
    directory = Path(output_dir)
    if not directory.is_dir():
        raise ValueError("output_dir must be an existing caller-provided directory")
    return directory / filename


def _write_xlsx(path: Path, sheets: list[tuple[str, list[list[str]]]]) -> Path:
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
        f'<sheet name="{_xml_attribute(name)}" sheetId="{index}" r:id="rId{index}"/>'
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

    entries = [
        ("[Content_Types].xml", content_types),
        ("_rels/.rels", root_relationships),
        ("xl/workbook.xml", workbook),
        ("xl/_rels/workbook.xml.rels", workbook_relationships),
    ]
    entries.extend(
        (f"xl/worksheets/sheet{index}.xml", _worksheet_xml(rows))
        for index, (_, rows) in enumerate(sheets, start=1)
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, contents in entries:
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o600 << 16
            archive.writestr(info, contents.encode("utf-8"))
    return path


def _worksheet_xml(rows: list[list[str]]) -> str:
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


def _column_name(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(ord("A") + remainder) + result
    return result


def _xml_attribute(value: str) -> str:
    return escape(value, {'"': "&quot;"})

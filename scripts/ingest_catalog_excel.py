#!/usr/bin/env python3
"""Ingest auditable USTC catalog rows from CSV or XLSX exports."""

from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
import zipfile
from io import StringIO
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

import planner_core


class CatalogIngestionError(ValueError):
    """Raised when a catalog export cannot be mapped without inventing data."""


COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "course_code": ("课程号", "课程代码", "课程编号", "课号"),
    "class_code": ("课堂号", "教学班号", "教学班", "班级号", "课序号"),
    "course_name": ("课程名称", "课程名", "中文课程名称"),
    "teacher": ("教师姓名", "教师", "任课教师", "授课教师"),
    "credits": ("学分", "课程学分"),
    "hours": ("总学时", "学时", "课程学时"),
    "weeks": ("周次", "上课周次", "教学周"),
    "weekday": ("星期", "上课星期", "周几"),
    "periods": ("节次", "上课节次", "课节"),
    "time": ("上课时间", "教学时间", "时间"),
    "location": ("上课地点", "教学地点", "地点", "教室"),
    "campus": ("校区", "上课校区", "开课校区"),
}

REQUIRED_COLUMNS = (
    "course_code",
    "class_code",
    "course_name",
    "teacher",
    "credits",
    "hours",
    "location",
)

_WEEKDAY_NAMES = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "日": 7,
    "天": 7,
}

_XLSX_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XLSX_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest a USTC catalog .xlsx or .csv export.")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sheet", help="XLSX worksheet name. By default, scan for the first valid data sheet.")
    args = parser.parse_args(argv)

    try:
        report = load_catalog_with_report(args.input, sheet=args.sheet)
    except CatalogIngestionError as exc:
        print(f"ERROR: {exc}")
        return 1
    output = {
        "source_file": str(Path(args.input).resolve()),
        **report,
    }
    Path(args.output).write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {len(report['courses'])} catalog courses to {args.output}")
    return 0


def load_catalog(path: str | Path, sheet: str | None = None) -> list[dict[str, Any]]:
    """Load catalog courses while preserving the original list-returning interface."""
    return load_catalog_with_report(path, sheet=sheet)["courses"]


def load_catalog_with_report(path: str | Path, sheet: str | None = None) -> dict[str, Any]:
    """Load courses plus deterministic worksheet selection diagnostics."""
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix == ".csv":
        if sheet is not None:
            raise CatalogIngestionError("--sheet is only valid for .xlsx catalog input")
        rows, source_details = read_csv_rows(source)
        courses = rows_to_courses(rows, source, source_details)
        return {
            "courses": courses,
            "available_sheets": [],
            "selected_sheet": None,
            "skipped_sheets": [],
            "warnings": [],
        }
    elif suffix == ".xlsx":
        selection = _select_xlsx_sheet(source, sheet=sheet)
        courses = rows_to_courses(selection["rows"], source, selection["source_details"])
        return {
            "courses": courses,
            "available_sheets": selection["available_sheets"],
            "selected_sheet": selection["source_details"]["sheet"],
            "skipped_sheets": selection["skipped_sheets"],
            "warnings": selection["warnings"],
        }
    else:
        raise CatalogIngestionError(f"unsupported catalog format {suffix or '(missing)'}; expected .csv or .xlsx")


def read_csv_rows(path: Path) -> tuple[list[tuple[int, list[Any]]], dict[str, Any]]:
    raw = path.read_bytes()
    encoding = "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        encoding = "gb18030"
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError as exc:
            raise CatalogIngestionError(f"{path}: CSV must be UTF-8 or GB18030") from exc

    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    rows = [(number, list(row)) for number, row in enumerate(csv.reader(StringIO(text), dialect), start=1)]
    return rows, {"format": "csv", "encoding": encoding, "sheet": ""}


def read_xlsx_rows(
    path: Path,
    sheet: str | None = None,
) -> tuple[list[tuple[int, list[Any]]], dict[str, Any]]:
    """Return rows from the selected XLSX data sheet."""
    selection = _select_xlsx_sheet(path, sheet=sheet)
    return selection["rows"], selection["source_details"]


def _select_xlsx_sheet(path: Path, sheet: str | None = None) -> dict[str, Any]:
    sheets = _read_xlsx_sheets(path)
    available_sheets = [item["name"] for item in sheets]
    if not sheets:
        raise CatalogIngestionError(f"{path}: XLSX workbook has no worksheet")

    assessments = []
    for item in sheets:
        if item["error"]:
            reason = item["error"]
            valid = False
        else:
            try:
                _validate_sheet_table(item["rows"], f"{path} worksheet {item['name']!r}")
            except CatalogIngestionError as exc:
                reason = str(exc)
                valid = False
            else:
                reason = ""
                valid = True
        assessments.append({**item, "valid": valid, "reason": reason})

    if sheet is not None:
        selected = next((item for item in assessments if item["name"] == sheet), None)
        if selected is None:
            available = ", ".join(repr(name) for name in available_sheets)
            raise CatalogIngestionError(
                f"{path}: worksheet {sheet!r} does not exist; available worksheets: {available}"
            )
        if not selected["valid"]:
            raise CatalogIngestionError(
                f"{path}: worksheet {sheet!r} is not a valid catalog data sheet: {selected['reason']}"
            )
        skipped_sheets = [
            {"sheet": item["name"], "reason": "not_selected"}
            for item in assessments
            if item["name"] != sheet
        ]
        return {
            "rows": selected["rows"],
            "source_details": {"format": "xlsx", "encoding": "Open XML", "sheet": selected["name"]},
            "available_sheets": available_sheets,
            "skipped_sheets": skipped_sheets,
            "warnings": [],
        }

    valid_sheets = [item for item in assessments if item["valid"]]
    if not valid_sheets:
        diagnostics = "; ".join(f"{item['name']!r}: {item['reason']}" for item in assessments)
        raise CatalogIngestionError(
            f"{path}: no worksheet contains the complete required catalog columns; {diagnostics}"
        )
    selected = valid_sheets[0]
    skipped_sheets = []
    for item in assessments:
        if item["name"] == selected["name"]:
            continue
        reason = "additional_valid_sheet_not_merged" if item["valid"] else item["reason"]
        skipped_sheets.append({"sheet": item["name"], "reason": reason})
    warnings = []
    if len(valid_sheets) > 1:
        names = ", ".join(repr(item["name"]) for item in valid_sheets)
        warnings.append(
            f"multiple valid catalog worksheets found ({names}); selected {selected['name']!r} "
            "by workbook order and did not merge worksheets"
        )
    return {
        "rows": selected["rows"],
        "source_details": {"format": "xlsx", "encoding": "Open XML", "sheet": selected["name"]},
        "available_sheets": available_sheets,
        "skipped_sheets": skipped_sheets,
        "warnings": warnings,
    }


def _read_xlsx_sheets(path: Path) -> list[dict[str, Any]]:
    try:
        with zipfile.ZipFile(path) as workbook:
            shared_strings = _read_shared_strings(workbook)
            descriptors = _workbook_sheets(workbook)
            sheets = []
            for sheet_name, sheet_path in descriptors:
                try:
                    xml = ElementTree.fromstring(workbook.read(sheet_path))
                    rows = _worksheet_rows(xml, shared_strings)
                    error = ""
                except (KeyError, ElementTree.ParseError, CatalogIngestionError) as exc:
                    rows = []
                    error = f"cannot read worksheet: {exc}"
                sheets.append({"name": sheet_name, "path": sheet_path, "rows": rows, "error": error})
    except (KeyError, ElementTree.ParseError, zipfile.BadZipFile) as exc:
        raise CatalogIngestionError(f"{path}: invalid or unsupported XLSX workbook: {exc}") from exc
    return sheets


def _worksheet_rows(
    xml: ElementTree.Element,
    shared_strings: list[str],
) -> list[tuple[int, list[Any]]]:
    rows: list[tuple[int, list[Any]]] = []
    for fallback_number, row in enumerate(xml.findall(f".//{{{_XLSX_MAIN_NS}}}row"), start=1):
        row_number = int(row.attrib.get("r", fallback_number))
        values: dict[int, Any] = {}
        for cell in row.findall(f"{{{_XLSX_MAIN_NS}}}c"):
            reference = cell.attrib.get("r", "")
            column = _column_index(reference) if reference else len(values)
            values[column] = _xlsx_cell_value(cell, shared_strings)
        width = max(values, default=-1) + 1
        rows.append((row_number, [values.get(index, "") for index in range(width)]))
    return rows


def _read_shared_strings(workbook: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in workbook.namelist():
        return []
    root = ElementTree.fromstring(workbook.read("xl/sharedStrings.xml"))
    return ["".join(node.text or "" for node in item.findall(f".//{{{_XLSX_MAIN_NS}}}t")) for item in root]


def _workbook_sheets(workbook: zipfile.ZipFile) -> list[tuple[str, str]]:
    root = ElementTree.fromstring(workbook.read("xl/workbook.xml"))
    relationships = ElementTree.fromstring(workbook.read("xl/_rels/workbook.xml.rels"))
    targets = {}
    for relationship in relationships.findall(f"{{{_PACKAGE_REL_NS}}}Relationship"):
        targets[relationship.attrib.get("Id", "")] = relationship.attrib.get("Target", "")

    descriptors = []
    for sheet in root.findall(f".//{{{_XLSX_MAIN_NS}}}sheet"):
        sheet_name = sheet.attrib.get("name", "")
        relationship_id = sheet.attrib.get(f"{{{_XLSX_REL_NS}}}id")
        if not relationship_id:
            raise CatalogIngestionError(f"XLSX worksheet {sheet_name!r} has no relationship")
        target = targets.get(relationship_id, "")
        if not target:
            raise CatalogIngestionError(
                f"XLSX worksheet {sheet_name!r} relationship {relationship_id} has no target"
            )
        if target.startswith("/"):
            sheet_path = target.lstrip("/")
        else:
            sheet_path = str(PurePosixPath("xl") / target.replace("\\", "/"))
        descriptors.append((sheet_name, sheet_path))
    return descriptors


def _column_index(reference: str) -> int:
    match = re.match(r"([A-Za-z]+)", reference)
    if not match:
        raise CatalogIngestionError(f"invalid XLSX cell reference: {reference}")
    result = 0
    for character in match.group(1).upper():
        result = result * 26 + ord(character) - ord("A") + 1
    return result - 1


def _xlsx_cell_value(cell: ElementTree.Element, shared_strings: list[str]) -> Any:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        return "".join(node.text or "" for node in cell.findall(f".//{{{_XLSX_MAIN_NS}}}t"))
    value_node = cell.find(f"{{{_XLSX_MAIN_NS}}}v")
    if value_node is None or value_node.text is None:
        return ""
    value = value_node.text
    if cell_type == "s":
        try:
            return shared_strings[int(value)]
        except (IndexError, ValueError) as exc:
            raise CatalogIngestionError(f"invalid XLSX shared string index: {value}") from exc
    if cell_type == "b":
        return value == "1"
    return value


def rows_to_courses(
    rows: list[tuple[int, list[Any]]],
    source: Path,
    source_details: dict[str, Any],
) -> list[dict[str, Any]]:
    if not rows:
        raise CatalogIngestionError(f"{source}: catalog export is empty")
    header_position, headers, mapping = _find_header(rows, source)
    courses: list[dict[str, Any]] = []
    for row_number, values in rows[header_position + 1 :]:
        if not any(_cell_text(value) for value in values):
            continue
        raw_row = {
            header: values[index] if index < len(values) else ""
            for index, header in enumerate(headers)
            if header
        }
        course = _course_from_row(
            values,
            row_number=row_number,
            headers=headers,
            mapping=mapping,
            source=source,
            source_details=source_details,
            raw_row=raw_row,
        )
        courses.append(course)
    if not courses:
        raise CatalogIngestionError(f"{source}: no course rows found after header")
    return courses


def _find_header(
    rows: list[tuple[int, list[Any]]],
    source: Path,
) -> tuple[int, list[str], dict[str, int]]:
    alias_lookup = {
        _normalize_header(alias): canonical
        for canonical, aliases in COLUMN_ALIASES.items()
        for alias in aliases
    }
    best: tuple[int, list[str], dict[str, int]] | None = None
    for position, (_, values) in enumerate(rows[:30]):
        headers = [_cell_text(value) for value in values]
        mapping: dict[str, int] = {}
        for index, header in enumerate(headers):
            canonical = alias_lookup.get(_normalize_header(header))
            if canonical and canonical not in mapping:
                mapping[canonical] = index
        if best is None or len(mapping) > len(best[2]):
            best = (position, headers, mapping)
        if _mapping_has_required_columns(mapping):
            best = (position, headers, mapping)
            break
    if best is None:
        raise CatalogIngestionError(f"{source}: could not find a recognizable header row")

    missing = [field for field in REQUIRED_COLUMNS if field not in best[2]]
    has_time = "time" in best[2]
    has_split_time = all(field in best[2] for field in ("weeks", "weekday", "periods"))
    if missing or not (has_time or has_split_time):
        problems = []
        if missing:
            problems.append(f"missing columns: {', '.join(missing)}")
        if not (has_time or has_split_time):
            problems.append("missing time columns: provide 上课时间 or 周次+星期+节次")
        raise CatalogIngestionError(f"{source}: {'; '.join(problems)}")
    return best


def _mapping_has_required_columns(mapping: dict[str, int]) -> bool:
    has_required = all(field in mapping for field in REQUIRED_COLUMNS)
    has_time = "time" in mapping
    has_split_time = all(field in mapping for field in ("weeks", "weekday", "periods"))
    return has_required and (has_time or has_split_time)


def _validate_sheet_table(
    rows: list[tuple[int, list[Any]]],
    source: str | Path,
) -> None:
    header_position, _, mapping = _find_header(rows, source)
    has_course_row = any(
        _mapped_text(values, mapping, "course_code")
        and _mapped_text(values, mapping, "course_name")
        for _, values in rows[header_position + 1 :]
    )
    if not has_course_row:
        raise CatalogIngestionError(f"{source}: no course rows found after header")


def _normalize_header(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"[\s:：*（）()]+", "", normalized)


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if re.fullmatch(r"-?\d+\.0", text):
        return text[:-2]
    return text


def _mapped_text(values: list[Any], mapping: dict[str, int], field: str) -> str:
    index = mapping.get(field)
    return _cell_text(values[index]) if index is not None and index < len(values) else ""


def _course_from_row(
    values: list[Any],
    *,
    row_number: int,
    headers: list[str],
    mapping: dict[str, int],
    source: Path,
    source_details: dict[str, Any],
    raw_row: dict[str, Any],
) -> dict[str, Any]:
    course_code = _mapped_text(values, mapping, "course_code")
    class_code = _mapped_text(values, mapping, "class_code")
    course_name = _mapped_text(values, mapping, "course_name")
    if not course_code or not course_name:
        missing = [name for name, value in (("course_code", course_code), ("course_name", course_name)) if not value]
        raise CatalogIngestionError(f"{source}: row {row_number} missing required value(s): {', '.join(missing)}")

    teacher = _mapped_text(values, mapping, "teacher")
    credits = _parse_number(_mapped_text(values, mapping, "credits"), "credits", source, row_number)
    hours = _parse_number(_mapped_text(values, mapping, "hours"), "hours", source, row_number)
    location = _mapped_text(values, mapping, "location")
    campus_text = _mapped_text(values, mapping, "campus")
    campus, campus_explicit = normalize_campus(campus_text, location)
    meetings = _meetings_from_row(values, mapping, source, row_number, location, campus)

    important_values = (class_code, teacher, location)
    confidence = "high" if all(important_values) and campus_explicit else "medium"
    source_record = {
        "file": str(source.resolve()),
        "format": source_details["format"],
        "sheet": source_details.get("sheet", ""),
        "row": row_number,
        "column_mapping": {field: headers[index] for field, index in mapping.items()},
        "raw_row": raw_row,
    }
    return {
        "id": f"{course_code}-{class_code or row_number}",
        "course_code": course_code,
        "class_code": class_code,
        "course_name": course_name,
        "teacher": teacher,
        "credits": credits,
        "hours": hours,
        "course_type": "unknown",
        "capacity": None,
        "selected": None,
        "campus": campus,
        "location": location,
        "meetings": meetings,
        "locked": False,
        "replaceable": False,
        "source": source_details["format"],
        "confidence": confidence,
        "source_record": source_record,
    }


def _parse_number(value: str, field: str, source: Path, row_number: int) -> int | float:
    if not value:
        raise CatalogIngestionError(f"{source}: row {row_number} missing {field}")
    try:
        number = float(value)
    except ValueError as exc:
        raise CatalogIngestionError(f"{source}: row {row_number} invalid {field}: {value!r}") from exc
    return int(number) if number.is_integer() else number


def normalize_campus(value: str, location: str) -> tuple[str, bool]:
    text = unicodedata.normalize("NFKC", value or "").strip().lower()
    aliases = (
        ("high_tech", ("高新", "高新校区", "高新区")),
        ("west", ("西", "西区", "西校区", "west")),
        ("east", ("东", "东区", "东校区", "east")),
        ("central", ("中", "中区", "中校区", "central")),
        ("remote", ("线上", "网络", "远程", "remote", "国金院")),
    )
    for normalized, names in aliases:
        if text in names or any(name in text for name in names if len(name) > 1):
            return normalized, True
    inferred = planner_core.infer_campus(location)
    return inferred, False


def _meetings_from_row(
    values: list[Any],
    mapping: dict[str, int],
    source: Path,
    row_number: int,
    location: str,
    campus: str,
) -> list[dict[str, Any]]:
    combined = _mapped_text(values, mapping, "time")
    if combined:
        specifications = [part.strip() for part in re.split(r"[;\n；]+", combined) if part.strip()]
    else:
        weeks = _mapped_text(values, mapping, "weeks")
        weekday = _mapped_text(values, mapping, "weekday")
        periods = _mapped_text(values, mapping, "periods")
        specifications = [f"{weeks} {weekday} {periods}".strip()]

    meetings = []
    for raw_time in specifications:
        try:
            parsed_weekday = parse_weekday(raw_time)
            parsed_periods = parse_periods(raw_time)
            parsed_weeks = parse_weeks(raw_time)
        except CatalogIngestionError as exc:
            raise CatalogIngestionError(
                f"{source}: row {row_number} cannot parse meeting {raw_time!r}: {exc}"
            ) from exc
        meetings.append(
            {
                "weekday": parsed_weekday,
                "periods": parsed_periods,
                "weeks": parsed_weeks,
                "location": location,
                "campus": campus,
                "raw_time": raw_time,
            }
        )
    if not meetings:
        raise CatalogIngestionError(f"{source}: row {row_number} has no parseable meeting")
    return meetings


def parse_weekday(value: str) -> int:
    text = unicodedata.normalize("NFKC", value).strip()
    named = re.search(r"(?:星期|周)\s*([一二三四五六七日天1-7])", text)
    if named:
        token = named.group(1)
        return int(token) if token.isdigit() else _WEEKDAY_NAMES[token]
    compact = re.match(r"\s*([1-7])\s*\(", text)
    if compact:
        return int(compact.group(1))
    if re.fullmatch(r"[1-7]", text):
        return int(text)
    raise CatalogIngestionError("weekday is missing or unrecognized")


def parse_periods(value: str) -> list[int]:
    text = unicodedata.normalize("NFKC", value).strip()
    match = re.search(r"第?\s*([0-9][0-9,\-~至、，\s]*)\s*节", text)
    if not match:
        parenthesized = re.search(r"\(\s*([0-9][0-9,\-~至、，\s]*)\s*\)", text)
        if parenthesized:
            match = parenthesized
    expression = match.group(1) if match else text if _looks_like_number_set(text) else ""
    if not expression:
        raise CatalogIngestionError("periods are missing or unrecognized")
    return _expand_number_set(expression, minimum=1, maximum=13, label="period")


def parse_weeks(value: str) -> list[int]:
    text = unicodedata.normalize("NFKC", value).strip()
    match = re.search(
        r"(?:第\s*)?([0-9][0-9,\-~至、，\s]*)\s*周(?:次)?"
        r"(?:\s*[\(\[]?\s*([单双])(?:周)?\s*[\)\]]?)?",
        text,
    )
    parity = ""
    if match:
        expression = match.group(1)
        parity = match.group(2) or ""
    elif _looks_like_number_set(text):
        expression = text
    else:
        raise CatalogIngestionError("weeks are missing or unrecognized")
    weeks = _expand_number_set(expression, minimum=1, maximum=30, label="week")
    if parity == "单":
        weeks = [week for week in weeks if week % 2 == 1]
    elif parity == "双":
        weeks = [week for week in weeks if week % 2 == 0]
    if not weeks:
        raise CatalogIngestionError("week parity produced an empty set")
    return weeks


def _looks_like_number_set(value: str) -> bool:
    return bool(re.fullmatch(r"\s*[0-9][0-9,\-~至、，\s]*\s*", value))


def _expand_number_set(expression: str, *, minimum: int, maximum: int, label: str) -> list[int]:
    normalized = unicodedata.normalize("NFKC", expression)
    normalized = normalized.replace("至", "-").replace("~", "-").replace("、", ",").replace("，", ",")
    numbers: set[int] = set()
    for part in normalized.split(","):
        token = re.sub(r"\s+", "", part)
        if not token:
            continue
        range_match = re.fullmatch(r"(\d+)-(\d+)", token)
        if range_match:
            start, end = int(range_match.group(1)), int(range_match.group(2))
            if start > end:
                raise CatalogIngestionError(f"{label} range is descending: {token}")
            numbers.update(range(start, end + 1))
        elif token.isdigit():
            numbers.add(int(token))
        else:
            raise CatalogIngestionError(f"invalid {label} token: {token!r}")
    if not numbers or min(numbers) < minimum or max(numbers) > maximum:
        raise CatalogIngestionError(f"{label}s must be within {minimum}-{maximum}")
    return sorted(numbers)


if __name__ == "__main__":
    raise SystemExit(main())

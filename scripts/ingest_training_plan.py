#!/usr/bin/env python3
"""Ingest explicit training-plan requirements from structured local files."""

from __future__ import annotations

import copy
import json
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import ingest_catalog_excel


class TrainingPlanIngestionError(ValueError):
    """Raised when a training plan cannot be normalized without guessing."""


COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("要求编号", "编号", "requirement_id", "id"),
    "requirement_type": ("要求类型", "类型", "requirement_type", "type", "kind"),
    "course_code": ("课程号", "课程代码", "课程编号", "course_code", "code"),
    "course_codes": (
        "允许课程号",
        "允许课程号列表",
        "课程号列表",
        "可选课程号",
        "eligible_course_codes",
        "allowed_course_codes",
        "course_codes",
        "courses",
    ),
    "course_name": ("课程名称", "课程名", "要求名称", "名称", "course_name", "name"),
    "required": ("是否必修", "必修", "required", "is_required"),
    "required_credits": (
        "要求学分",
        "最低学分",
        "学分要求",
        "学分",
        "required_credits",
        "credits",
    ),
    "recommended_term": (
        "建议学期",
        "推荐学期",
        "recommended_term",
        "suggested_term",
    ),
    "required_by_term": (
        "最迟学期",
        "应修学期",
        "required_by_term",
        "latest_term",
    ),
}

REQUIREMENT_TYPES = {"course", "group", "credit_bucket"}
_TYPE_ALIASES = {
    "course": "course",
    "课程": "course",
    "group": "group",
    "课程组": "group",
    "credit_bucket": "credit_bucket",
    "creditbucket": "credit_bucket",
    "学分桶": "credit_bucket",
}
_TRUE_VALUES = {"1", "true", "yes", "y", "是", "必修", "required"}
_FALSE_VALUES = {"0", "false", "no", "n", "否", "非必修", "选修", "optional"}
_CODE_SEPARATOR = re.compile(r"[,，;；|、/\r\n]+")
_SEMANTIC_FIELDS = {"requirement_type", "course_code", "course_codes", "required_credits"}
_MISSING = object()


def load_training_plan(
    path: str | Path,
    sheet: str | None = None,
) -> list[dict[str, Any]]:
    """Load normalized training requirements from a local structured file."""
    return load_training_plan_with_report(path, sheet=sheet)["requirements"]


def load_training_plan_with_report(
    path: str | Path,
    sheet: str | None = None,
) -> dict[str, Any]:
    """Load requirements plus deterministic source and worksheet diagnostics."""
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in {".json", ".yaml", ".yml"}:
        if sheet is not None:
            raise TrainingPlanIngestionError(
                f"{source}: sheet selection is only valid for .xlsx training-plan input"
            )
        data = _read_structured(source, suffix)
        records = _requirement_records(data, source)
        source_format = "json" if suffix == ".json" else "yaml"
        requirements = _normalize_structured_requirements(records, source, source_format)
        return _report(
            requirements,
            source_format=source_format,
            column_mapping={},
        )

    if suffix == ".csv":
        if sheet is not None:
            raise TrainingPlanIngestionError(
                f"{source}: sheet selection is only valid for .xlsx training-plan input"
            )
        try:
            rows, source_details = ingest_catalog_excel.read_csv_rows(source)
        except (OSError, ingest_catalog_excel.CatalogIngestionError) as exc:
            raise TrainingPlanIngestionError(str(exc)) from exc
        parsed = _parse_table(rows, source, source_details)
        return _report(
            parsed["requirements"],
            source_format="csv",
            column_mapping=parsed["column_mapping"],
        )

    if suffix == ".xlsx":
        return _select_xlsx_sheet(source, sheet=sheet)

    raise TrainingPlanIngestionError(
        f"{source}: unsupported training-plan format {suffix or '(missing)'}; "
        "expected .json, .yaml, .yml, .csv, or .xlsx"
    )


def _report(
    requirements: list[dict[str, Any]],
    *,
    source_format: str,
    column_mapping: dict[str, str],
    available_sheets: list[str] | None = None,
    selected_sheet: str | None = None,
    skipped_sheets: list[dict[str, str]] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "requirements": requirements,
        "source_format": source_format,
        "available_sheets": available_sheets or [],
        "selected_sheet": selected_sheet,
        "skipped_sheets": skipped_sheets or [],
        "warnings": warnings or [],
        "column_mapping": column_mapping,
    }


def _read_structured(source: Path, suffix: str) -> Any:
    try:
        text = source.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise TrainingPlanIngestionError(f"{source}: cannot read training plan: {exc}") from exc
    if suffix == ".json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise TrainingPlanIngestionError(
                f"{source}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
            ) from exc

    try:
        import yaml
    except ImportError as exc:
        raise TrainingPlanIngestionError(
            f"{source}: YAML input requires the PyYAML package"
        ) from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = (
            f" at line {mark.line + 1}, column {mark.column + 1}"
            if mark is not None
            else ""
        )
        raise TrainingPlanIngestionError(f"{source}: invalid YAML{location}: {exc}") from exc


def _requirement_records(data: Any, source: Path) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, Mapping):
        raise TrainingPlanIngestionError(
            f"{source}: structured training plan must be a requirements list or an object "
            "containing training_requirements"
        )
    has_training = "training_requirements" in data
    has_requirements = "requirements" in data
    if has_training and has_requirements:
        raise TrainingPlanIngestionError(
            f"{source}: provide only one of training_requirements or requirements"
        )
    key = "training_requirements" if has_training else "requirements" if has_requirements else None
    if key is None or not isinstance(data[key], list):
        raise TrainingPlanIngestionError(
            f"{source}: structured training plan must contain a list named training_requirements "
            "or requirements"
        )
    return data[key]


def _normalize_structured_requirements(
    records: list[Any],
    source: Path,
    source_format: str,
) -> list[dict[str, Any]]:
    if not records:
        raise TrainingPlanIngestionError(f"{source}: training requirements list is empty")
    requirements = []
    for index, raw in enumerate(records, start=1):
        if not isinstance(raw, Mapping):
            raise TrainingPlanIngestionError(
                f"{source}: requirement {index} must be an object"
            )
        fields, field_mapping = _map_record_fields(raw)
        source_record = {
            "file": str(source.resolve()),
            "format": source_format,
            "sheet": "",
            "row": index,
            "column_mapping": field_mapping,
            "raw_row": copy.deepcopy(dict(raw)),
        }
        requirements.append(
            _normalize_requirement(
                fields,
                source=source,
                row_number=index,
                source_format=source_format,
                source_record=source_record,
                fallback_id=index,
                raw_requirement=raw,
            )
        )
    _ensure_unique_ids(requirements, source)
    return requirements


def _map_record_fields(record: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    fields: dict[str, Any] = {}
    mapping: dict[str, str] = {}
    normalized_keys = [(_normalize_header(str(key)), str(key), value) for key, value in record.items()]
    for canonical, aliases in COLUMN_ALIASES.items():
        candidates = (canonical, *aliases)
        for alias in candidates:
            normalized_alias = _normalize_header(alias)
            match = next((item for item in normalized_keys if item[0] == normalized_alias), None)
            if match is not None:
                fields[canonical] = match[2]
                mapping[canonical] = match[1]
                break
    return fields, mapping


def _select_xlsx_sheet(source: Path, sheet: str | None) -> dict[str, Any]:
    try:
        sheets = ingest_catalog_excel._read_xlsx_sheets(source)
    except (OSError, ingest_catalog_excel.CatalogIngestionError) as exc:
        raise TrainingPlanIngestionError(str(exc)) from exc
    available_sheets = [item["name"] for item in sheets]
    if not sheets:
        raise TrainingPlanIngestionError(f"{source}: XLSX workbook has no worksheet")

    assessments = []
    for item in sheets:
        if item["error"]:
            parsed = None
            reason = item["error"]
        else:
            try:
                parsed = _parse_table(
                    item["rows"],
                    source,
                    {"format": "xlsx", "encoding": "Open XML", "sheet": item["name"]},
                )
            except TrainingPlanIngestionError as exc:
                parsed = None
                reason = str(exc)
            else:
                reason = ""
        assessments.append({**item, "parsed": parsed, "valid": parsed is not None, "reason": reason})

    if sheet is not None:
        selected = next((item for item in assessments if item["name"] == sheet), None)
        if selected is None:
            available = ", ".join(repr(name) for name in available_sheets)
            raise TrainingPlanIngestionError(
                f"{source}: worksheet {sheet!r} does not exist; available worksheets: {available}"
            )
        if not selected["valid"]:
            raise TrainingPlanIngestionError(
                f"{source}: worksheet {sheet!r} is not a valid training-plan data sheet: "
                f"{selected['reason']}"
            )
        return _report(
            selected["parsed"]["requirements"],
            source_format="xlsx",
            column_mapping=selected["parsed"]["column_mapping"],
            available_sheets=available_sheets,
            selected_sheet=selected["name"],
            skipped_sheets=[
                {"sheet": item["name"], "reason": "not_selected"}
                for item in assessments
                if item["name"] != sheet
            ],
        )

    valid_sheets = [item for item in assessments if item["valid"]]
    if not valid_sheets:
        diagnostics = "; ".join(
            f"{item['name']!r}: {item['reason']}" for item in assessments
        )
        raise TrainingPlanIngestionError(
            f"{source}: no worksheet contains valid training-plan requirements; {diagnostics}"
        )
    selected = valid_sheets[0]
    skipped_sheets = [
        {
            "sheet": item["name"],
            "reason": (
                "additional_valid_sheet_not_merged"
                if item["valid"]
                else item["reason"]
            ),
        }
        for item in assessments
        if item["name"] != selected["name"]
    ]
    warnings = []
    if len(valid_sheets) > 1:
        names = ", ".join(repr(item["name"]) for item in valid_sheets)
        warnings.append(
            f"multiple valid training-plan worksheets found ({names}); selected "
            f"{selected['name']!r} by workbook order and did not merge worksheets"
        )
    return _report(
        selected["parsed"]["requirements"],
        source_format="xlsx",
        column_mapping=selected["parsed"]["column_mapping"],
        available_sheets=available_sheets,
        selected_sheet=selected["name"],
        skipped_sheets=skipped_sheets,
        warnings=warnings,
    )


def _parse_table(
    rows: list[tuple[int, list[Any]]],
    source: Path,
    source_details: Mapping[str, Any],
) -> dict[str, Any]:
    if not rows:
        raise TrainingPlanIngestionError(f"{source}: training-plan table is empty")
    header_position, headers, mapping = _find_header(rows, source)
    column_mapping = {field: headers[index] for field, index in mapping.items()}
    requirements = []
    for row_number, values in rows[header_position + 1 :]:
        if not any(_cell_text(value) for value in values):
            continue
        raw_row = {
            header: values[index] if index < len(values) else ""
            for index, header in enumerate(headers)
            if header
        }
        fields = {
            field: values[index] if index < len(values) else ""
            for field, index in mapping.items()
        }
        source_record = {
            "file": str(source.resolve()),
            "format": source_details["format"],
            "sheet": source_details.get("sheet", ""),
            "row": row_number,
            "column_mapping": column_mapping,
            "raw_row": raw_row,
        }
        requirements.append(
            _normalize_requirement(
                fields,
                source=source,
                row_number=row_number,
                source_format=str(source_details["format"]),
                source_record=source_record,
                fallback_id=len(requirements) + 1,
            )
        )
    if not requirements:
        raise TrainingPlanIngestionError(f"{source}: no requirement rows found after header")
    _ensure_unique_ids(requirements, source)
    return {"requirements": requirements, "column_mapping": column_mapping}


def _find_header(
    rows: list[tuple[int, list[Any]]],
    source: Path,
) -> tuple[int, list[str], dict[str, int]]:
    alias_lookup = {
        _normalize_header(alias): canonical
        for canonical, aliases in COLUMN_ALIASES.items()
        for alias in (canonical, *aliases)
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
    if best is None or not best[2]:
        raise TrainingPlanIngestionError(
            f"{source}: could not find a recognizable training-plan header row"
        )
    if not (_SEMANTIC_FIELDS & set(best[2])):
        raise TrainingPlanIngestionError(
            f"{source}: training-plan header has no explicit course code, requirement type, "
            "or required-credit column"
        )
    return best


def _normalize_requirement(
    fields: Mapping[str, Any],
    *,
    source: Path,
    row_number: int,
    source_format: str,
    source_record: Mapping[str, Any],
    fallback_id: int,
    raw_requirement: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    singular_codes = _parse_course_codes(fields.get("course_code", _MISSING), source, row_number)
    allowed_codes = _parse_course_codes(fields.get("course_codes", _MISSING), source, row_number)
    course_codes = _unique([*singular_codes, *allowed_codes])
    raw_type = fields.get("requirement_type", _MISSING)
    raw_credits = fields.get("required_credits", _MISSING)
    has_type = _has_value(raw_type)
    has_credits = _has_value(raw_credits)
    if not course_codes and not has_type and not has_credits:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} has no course code, requirement type, "
            "or explicit required-credit value"
        )

    if has_type:
        requirement_type = _parse_requirement_type(raw_type, source, row_number)
    elif course_codes:
        requirement_type = "course"
    else:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} requires an explicit requirement type when course "
            "codes are absent; credit values do not imply group or credit_bucket"
        )

    course_name = _cell_text(fields.get("course_name", ""))
    if requirement_type == "course" and not course_codes and not course_name:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} course requirement needs a course code or course name"
        )
    if requirement_type in {"group", "credit_bucket"} and not course_codes:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} {requirement_type} requires explicit course_codes; "
            "membership is never inferred from the requirement name"
        )

    requirement_id = _cell_text(fields.get("id", "")) or f"TR-{fallback_id:03d}"
    required = _parse_boolean(fields.get("required", _MISSING), source, row_number)
    required_credits = (
        _parse_credits(raw_credits, source, row_number)
        if has_credits
        else 0
    )
    term_sensitivity = _term_sensitivity(
        fields,
        raw_requirement=raw_requirement,
        source=source,
        row_number=row_number,
    )

    normalized: dict[str, Any] = {
        "id": requirement_id,
        "requirement_type": requirement_type,
        "course_codes": course_codes,
        "required": required,
        "required_credits": required_credits,
        "term_sensitivity": term_sensitivity,
        "source": source_format,
        "source_record": copy.deepcopy(dict(source_record)),
    }
    if requirement_type == "course" and course_codes:
        normalized["course_code"] = course_codes[0]
    if course_name:
        normalized["course_name"] = course_name
    return normalized


def _parse_requirement_type(value: Any, source: Path, row_number: int) -> str:
    text = unicodedata.normalize("NFKC", _cell_text(value)).casefold()
    key = re.sub(r"[\s-]+", "_", text)
    requirement_type = _TYPE_ALIASES.get(key)
    if requirement_type is None:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid requirement type {value!r}; "
            f"expected one of {sorted(REQUIREMENT_TYPES)}"
        )
    return requirement_type


def _parse_course_codes(value: Any, source: Path, row_number: int) -> list[str]:
    if value is _MISSING or value is None or value == "":
        return []
    if isinstance(value, bool) or isinstance(value, Mapping):
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} course_codes must be text or a list"
        )
    values: Sequence[Any]
    if isinstance(value, (list, tuple)):
        values = value
    else:
        values = [value]
    codes = []
    for item in values:
        if isinstance(item, bool) or isinstance(item, (Mapping, list, tuple)):
            raise TrainingPlanIngestionError(
                f"{source}: row {row_number} course_codes contains an invalid value"
            )
        for part in _CODE_SEPARATOR.split(_cell_text(item)):
            canonical = re.sub(r"\s+", "", unicodedata.normalize("NFKC", part)).upper()
            if canonical:
                codes.append(canonical)
    return _unique(codes)


def _parse_boolean(value: Any, source: Path, row_number: int) -> bool:
    if value is _MISSING or value is None or _cell_text(value) == "":
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value in (0, 1):
            return bool(value)
    text = unicodedata.normalize("NFKC", _cell_text(value)).casefold()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise TrainingPlanIngestionError(
        f"{source}: row {row_number} invalid required value {value!r}; "
        "use true/false, yes/no, 1/0, 是/否, or 必修/选修"
    )


def _parse_credits(value: Any, source: Path, row_number: int) -> int | float:
    if isinstance(value, bool):
        number = math.nan
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        text = unicodedata.normalize("NFKC", _cell_text(value))
        match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?:学分)?", text)
        number = float(match.group(1)) if match else math.nan
    if not math.isfinite(number) or number < 0:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid required_credits value {value!r}; "
            "expected a non-negative number"
        )
    return int(number) if number.is_integer() else number


def _term_sensitivity(
    fields: Mapping[str, Any],
    *,
    raw_requirement: Mapping[str, Any] | None,
    source: Path,
    row_number: int,
) -> dict[str, Any]:
    nested: Mapping[str, Any] = {}
    if raw_requirement is not None and "term_sensitivity" in raw_requirement:
        raw_nested = raw_requirement["term_sensitivity"]
        if raw_nested is None:
            nested = {}
        elif isinstance(raw_nested, Mapping):
            nested = raw_nested
        else:
            raise TrainingPlanIngestionError(
                f"{source}: row {row_number} term_sensitivity must be an object"
            )
    result: dict[str, Any] = {}
    for field in ("recommended_term", "required_by_term"):
        raw = fields.get(field, nested.get(field, _MISSING))
        if _has_value(raw):
            result[field] = _parse_term(raw, source, row_number, field)
    if "applies_to_terms" in nested:
        raw_terms = nested["applies_to_terms"]
        if not isinstance(raw_terms, list) or any(
            not _cell_text(term) for term in raw_terms
        ):
            raise TrainingPlanIngestionError(
                f"{source}: row {row_number} applies_to_terms must be a list of non-empty values"
            )
        result["applies_to_terms"] = [_cell_text(term) for term in raw_terms]
    return result


def _parse_term(
    value: Any,
    source: Path,
    row_number: int,
    field: str,
) -> int | str:
    if isinstance(value, bool) or isinstance(value, (Mapping, list, tuple)):
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid {field} value {value!r}"
        )
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number) and number.is_integer() and number >= 1:
            return int(number)
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid {field} value {value!r}"
        )
    text = unicodedata.normalize("NFKC", _cell_text(value))
    match = re.fullmatch(r"(?:第\s*)?(\d+)\s*(?:学期)?", text)
    if match:
        number = int(match.group(1))
        if number >= 1:
            return number
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid {field} value {value!r}"
        )
    if not text:
        raise TrainingPlanIngestionError(
            f"{source}: row {row_number} invalid {field} value {value!r}"
        )
    return text


def _ensure_unique_ids(requirements: list[dict[str, Any]], source: Path) -> None:
    seen: set[str] = set()
    for requirement in requirements:
        requirement_id = requirement["id"]
        if requirement_id in seen:
            raise TrainingPlanIngestionError(
                f"{source}: duplicate training requirement id {requirement_id!r}"
            )
        seen.add(requirement_id)


def _normalize_header(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    return re.sub(r"[\s:：*（）()_-]+", "", normalized).casefold()


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if re.fullmatch(r"-?\d+\.0", text):
        return text[:-2]
    return text


def _has_value(value: Any) -> bool:
    return value is not _MISSING and value is not None and _cell_text(value) != ""


def _unique(values: Sequence[str]) -> list[str]:
    result = []
    seen = set()
    for value in values:
        if value not in seen:
            result.append(value)
            seen.add(value)
    return result

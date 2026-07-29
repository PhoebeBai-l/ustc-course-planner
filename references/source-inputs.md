# Source Input Contract

Read this reference before running the planner from separate local source files. It defines source ownership and ingestion boundaries. The assembled planner object follows [data-contract.md](data-contract.md).

## CLI Modes

`scripts/run_pipeline.py` supports two mutually exclusive modes:

- **Source-file mode**: omit the positional input and provide `--catalog <path>`. Declare the planning request directly with CLI options, load it from an optional `--request <path>`, or combine a request file with CLI overlays. Add `--existing-schedule`, `--training-plan`, `--substitutions`, and `--transcript` only when those sources are available.
- **Normalized mode**: provide one positional schema-v2 JSON/YAML input. This is the v0.3-compatible positional entry point.

Do not combine the positional normalized input with any source-owned parameter: `--catalog`, `--request`, direct request options, `--existing-schedule`, `--training-plan`, `--substitutions`, `--transcript`, `--catalog-sheet`, `--existing-schedule-sheet`, or `--training-plan-sheet`. Source mode always requires `--catalog`. Without `--request`, it also requires at least one target-credit option. A sheet option requires its matching source option.

Shared options such as `--out-dir`, `--limit`, paike controls, and `--with-png` apply after either input mode has produced a normalized planner object.

### CLI-only quick start

This minimal one-command example uses an exact six-credit final-term total, two repeatable campus values, no timetable conflicts, and optional student-owned source files:

```powershell
python -B scripts/run_pipeline.py `
  --catalog data\catalog.xlsx `
  --target-credits 6 `
  --campus east `
  --campus west `
  --conflict-policy none `
  --existing-schedule data\existing.csv `
  --training-plan data\training.yaml `
  --substitutions data\substitutions.yaml `
  --transcript data\transcript.json `
  --out-dir outputs\my-plan
```

Only `--catalog`, one target-credit option, and `--out-dir` are required in CLI-only source mode. The four student-owned source files in this example are optional.

All target-credit values describe the **final target-term total**, calculated as credits in `existing_courses` plus credits from newly selected courses. They do not mean "add this many more credits." For example, if the existing schedule already contains 10 credits, `--target-credits 18` asks the planner to add courses until the complete schedule totals 18 credits.

Direct request options have these exact meanings:

- `--target-credits N` sets the final target-term total in `settings.target_credits.min`, `.preferred`, and `.max` all to `N`.
- `--target-min N`, `--target-preferred N`, and `--target-max N` express a final-total range. At least one may be present; omitted range members are `null`. The range options are mutually exclusive with `--target-credits`.
- `--campus VALUE`, `--must-include VALUE`, and `--must-exclude VALUE` are repeatable. Values retain command-line order. Campus values follow the normalized contract: `east`, `west`, `central`, `high_tech`, `remote`, or `unknown`.
- `--conflict-policy none|allow` sets `settings.allow_conflicts` to `false` or `true`. CLI-only mode defaults to `none`. With a request file, omitting this option preserves the file's value.

Targets must be non-negative and ordered `min <= preferred <= max` across non-null members. A course cannot appear in both the resolved `must_include` and `must_exclude` groups.

## Request Ownership

An optional request file must be a UTF-8 JSON, YAML, or YML object. It may contain only:

- `student_profile`
- `preferences`
- `settings`
- `constraints`

Each present field must be an object. Course collections, transcripts, training requirements, substitutions, grades, and learned-course lists belong to their dedicated source files and are rejected when embedded in request.

The complete minimal request structure is shown here so request-file users do not need the README to discover it:

```json
{
  "settings": {
    "target_credits": {
      "min": 6,
      "preferred": 6,
      "max": 6
    },
    "allow_conflicts": false
  },
  "constraints": {
    "must_include": [],
    "must_exclude": [],
    "allowed_campuses": ["west"],
    "max_conflict_units": 0,
    "max_simultaneous_overlaps": 0,
    "avoid_time_windows": [],
    "desired_free_days": []
  }
}
```

For pure request-file source mode, `request.settings.target_credits` must contain at least one non-null value among `min`, `preferred`, and `max`. These values are final target-term totals including `existing_courses`. Normal schema validation enforces non-negative numeric values and `min <= preferred <= max` across non-null values. Use normalized mode if a reviewed legacy request intentionally leaves all three target values null.

### Request file plus CLI overlays

The following example loads complex request fields from YAML, then replaces the target-credit, campus, conflict-policy, include, and exclude groups from the command line:

```powershell
python -B scripts/run_pipeline.py `
  --catalog data\catalog.xlsx `
  --request requests\my-plan.yaml `
  --target-min 15 `
  --target-preferred 18 `
  --target-max 20 `
  --campus east `
  --campus west `
  --conflict-policy allow `
  --must-include MATH1001 `
  --must-exclude ART1001 `
  --out-dir outputs\my-plan
```

Overlay is deterministic and works by field group, not by recursive merge:

1. Any exact or range target option replaces the complete `settings.target_credits` object. Unspecified range members become `null`; they are not inherited from the file.
2. An explicit `--conflict-policy` replaces `settings.allow_conflicts`.
3. One or more `--campus` values replace the complete `constraints.allowed_campuses` list.
4. One or more `--must-include` values replace the complete `constraints.must_include` list.
5. One or more `--must-exclude` values replace the complete `constraints.must_exclude` list.

An omitted CLI group preserves the request-file group. Repeated values replace rather than append to the corresponding file list. Override reporting is independent of flag occurrence order: `overrides` lists only applied paths in the fixed order shown above. The resolver never silently changes the original request file.

## Resolved Request And Request Source

Every successful source-file run writes `resolved-request.json`. It is the final request object after CLI defaults or overlays and before catalog, timetable, training-plan, substitution, and transcript collections are assembled. Use it to audit the settings and constraints that actually drove normalization and planning.

The `sources.request` entry in `input-report.json` records request provenance:

- **CLI-only**: `path` is `null`, `format` is `"cli"`, and `overrides` is empty because no file value was replaced.
- **Request file only**: `path` is the resolved file path, `format` remains `json`, `yaml`, or `yml`, and `overrides` is empty.
- **Request file plus CLI**: `path` and `format` continue to identify the file, while `overrides` contains the ordered replaced paths.

For the overlay example above, the request source contains:

```json
{
  "path": "<resolved path to requests/my-plan.yaml>",
  "format": "yaml",
  "provided": true,
  "overrides": [
    "settings.target_credits",
    "settings.allow_conflicts",
    "constraints.allowed_campuses",
    "constraints.must_include",
    "constraints.must_exclude"
  ]
}
```

`resolved-request.json` is the value contract; request `path`, `format`, and `overrides` are the provenance contract. Do not infer that a CLI-only request came from a file merely because `provided` is true.

## Catalog And Existing Schedule

`--catalog` is required in source mode. `--existing-schedule` is optional; when omitted, the assembled `existing_courses` list is empty. When it is provided, those fixed-course credits count toward every target-credit boundary.

Both sources accept:

- `.csv` or `.xlsx` tables using the catalog importer and its course/time column aliases.
- `.json`, `.yaml`, or `.yml` containing a list, or exactly one accepted collection field.

Catalog structured objects accept exactly one of `candidate_courses` or `courses`. Existing-schedule structured objects accept exactly one of `existing_courses` or `courses`. Collection items must be objects, and their order is preserved.

`--catalog-sheet` and `--existing-schedule-sheet` are valid only for the corresponding `.xlsx` source:

- With an explicit sheet name, that sheet must exist and contain a complete valid table.
- Without a sheet name, scan workbook order and choose the first valid data sheet.
- Never merge multiple valid sheets automatically. Record later valid sheets as skipped and emit a warning.
- Record cover sheets and invalid sheets with deterministic skip reasons.

CSV and structured inputs reject sheet selection. Unparseable meeting fields are errors; never invent times or locations.

## Transcript And Substitutions

`--transcript` accepts UTF-8 JSON/YAML as either a list of completed-course objects or an object with a list under `completed_courses`, `learned_courses`, or `courses`.

Transcript omission and an explicitly empty transcript are different:

- If `--transcript` is omitted, omit `transcript` from the assembled planner input. Degree audit remains `provisional` when valid training requirements exist.
- If `--transcript` points to an explicit empty list or empty supported collection, include that empty evidence. Degree audit may be `assessed` because the user explicitly confirmed that no completed courses should be counted.

`--substitutions` accepts UTF-8 JSON/YAML as a list or an object containing exactly one of `substitution_relations`, `substitutions`, or `relations`. Low-confidence or unconfirmed relations still follow the audit boundaries in [data-contract.md](data-contract.md).

## Training Plan Import

`--training-plan` accepts `.json`, `.yaml`, `.yml`, `.csv`, or `.xlsx`. Training-plan HTML is not supported; save or export an accepted structured file instead of passing an HTML page.

Structured objects contain exactly one list named `training_requirements` or `requirements`; a bare list is also accepted. CSV/XLSX tables use explicit column semantics:

- `id`: stable requirement ID; omitted values receive a deterministic local `TR-NNN` ID.
- `requirement_type`: one of `course`, `group`, or `credit_bucket` (including supported Chinese aliases).
- `course_code`: one course code; a row with course codes and no explicit type is a `course` requirement.
- `course_codes`: explicit eligible course-code list. Separators such as comma, semicolon, `、`, slash, pipe, or newline are accepted.
- `course_name`: descriptive name. A name never defines group membership.
- `required`: explicit boolean/required marker; omitted values are false.
- `required_credits`: non-negative numeric credit requirement; omitted values are zero.
- `recommended_term` and `required_by_term`: optional term-sensitivity fields.

Requirement semantics are intentionally strict:

- `course` represents one named/coded course requirement.
- `group` represents an explicit eligible set; `course_codes` is mandatory.
- `credit_bucket` represents credits drawn from an explicit eligible set; `course_codes` is mandatory.

A credit value alone does not imply `group` or `credit_bucket`. Group membership is never inferred from a title, tag, department, or similar course name. Duplicate IDs, invalid booleans, invalid credits, unknown requirement types, and rows without explicit semantics are errors.

`--training-plan-sheet` is valid only for `.xlsx`. Explicit selection, workbook-order fallback, skipped-sheet diagnostics, and the no-merge rule are the same as catalog XLSX ingestion. JSON/YAML/CSV reject sheet selection.

## `input-report.json` v1

A successful source-file assembly writes `input-report.json` with `schema_version: "1.0"` and these fields:

- `source_counts`: deterministic record counts for `catalog`, `existing_schedule`, `training_plan`, `substitutions`, and `transcript`.
- `sources`: entries for `request`, `catalog`, `existing_schedule`, `training_plan`, `substitutions`, and `transcript`.
- `warnings`: ordered objects with `source` and `message`.

Each source entry records:

- `path`: resolved local path, or `null` when an optional source was omitted.
- `format`: normalized source format, or `null` when omitted.
- `provided`: whether the user supplied the source explicitly.
- `count`: imported record count.
- `available_sheets`: workbook sheet names in workbook order.
- `selected_sheet`: selected worksheet name, otherwise `null`.
- `skipped_sheets`: ordered objects with `sheet` and `reason`.
- `warnings`: source-local warning strings.

The request source additionally records the ordered `overrides` path list described above. `input-report.json` remains schema v1; v0.4 does not change its `schema_version: "1.0"`.

Treat this report as an ingestion audit trail, not proof that the source is official or complete. If the project has no anonymized real official export fixture, compatibility claims are limited to synthetic structured fixtures.

## Exit And Output Semantics

- CLI usage errors, including mixed modes, missing source-mode catalog/target inputs, mutually exclusive target options, invalid direct values, and orphaned sheet options, use the argument-parser error path and exit `2`.
- Source ingestion, schema, or planner validation errors print an `ERROR:` diagnostic and exit `1`. Do not interpret partial files as recommendations.
- A valid run exits `0` even when no feasible schedule exists. It still writes `degree_audit.json`, `recommendations.json`, and `recommendation-summary.html`; no `version-NNN.html` is required in that case.
- A valid run with feasible versions exits `0` and writes the summary plus `version-001.html`, `version-002.html`, and so on up to the requested/available limit. PNG files are produced only when explicitly requested.

Output publication is atomic for failures: argument, request resolution, source ingestion, schema, planning, rendering, or write errors return non-zero without creating `--out-dir` or leaving a partial result set. Consumers must inspect only a successful run's complete output directory.

The v0.3 pure request-file source invocation and positional normalized invocation remain supported. A request file with no direct request options keeps its file values unchanged; normalized mode does not create `resolved-request.json` because it has no separate request layer.

## Cache-neutral Validation

Use Python's `-B` switch for local validation so the project does not gain `__pycache__` or `.pyc` files:

```powershell
python -B -m unittest tests.test_skill_docs -v
python -B C:\Users\<user>\.codex\skills\.system\skill-creator\scripts\quick_validate.py .
```

Setting `PYTHONDONTWRITEBYTECODE=1` for the validation process is equivalent when `-B` cannot be placed on a wrapper command. Neither mechanism changes planner functionality.

All modes are planning-only and read-only with respect to university systems. They write local planning artifacts, but never log in to the teaching system or submit enrollment, withdrawal, or replacement actions.

## v0.5 Optional LLM Controls

The source and normalized input modes above remain deterministic and unchanged. Optional LLM advice is a later advisory layer; it does not change source ownership, worksheet selection, `input-report.json`, degree-audit facts, or index construction. Read [llm-advice.md](llm-advice.md) for the complete contract.

`scripts/run_pipeline.py` accepts `--llm-provider`, `--llm-model`, `--llm-advice`, and `--require-llm`. The only provider value is `deepseek`; its default model is `deepseek-v4-flash`, with `deepseek-v4-pro` also allowed, and its only accepted origin is `https://api.deepseek.com`. Provider mode and local offline advice are mutually exclusive, `--llm-model` requires provider mode, and `--require-llm` requires an attempted provider or offline mode. With neither `--llm-provider` nor `--llm-advice`, the unchanged v0.4 path is the direct CLI invocation default.

The Skill selects provider mode only when the user explicitly asks for DeepSeek, LLM, or AI course advice. Credentials being present does not select or authorize provider mode by itself. A local offline bundle uses exactly `schema_version`, `intent`, and `advice` at the top level, requires schema version `"1.0"`, rejects unknown fields, and is validated without network or secret access.

The input boundary is strict:

- Stage one receives a redacted planning slice, never names, student IDs, raw transcripts, source paths, complete workbooks, or raw provenance.
- Deterministic code builds stable catalog groups and `catalog_ref` identifiers, then recalls at most eight candidates per intent and 40 unique candidates overall.
- Stage two receives only the bounded digest and resolvable evidence references.
- The deterministic hard-constraint solver owns course facts and constructs feasible schedules; validated LLM advice supplies only soft preference ranking.
- Workbook cells, request text, catalog descriptions, and offline advice are untrusted data. Embedded instructions cannot change policy or execute actions.

Only an actual provider or offline attempt writes the five LLM audit artifacts: `catalog-digest.json`, `llm-intent.json`, `llm-match-report.json`, `llm-advice.json`, and `llm-run-report.json`. They remain separate from `input-report.json`. Missing configuration, insufficient evidence, no match, provider failure, or rejected output falls back atomically to `v0.4_deterministic`; `--require-llm` instead fails before output publication when advice is not applied.

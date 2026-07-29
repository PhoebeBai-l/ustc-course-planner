# Data Contract

Use this reference before creating or editing normalized USTC course planner input. It defines the schema-v2 object after source ingestion. For accepted source files, CLI mode selection, worksheet rules, training-plan columns, and `input-report.json`, read [source-inputs.md](source-inputs.md) instead of duplicating those rules here. Flexible imports from screenshots, OCR, natural language, copied tables, CSV, Excel, or catalog pages must be converted into this contract before recommendation.

## Top-Level Fields

- `schema_version`: normalized v2 data uses `"2.0"`; compatible v1-shaped input is migrated deterministically.
- `student_profile`: user profile and one or more training-plan profiles.
- `existing_courses`: target-term timetable courses already fixed; most are locked unless marked replaceable.
- `candidate_courses`: target-term courses that may be recommended.
- `training_requirements`: requirements from training plans.
- `substitution_relations`: replacement edges between courses.
- `transcript`: optional completed-course evidence used by degree audit.
- `preferences`: directions, knowledge points, target courses, and preferred teachers.
- `settings`: target credits, compatibility behavior, workload, and output behavior.
- `constraints`: explicit hard and soft schedule constraints.
- `course_quality_signals`: optional advisory evidence from 课程目录, 评课社区, user notes, or syllabus pages.

## Course Object

Each course object should include:

- `id`: stable local ID, usually course code plus class code.
- `course_code`: USTC course code when available.
- `base_course_code`: normalized course identity without a teaching-class suffix.
- `class_code`: teaching class code when available.
- `section_group`: identity used to prevent selecting multiple sections of the same course.
- `course_name`: Chinese or English course name.
- `teacher`: teacher name or teacher list.
- `credits`: numeric credits.
- `hours`: numeric hours when available.
- `course_type`: requirement, elective, interest, unknown, or source-provided type.
- `capacity`: maximum seats when available.
- `selected`: selected student count when available.
- `campus`: `east`, `west`, `central`, `high_tech`, `remote`, or `unknown`.
- `location`: raw classroom/building string.
- `meetings`: list of meeting objects.
- `locked`: true for existing courses that should not be moved.
- `replaceable`: true only when the user allows replacement suggestions.
- `prerequisites`: explicit prerequisite course codes; do not infer them from names.
- `offering_unit`: source-provided teaching unit when available.
- `course_level`: source-provided level when available.
- `semantic_tags`: evidence-backed content tags.
- `source`: `catalog`, `ocr`, `manual_import`, `excel`, `csv`, or `natural_language`.
- `provenance`: list of objects identifying source file, row, sheet, URL, or other checkable origin.
- `confidence`: `high`, `medium`, or `low`.

## Target Credits And Constraints

`settings.target_credits` has `min`, `preferred`, and `max`. Each value is a non-negative number or `null`, and non-null values must satisfy `min <= preferred <= max`. Every boundary is the final target-term total: `existing_courses` credits plus newly selected course credits. It does not represent credits to add. When all three are null, the recommendation engine uses compatibility mode instead of claiming to build a full target-credit schedule.

`constraints` supports:

- `must_include` and `must_exclude`: course or section IDs/codes.
- `allowed_campuses`: any of `east`, `west`, `central`, `high_tech`, `remote`, and `unknown`; an empty list means unrestricted.
- `avoid_time_windows`: objects with `weekday` and `periods`.
- `max_conflict_units` and `max_simultaneous_overlaps`: non-negative integers or `null`.
- `desired_free_days`: weekday integers used as a soft preference.

## Training Requirements And Substitutions

Each training requirement has a stable `id`, `requirement_type` (`course`, `group`, or `credit_bucket`), explicit `course_codes`, `required`, `required_credits`, and optional `term_sensitivity`. Group and credit-bucket membership must be explicit; do not infer membership from names or tags.

The source importer maps structured exports into these fields but does not expand this normalized schema. See [source-inputs.md](source-inputs.md) for accepted source formats and column semantics.

Each substitution relation has `source_course_code`, `target_course_code`, `source`, `confidence`, and `confirmed_by_user`. A relation without adequate source/confidence is reported as needing confirmation and must not silently satisfy a requirement.

Degree-audit credits are currently calculated independently per requirement. Cross-requirement reuse is not adjudicated, so `degree_audit.json` exposes `credit_accounting_policy: "independent_requirements"` and a warning for official review.

`degree_audit.json.assessment` states how far the audit can be interpreted:

- `not_assessable`: no valid training requirements are present; `remaining_credits` is `null`, not zero.
- `provisional`: training requirements are present but no transcript or learned-course input was supplied.
- `assessed`: transcript input was supplied explicitly; an explicit empty list means the student confirmed there are no completed courses to count.

All three states keep `claim_ceiling: "planning_aid_not_official_graduation_audit"`. `needs_confirmation_count` reports unresolved evidence. These fields do not change the independent-requirements credit policy.

## Course Quality Signal Object

`course_quality_signals` entries are advisory. They may change ranking and explanations, but they must not replace timetable, campus, credit, capacity, or training-plan checks.

Each object should include:

- `candidate_id`: local candidate course id when available.
- `course_code`: normalized USTC base course code, without teaching class suffix.
- `course_name`: matched course name.
- `teachers`: teacher names used for matching and explanation.
- `icourse_url`: source page when the signal comes from 评课社区.
- `rating`: numeric iCourse score when available.
- `review_count`: number of 点评 when available.
- `difficulty`: 课程难度 signal.
- `workload`: 作业量 or workload signal.
- `grading`: 给分 signal.
- `learning_value`: 收获 signal.
- `content_summary`: compact content-fit summary.
- `teacher_summary`: compact teacher-fit summary.
- `confidence`: `high`, `medium`, or `low`.

## Meeting Object

Each meeting object should include:

- `weekday`: integer `1` through `7`, Monday through Sunday.
- `periods`: list of period numbers from `1` through `13`.
- `weeks`: list of teaching week numbers.
- `raw_time`: original source string when available.
- `location`: location for this meeting when it differs from the course location.
- `campus`: inferred or explicit campus for this meeting.

## Preference Object

Use:

- `directions`: broad directions such as AI, finance, mathematics, management, or computer science.
- `knowledge_points`: natural-language topics such as random process, machine learning, company finance, or optimization.
- `target_courses`: specific course names or codes.
- `preferred_teachers`: specific teacher names.
- `avoid`: course names, campuses, time bands, or other constraints to penalize.

## Minimal JSON Example

```json
{
  "schema_version": "2.0",
  "student_profile": {
    "planning_term": "2026秋",
    "grade": "2026级",
    "primary_plan": {"year": 2026, "department": "管理学院", "major": "金融学"},
    "additional_plans": [{"name": "AI/管理交叉兴趣"}]
  },
  "existing_courses": [],
  "candidate_courses": [],
  "training_requirements": [],
  "substitution_relations": [],
  "preferences": {
    "directions": ["AI", "金融"],
    "knowledge_points": ["机器学习"],
    "target_courses": [],
    "preferred_teachers": [],
    "avoid": []
  },
  "settings": {
    "target_credits": {"min": 15, "preferred": 18, "max": 20},
    "allow_conflicts": true,
    "high_tech_adjacent_transfer": "ban",
    "workload_policy": "warn_only",
    "include_full_courses": true
  },
  "constraints": {
    "must_include": [],
    "must_exclude": [],
    "allowed_campuses": ["east", "west"],
    "avoid_time_windows": [],
    "max_conflict_units": 2,
    "max_simultaneous_overlaps": 1,
    "desired_free_days": []
  }
}
```

## Student Profile Details

`student_profile` should preserve the student's planning context before course collection:

- `planning_term`: requested term such as `2026秋`, `2027春`, or the source system's exact term label.
- `grade`: student grade or entry year such as `2026级`.
- `primary_plan.year`: training-plan year to query.
- `primary_plan.department`: student's院系.
- `primary_plan.major`: student's专业.
- `additional_plans`: optional cross-major or interest plans to inspect.

## v0.5 LLM Planning Slice

Normalized v2 remains the authoritative deterministic data contract. LLM advice does not add model-owned fields to the normalized planner object and does not alter schema version `"2.0"`.

Before stage one, deterministic code derives a redacted planning slice containing only `planning_term`, `primary_plan_year`, `department`, `major`, `additional_plan_names`, `preferences`, `target_credits`, `constraints_summary`, and `degree_audit_summary`. It excludes names, student IDs, raw transcripts, source-file paths, complete workbooks, and raw provenance.

Catalog candidates are grouped deterministically by `section_group`, then `base_course_code`, then normalized course name. Stable `catalog_ref` values and deterministic matching isolate model advice from raw course records. Stage-two preferences refer only to those identifiers and cannot mutate `candidate_courses`, `training_requirements`, `transcript`, `constraints`, degree-audit results, or feasibility.

The strict intent/advice schemas, evidence prefixes, matching limits, ranking order, fallback, artifacts, and reason codes are defined in [llm-advice.md](llm-advice.md).

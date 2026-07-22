# Data Contract

Use this reference before creating or editing normalized USTC course planner input. Flexible imports from screenshots, OCR, natural language, copied tables, CSV, Excel, or catalog pages must be converted into this contract before recommendation.

## Top-Level Fields

- `student_profile`: user profile and one or more training-plan profiles.
- `existing_courses`: current timetable courses; most are locked unless marked replaceable.
- `candidate_courses`: current-semester courses that may be recommended.
- `training_requirements`: requirements from training plans.
- `substitution_relations`: replacement edges between courses.
- `preferences`: directions, knowledge points, target courses, and preferred teachers.
- `settings`: conflict, campus, workload, and output behavior.
- `course_quality_signals`: optional advisory evidence from 课程目录, 评课社区, user notes, or syllabus pages.

## Course Object

Each course object should include:

- `id`: stable local ID, usually course code plus class code.
- `course_code`: USTC course code when available.
- `class_code`: teaching class code when available.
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
- `source`: `catalog`, `ocr`, `manual_import`, `excel`, `csv`, or `natural_language`.
- `confidence`: `high`, `medium`, or `low`.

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
    "allow_conflicts": true,
    "high_tech_adjacent_transfer": "ban",
    "workload_policy": "warn_only",
    "include_full_courses": true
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

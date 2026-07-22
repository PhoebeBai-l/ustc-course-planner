# Course Quality And Semantics Sources

Read this reference before deciding whether a course actually fits the student's goal beyond timetable feasibility.

## Purpose

Course names and keywords are not enough. Use source evidence to distinguish courses with similar names, especially when the student is choosing across majors or trying to build an AI, mathematics, finance, quantitative, database, or management path.

## Sources

- 课程目录: catalog course detail pages, descriptions, prerequisites, course type, credits, hours, exam mode, and offering unit.
- paike.feixu.site and the open-source project feixukeji/paike (`https://github.com/feixukeji/paike`): lightweight course rating evidence that can be used in 第一版推荐 when the data is available.
- 评课社区: `https://icourse.club/` course pages, teacher pages, ratings, 点评, comments, difficulty, workload, grading, exam style, and student-reported learning value.
- User-provided reviews: screenshots, copied comments, notes from classmates, or manual teacher/course preferences.
- Syllabus or course homepage when available.

## What To Extract

For each seriously considered course, preserve:

- `content_focus`: what the course is actually about.
- `prerequisites`: stated or strongly implied prerequisites.
- `teacher_signal`: 教师评价, teacher评价 from 评课社区 or user notes.
- `workload_signal`: 作业量, project load, exam load, and weekly time cost.
- `grading_signal`: 给分, grading strictness, curve, and failure risk.
- `learning_signal`: 收获, depth, practical value, theory value, and fit to the user's target path.
- `confidence`: high when supported by structured catalog data and multiple review signals, medium for one source, low for guesses.

## paike Ingestion

Use paike data before the first recommendation pass when it is already available. The supported source is paike.feixu.site or exported/open-source data from feixukeji/paike. By default, 自动下载 paike from:

```text
https://raw.githubusercontent.com/feixukeji/paike/main/data.js
```

Run:

```bash
python scripts/ingest_paike.py \
  --candidates work/candidates.json \
  --out work/paike_quality.json
```

Use `--paike-data work/paike_data.js` to pin a saved local copy instead of downloading.

Merge `paike_quality.json` `items` into planner input `course_quality_signals`. Treat paike rating, review count, and match confidence as soft evidence only. Official catalog data remains authoritative for term, timetable, campus, credit, and course identity.

## iCourse Ingestion

第一版推荐 should not perform live iCourse lookup. Produce the first timetable versions from the official course catalog, the user's existing timetable, training-plan data, substitutions, target credits, stated preferences, and available paike quality signals. After showing those versions, ask the user: `是否需要继续用 iCourse 来比较老师、作业量、给分和收获？`

Use `scripts/ingest_icourse.py` only after the candidate list is already narrowed by the current-term catalog and lightweight evidence is insufficient. This keeps collection candidate-level instead of downloading the whole site.

Offline or user-provided pages are preferred when available:

```bash
python scripts/ingest_icourse.py \
  --candidates work/candidates.json \
  --detail-map work/icourse_detail_map.json \
  --no-network \
  --out work/icourse_quality.json
```

The `local_detail_map` / `--detail-map` JSON can key pages by course code, course name, or candidate id:

```json
{
  "001046": {
    "url": "https://icourse.club/course/25072/",
    "html": "<saved iCourse detail page HTML>"
  }
}
```

If online lookup is permitted, omit `--no-network`. Treat it as read-only lookup and keep delays between requests.

## Use In Recommendations

- Prefer a lower-scored timetable candidate if review evidence says it better matches the user's stated learning goal.
- Flag courses that look relevant by name but are mismatched by content, level, prerequisite, or teacher reviews.
- Summarize review evidence; do not quote long review text.
- If 评课社区 is unavailable, say so and mark course-quality confidence as low or medium.
- Never use reviews as a substitute for checking timetable, campus, credit, and training-plan constraints.

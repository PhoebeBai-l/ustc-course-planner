---
name: ustc-course-planner
description: Recommend USTC current-semester course timetables from catalog.ustc.edu.cn course listings, training plans, substitution relations, existing timetable screenshots/imports, and cross-disciplinary preferences. Use when the user asks to plan, rank, visualize, or explain USTC course selections, especially when they need HTML/PNG timetable outputs, conflict, campus-transfer analysis, or replacement suggestions. This skill gives advice only and must never submit enrollment actions.
---

# USTC Course Planner

Use this skill to recommend USTC current-semester timetable versions.

## Safety

- Never submit enrollment actions.
- Treat browser or catalog collection as read-only.
- Normalize flexible inputs into user-checkable JSON or YAML before planning.
- Ask the user to review OCR-derived current timetable data before scoring.

## Workflow

1. Run 需求采集 before choosing data sources: confirm the planning 学期, student 年级, 院系, 专业, 培养方案, 已有课表, target credits/目标学分, replaceable courses, conflict tolerance, campus constraints, and 交叉兴趣.
2. Give a 数据准备提示. Say plainly that 用户需要自行下载或提供 current-semester 全校开课 Excel, existing timetable/export, transcript or learned-course list, and any plan/substitution exports.
3. Read `references/data-contract.md` before creating or editing input data.
4. Read `references/ustc-catalog-sources.md` before collecting source data.
5. Read `references/course-quality-sources.md` before judging whether similarly named courses actually serve the user's goal. 第一版推荐 can use provided paike data, but do not perform live iCourse lookup in the first pass.
6. Read `references/scoring-rules.md` before ranking schedules.
7. Read `references/timetable-rendering.md` before rendering outputs.
8. Use `scripts/normalize_courses.py` to convert flexible input to normalized JSON.
9. Use `scripts/validate_inputs.py` to validate normalized JSON before planning.
10. Prefer `scripts/run_pipeline.py` for a one-shot end-to-end run: it can 自动下载 paike from `https://raw.githubusercontent.com/feixukeji/paike/main/data.js`, merge paike `items` into `course_quality_signals`, produce recommendations, and render HTML.
11. For repeated recommendation work, separate source ingestion from preference planning: run `scripts/build_indexes.py` once to build cached indexes, then run `scripts/recommend_from_indexes.py` with each new request.
12. For step-by-step runs, use `scripts/ingest_paike.py` before planning and merge its `items` into `course_quality_signals`, so 第一版推荐 can consider paike scores as soft evidence.
13. Use `scripts/plan_recommendations.py` to produce ranked timetable versions.
14. Use `scripts/render_timetable.py` to produce interactive HTML outputs; pass `--with-png` only when the user explicitly wants PNG.
15. After showing the first results, ask: `是否需要继续用 iCourse 来比较老师、作业量、给分和收获？`
16. Use `scripts/ingest_icourse.py` only after the user says yes or provides saved 评课社区 pages/detail maps.
17. Use `scripts/scrape_catalog.py` only for read-only catalog collection; fall back to imports when collection fails.

## Intake

The planning term is chosen from the student's request, not assumed from the current date. If the request is underspecified, ask for the missing intake fields before collecting catalog data.

Required intake fields:

- 学期, for example `2026 秋`.
- 年级 or 培养方案年份.
- 院系 and 专业.
- Primary 培养方案 and any cross-major plans to reference.
- 已有课表, preferably an export, structured table, or reviewed OCR from screenshots.
- 目标学分 or desired total credit range, for example `15-20 学分`.
- Courses the student marks as replaceable or not replaceable.
- 交叉兴趣, target knowledge, target courses, preferred teachers, and avoid rules.
- Conflict and campus preferences, especially whether limited overlap is acceptable and whether high-tech adjacent-period transfers are banned.

## Data Readiness

Before doing recommendation work, tell the user which information is available and which information is missing. 用户需要自行下载或提供 the current target term's 全校开课 Excel unless an already-downloaded workbook is present or live read-only catalog collection succeeds. Do not silently invent course offerings, meeting times, teacher names, seats, or training-plan requirements.

Minimum useful bundle:

- 全校开课 Excel for the requested term.
- Student's existing timetable or already-selected courses for that term.
- Transcript, learned-course list, or degree-progress export.
- The student's primary 培养方案 and any cross-major plan to inspect.
- User-marked replaceable or non-replaceable courses.

Recommended bundle:

- 替代课程查询 output for requirement substitutions.
- 课程目录 descriptions for course content and prerequisites.
- Optional paike rating data from paike.feixu.site or feixukeji/paike, saved 评课社区 pages, or permission to search icourse.club after the first timetable round.

## Plan And Course Semantics

Always do 培养方案审计 before ranking cross-disciplinary options: identify missing required courses, directional electives, credits, and possible substitutions. Then judge 课程语义 from course descriptions, prerequisites, catalog metadata, and course-quality sources. For example, two database-related courses may differ: one can be management-oriented application training, another can be systems/database theory, and another can be finance-data governance. Do not treat shared keywords as equivalent without source evidence.

Example user request this skill should handle:

> 用 `ustc-course-planner`，我是 2026 级管理学院金融学专业，计划 2026 秋选课。请根据 2026 秋全校开课 Excel、我的已有课表、金融学培养方案和我标记可替代的课程，推荐 3 个 AI/数学/金融交叉选课版本；允许少量叠课，但不要出现两门及以上同时重叠，也不能安排高新区和东区/西区/中区之间相邻节次跨校区。

## Required Output

When giving recommendations, include:

- Ranked schedule versions.
- The rendered HTML path, and PNG path only when explicitly generated.
- Conflict details by course, weekday, week overlap, and period overlap.
- Campus transfer hard-rule violations removed or explained as unavailable.
- Compact course detail table under the timetable.
- A `叠课情况` section for each version, with a no-overlap message when there are no conflicts.

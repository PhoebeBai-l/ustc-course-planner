# USTC Catalog Sources

Use these sources in read-only mode:

- Training plan: `https://catalog.ustc.edu.cn/plan`
- Substitution relation: `https://catalog.ustc.edu.cn/query/substitute`
- All-school course query: `https://catalog.ustc.edu.cn/query/lesson`
- Course quality and comments: 评课社区 `https://icourse.club/`
- Comprehensive teaching system: `https://jw.ustc.edu.cn`

Never submit enrollment actions.
If browser state is used, only read visible or downloaded data.
If live collection fails, ask for exported/copied data and normalize it through `normalize_courses.py`.

## Collection Notes

- Prefer downloaded Excel from the catalog query, visible table text, copied rows, or saved HTML over fragile assumptions.
- Preserve raw source text in normalized records when confidence is below high.
- Mark data from OCR or manual conversion with `confidence: low` or `confidence: medium` until the user reviews it.
- Treat capacity data as advisory because catalog query results may not be real-time.
- Use 评课社区 as an advisory source for teacher评价, course workload, grading, difficulty, and whether the course content matches the student's goal. Do not let review data override hard timetable, campus, or degree constraints.

## 2026 Fall Structured Course Download

For the all-school course catalog, use the public catalog first because it exposes a structured export:

1. Open `https://catalog.ustc.edu.cn/query/lesson`.
2. Set `学期` to `2026年秋季学期`.
3. Leave filters broad for all-school planning, or narrow by course name, teacher, department, level, course type, location, or time when the user asks for a focused search.
4. Wait for the result list to load and confirm the footer course count.
5. Click `下载当前结果为 Excel` at the bottom of the result list.
6. Treat the downloaded workbook as the raw structured source and normalize it with `scripts/normalize_courses.py`.

Use the comprehensive teaching system at `https://jw.ustc.edu.cn` for enrollment-state or student-specific data when the user has logged in and provides an export. Keep the workflow read-only.

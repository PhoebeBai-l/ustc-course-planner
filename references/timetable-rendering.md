# Timetable Rendering

Read this reference before rendering timetable outputs. Prioritize the interactive HTML output; PNG is optional.

## Grid

- Render seven day columns from Monday through Sunday.
- Render thirteen period rows.
- Show morning, afternoon, and evening bands.
- Use stable row and column dimensions so course blocks do not shift when text changes.

## Course Block

Each course block should show:

- course name
- teacher
- weeks
- periods
- location as `校区 + 教室`, for example `西区 1201`, `西区 3C203`, or `东区 教五`

Distinguish locked existing courses from recommended courses.
Keep course-block text compact. Full course details belong in the click detail panel and the course detail table below the timetable.

## Location Display

- Always show `校区 + 教室` in the course block, selected-course panel, and detail table.
- Use display labels such as `东区`, `西区`, `中区`, `高新区`, and `远端`; do not show only a bare classroom like `1201`.
- For classroom clues such as `1`, `2`, `3`, `5`, `教`, `教一`, `教二`, `教三`, `教五`, preserve the raw classroom text and infer the campus when source data supports it.
- Infer `西区` from `3A`, `3B`, `3C`, and examples like `3ABC`; render examples as `西区 3A102` or `西区 3C203`.
- Infer `高新区` from every location that starts with `G`, including `GT-*`, `GB-*`, and examples such as `G3`.
- Infer `远端` from locations such as `国金院` or `国际金融研究院`.
- If the campus cannot be inferred, keep the original location and mark the campus as `unknown` in data so the user can confirm.

## Markers

Show markers for:

- conflicts
- substitution evidence
- interest match
- campus warning
- workload warning in the version summary

## HTML Behavior

- Produce a standalone offline HTML file.
- Always produce `recommendation-summary.html`, including when no schedule version is feasible. Show top-level feasibility status, ordered reason codes, declared-constraint relaxation suggestions, degree-audit assessment status when available, and the official-audit claim ceiling.
- Include a version summary with final total credits, newly selected course credits, added-course count, the deterministic base score labeled "越高越优", final-total target-credit range when present, hard-constraint status, and search boundary.
- When `ranking_breakdown` is present, show `must_consider_count`, `prefer_count`, `utility_sum`, `preferred_credit_distance`, and `ranking_policy`. State that the complete ranking tuple determines version order and that the deterministic base score is only a later tie-breaking metric.
- Legacy recommendations without `total_credits` or `ranking_breakdown` remain renderable: calculate available credit totals from unique course objects and omit unavailable LLM metrics.
- If search was truncated, state that global optimality is not guaranteed. If target credits were not set, label the result as compatibility recommendation mode.
- Make every course block clickable.
- Highlight the selected course block.
- Show the selected course's important details in a `selected-course-panel`: classroom ID, credits, teacher, and date/time/location.
- Render a compact course detail table below the timetable with exactly these columns in order: sequence number, course name, credits, teacher, date/time/location, scheduled hours, and classroom ID.
- Do not show selected student count in the selected-course panel or the compact course detail table.
- Do not render recommendation-reason sections in the timetable HTML.
- Always render a `叠课情况` section below the course detail table. If conflicts exist, list the paired course names, weekday, overlapping weeks, and overlapping periods; otherwise show a compact no-overlap message.
- Do not depend on external assets.

## PNG Behavior

- Produce PNG only when explicitly requested.
- Use the same schedule model as the HTML output.
- Preserve the seven-day, thirteen-period, morning/afternoon/evening shape.

# Scoring Rules

Read this reference before ranking schedule versions.

## Priority Order

1. Training-plan and graduation requirement fit.
2. Required-course substitution value.
3. Hard feasibility rules, especially high-tech campus transfer bans.
4. Course semantics and quality evidence from catalog descriptions, prerequisites, and 评课社区.
5. Interest match from directions, knowledge points, specific courses, and teachers.
6. Conflict minimization.
7. Workload reasonableness.
8. Version diversity.

## Plan Audit

先做培养方案审计, then rank cross-disciplinary options.

- Identify missing required courses, directional electives, total-credit requirements, and term-sensitive courses.
- Check substitution relations before suggesting that a lower-priority existing course can be replaced.
- Separate "must satisfy degree progress" from "useful for interest exploration".
- If the training plan is missing or stale, mark the recommendation as provisional.

## Course Semantics And Quality

- Use catalog descriptions, prerequisites, course type, offering unit, and 评课社区 evidence to decide what a course actually teaches.
- For similar names, distinguish theory, application, system implementation, management, finance, and general-education versions.
- Prefer courses that match the student's target path by content and teaching quality, not only by keyword.
- Track workload, grading, teacher评价, difficulty, and learning value as advisory signals.
- Mark course-quality confidence as low when only the title is known.

## Conflict Penalties

- Conflicts are advisory, not automatically fatal.
- Detect conflicts by weekday, overlapping weeks, and overlapping periods.
- Penalize each overlapping week-period unit.
- Always list conflicts explicitly in output.
- Avoid versions with two or more simultaneous added-course overlaps unless no better version exists.

## Campus Rules

- Recognize `east`, `west`, `central`, `high_tech`, `remote`, and `unknown`.
- Infer west campus from locations such as `3A`, `3B`, and `3C`.
- Infer high-tech campus from every classroom/building clue that starts with `G`, including `GT-*`, `GB-*`, and examples such as `G3`.
- Treat `国金院` and `国际金融研究院` as `remote`.
- Hard-ban adjacent-period transfers between `high_tech`/`remote` and east, west, or central campus.
- Warn on unknown-campus adjacent transitions instead of silently marking them safe.

## Workload Warning

- Do not hard-enforce total credit or total hour caps in the first version.
- Warn when added courses make the version visibly heavy.
- Include workload warning text in recommendation explanations.

## Version Diversity

- Return multiple ranked versions when possible.
- Deduplicate versions by selected course IDs.
- Prefer versions that reveal different trade-offs rather than near-identical duplicates.

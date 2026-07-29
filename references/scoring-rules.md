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
- Treat low-confidence or sourceless substitutions as `needs_confirmation`, not as requirement coverage.
- The current audit counts each requirement independently. Disclose that cross-requirement credit reuse is not adjudicated and requires official confirmation.

## Full-Schedule Search

- When `settings.target_credits` has non-null values, generate complete candidate combinations whose final target-term total (`existing_courses` plus newly selected courses) is inside the requested range instead of only ranking one or two courses.
- Enforce final-total credit bounds, must-include/exclude rules, allowed campuses, avoided time windows, section mutual exclusion, configured conflict ceilings, and remote-campus adjacent-period bans as hard constraints.
- Use deterministic bounded beam search with configurable candidate and beam limits. Return the candidate limit, beam width, truncation facts, and whether optimality is guaranteed within the declared search boundary.
- Mark truncated results as not globally optimal. Do not hide a cutoff behind a recommendation score.
- Deduplicate schedules by selected course IDs and prefer versions with a meaningful course-set difference.
- Return top-level `feasibility.status`: `feasible` when at least one version exists, `infeasible` only when an untruncated search proves there is no version, and `unknown_due_to_truncation` when an empty truncated search cannot prove impossibility.
- Keep diagnostic reason codes in their declared stable order. Relaxation suggestions may identify only constraints the user actually declared; they must not modify the request or silently rerun it.

In deterministic mode, higher `score` is better after declared soft bonuses and penalties. In LLM mode, schedule versions are ordered by the complete ranking tuple: `must_consider_count`, `prefer_count`, `utility_sum`, `preferred_credit_distance`, deterministic solver metrics, conflict units, and stable course IDs. The retained `score` is therefore a deterministic base score and is not, by itself, the final LLM-mode rank.

## Course Semantics And Quality

- Use catalog descriptions, prerequisites, course type, offering unit, and 评课社区 evidence to decide what a course actually teaches.
- For similar names, distinguish theory, application, system implementation, management, finance, and general-education versions.
- Prefer courses that match the student's target path by content and teaching quality, not only by keyword.
- Track workload, grading, teacher评价, difficulty, and learning value as advisory signals.
- Mark course-quality confidence as low when only the title is known.

## Conflict Penalties

- Conflicts are advisory only when the configured hard ceilings allow them.
- Detect conflicts by weekday, overlapping weeks, and overlapping periods.
- Penalize each overlapping week-period unit.
- Always list conflicts explicitly in output.
- Reject versions that exceed `max_conflict_units` or `max_simultaneous_overlaps`; otherwise rank lower-conflict versions higher.

## Campus Rules

- Recognize `east`, `west`, `central`, `high_tech`, `remote`, and `unknown`.
- Infer west campus from locations such as `3A`, `3B`, and `3C`.
- Infer high-tech campus from every classroom/building clue that starts with `G`, including `GT-*`, `GB-*`, and examples such as `G3`.
- Treat `国金院` and `国际金融研究院` as `remote`.
- Hard-ban adjacent-period transfers between `high_tech`/`remote` and east, west, or central campus.
- Warn on unknown-campus adjacent transitions instead of silently marking them safe.

## Workload Warning

- Enforce an explicit final target-term total-credit range as a hard schedule boundary; treat the separate heavy-workload threshold as a warning.
- Warn when added courses make the version visibly heavy.
- Include workload warning text in recommendation explanations.

## Version Diversity

- Return multiple ranked versions when possible.
- Deduplicate versions by selected course IDs.
- Prefer versions that reveal different trade-offs rather than near-identical duplicates.

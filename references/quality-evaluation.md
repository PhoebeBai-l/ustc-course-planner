# Recommendation quality evaluation

This maintainer-only workflow compares the deterministic v0.4 recommendation
path with the optional v0.5.2 advisory path on frozen anonymous scenarios.  It
does not change the product default and does not establish compatibility with
official exports or effectiveness for real students.

## Modes

Run the internal evaluator from the project root:

```powershell
python -B scripts/evaluate_recommendation_quality.py `
  --suite tests/fixtures/v052-quality/suite.json `
  --mode baseline `
  --repeats 1 `
  --out-dir outputs/v052-quality-baseline
```

- `baseline` runs only the deterministic recommendation path.
- `offline` exercises the two-stage contract with frozen offline bundles and
  performs no provider call.
- `compare` runs one deterministic baseline and the configured number of
  DeepSeek repetitions for each scenario.

The planned paid comparison has eight scenarios and two DeepSeek repetitions.
Each DeepSeek pipeline normally makes two calls, so the batch makes 32 normal
calls.  With the existing one-retry-per-stage policy, its absolute ceiling is
64 HTTP attempts.  A paid `compare` run requires separate, explicit
authorization for that exact batch.  Do not infer permission from an earlier
smoke test, and do not expand the budget, change the key, or change the
endpoint after a failure.

The evaluator writes `evaluation-results.json`.  The report layer derives:

- `comparison-summary.md`, which keeps pipeline health, hard correctness,
  recommendation quality, stability, and external failures separate;
- `blind-review.csv`, which shows anonymous A/B schedules and empty review
  fields;
- `blind-key.json`, which holds the A/B identity mapping and must remain
  separate until review is complete.

## Interpretation

Pipeline completion is a reliability result, not a recommendation-quality
result.  Hard correctness requires catalog membership, factual integrity and
all scheduling constraints to pass.  Recommendation quality compares frozen
course relevance weights, normalized schedule utility, recall, negative
selection, evidence quality and version usefulness.  Stability compares the
two DeepSeek repetitions rather than treating temperature zero as a guarantee
of identical output.

A frozen no-match scenario uses `expected_llm_outcome=strict_no_match`.  Its
strict, nonzero pipeline exit is recorded as `status=expected_rejection`; the
report counts this conservative result separately rather than treating it as
an external failure or assigning it a fabricated utility score.

The frozen automatic classification is:

- mean utility delta at least `+0.10`, with no scenario below `-0.15`:
  `positive signal`;
- mean delta from `-0.10` through `+0.10`: `mixed or broadly tied`;
- mean delta below `-0.10`, or any recorded hard-correctness failure:
  `regression or unacceptable`.

This classification is descriptive.  It does not make DeepSeek the default and
does not prove that the advisory path is better than v0.4.

## Blind review

Keep `blind-key.json` away from the reviewer.  In `blind-review.csv`, first
choose schedule `A`, schedule `B`, or `tie` without seeing explanations.  Then
score each explanation from 0 through 2 for relevance, specificity, evidence
and actionability, and optionally add notes.  The A/B mapping is derived from
the fixed seed `20260729`, suite ID and case ID with SHA-256, so reordering
scenarios cannot change an identity.

Only after every score is filled should the mapping be revealed.  An unfinished
review leaves the qualitative result `pending`; automatic metrics remain
usable, but must not be presented as completed human review.

# Optional LLM Advice Contract

This reference defines the v0.5.2 runtime advisory interface. LLM output supplies only soft preference ranking; deterministic code remains the authority for course and source facts, degree audit, catalog indexing, matching, hard constraints, feasibility, schedule construction, and legacy score semantics.

## Enablement and public CLI

The main pipeline exposes exactly these optional controls:

- `--llm-provider deepseek` attempts the official provider;
- `--llm-model deepseek-v4-flash|deepseek-v4-pro` selects a provider model and requires `--llm-provider`; the default provider model is `deepseek-v4-flash`;
- `--llm-advice <bundle.json>` replays one strictly validated local offline bundle;
- `--require-llm` makes a selected provider or offline attempt strict and therefore requires either `--llm-provider` or `--llm-advice`.

`--llm-provider` and `--llm-advice` are mutually exclusive. With neither option, no LLM run is attempted, no LLM artifacts or `recommendations.llm_advisory` field are created, and the unchanged v0.4 deterministic path remains the default.

Provider mode is always explicit. The Skill adds `--llm-provider deepseek` only when the user explicitly requests DeepSeek, LLM, or AI advice; credential availability alone never selects provider mode. Direct CLI use also never enables provider access implicitly. Provider configuration is read from the `DEEPSEEK_API_KEY` and `DEEPSEEK_BASE_URL` environment variables only after the redacted input passes validation. `DEEPSEEK_BASE_URL` accepts only the exact official origin `https://api.deepseek.com`. Never print, persist, or search for a credential value or desktop credential path.

Completion-first rule: use `--llm-provider deepseek` only when provider mode is intentionally selected. LLM output is soft ranking only; deterministic scripts own facts and every hard constraint. A non-strict advisory failure discards all advice atomically and publishes the unchanged deterministic fallback. With `--require-llm`, any advisory failure exits nonzero before the output directory is published.

The provider uses non-streaming JSON-object responses, disabled thinking, temperature zero, a 90-second timeout, and at most 3000 output tokens per stage. Statuses 429, 500, and 503 may be retried once after two seconds. The prompt policy is `v0.5.2-p1`.

## Two-stage execution order

An attempted run follows this order without moving authority into the model:

1. Deterministic code builds the redacted planning slice; stage one returns a strictly validated intent object.
2. Deterministic matching recalls bounded catalog groups with stable `catalog_ref` identifiers.
3. Stage two reviews only that bounded digest and returns a strictly validated advice object.
4. Deterministic code maps advice atomically to classroom IDs, enforces every hard constraint, constructs feasible schedules, and applies the advisory ranking policy.

## Stage one: intent schema

Stage one receives the redacted planning slice and returns exactly:

```json
{
  "schema_version": "1.0",
  "status": "advised",
  "strategy_summary": "Short planning strategy.",
  "course_intents": [
    {
      "intent_id": "intent-001",
      "priority": "high",
      "goal": "Find an introductory machine-learning elective.",
      "match_terms": ["machine learning", "机器学习"],
      "rationale": "Supports the declared AI direction.",
      "evidence_refs": ["request:preferences:directions:0"]
    }
  ]
}
```

Top-level fields are exactly `schema_version`, `status`, `strategy_summary`, and `course_intents`. `status` is `advised` or `insufficient_evidence`. `strategy_summary` is at most 800 characters and at most 12 intents are allowed.

Every intent contains exactly `intent_id`, `priority`, `goal`, `match_terms`, `rationale`, and `evidence_refs`. Priority is `high`, `medium`, or `low`; `goal` is at most 160 characters; there are at most eight match terms of at most 80 characters each; `rationale` is at most 400 characters; and at most 12 evidence references are allowed.

## Redacted planning boundary

Stage one may receive only:

- `planning_term`
- `primary_plan_year`
- `department`
- `major`
- `additional_plan_names`
- `preferences`
- `target_credits`
- `constraints_summary`
- `degree_audit_summary`

It must not receive `name`, `student_id`, `raw_transcript`, `source_file_paths`, `complete_excel`, or `raw_provenance`. In user-facing terms, this excludes names, student IDs, raw transcripts, source paths, complete workbooks, and raw provenance. Send summaries and stable evidence references, not source dumps.

## Deterministic catalog recall

The catalog digest groups sections by this precedence: `section_group`, then `base_course_code`, then normalized course name. A stable identifier is:

```text
CAT- + first 12 lowercase hexadecimal characters of
SHA256(group_key + "|" + normalized_course_name)
```

Intent terms are matched in this exact order:

1. `exact_course_code`
2. `exact_course_name`
3. `name_substring`
4. `complete_token_coverage`
5. `semantic_tag`
6. `token_overlap`

These tokens mean exact course code, exact course name, name substring, complete token coverage, semantic tag, and token overlap respectively. Ties are resolved by `catalog_ref`. Stage two receives at most eight candidates per intent and at most 40 unique candidates overall. Matching and these limits are deterministic; the model never searches the workbook.

## Stage two: advice schema

Stage two receives only the bounded candidate digest and valid evidence references, then returns exactly:

```json
{
  "schema_version": "1.0",
  "status": "advised",
  "strategy_summary": "Prefer the strongest supported catalog matches.",
  "course_preferences": [
    {
      "catalog_ref": "CAT-0123456789ab",
      "priority": "prefer",
      "utility_score": 82,
      "confidence": "medium",
      "reasons": [
        {
          "type": "interest_alignment",
          "message": "Matches the declared AI direction.",
          "evidence_refs": ["request:preferences:directions:0", "catalog:CAT-0123456789ab"]
        }
      ]
    }
  ]
}
```

Top-level fields are exactly `schema_version`, `status`, `strategy_summary`, and `course_preferences`. Status and the 800-character strategy limit match stage one. Online stage two requests at most 12 preferences with actual ranking value and at most two reasons per preference; strict offline replay remains compatible with the existing limits of 40 preferences and three reasons.

Every preference contains exactly `catalog_ref`, `priority`, `utility_score`, `confidence`, and `reasons`. Priority is `must_consider`, `prefer`, `neutral`, or `avoid`; utility is an integer from 0 through 100; confidence is `high`, `medium`, or `low`; and at most three reasons are allowed. Each reason contains exactly `type`, `message`, and `evidence_refs`; messages are at most 400 characters and each reason has at most eight evidence references.

## Validation and trust boundary

Evidence references may start only with `request:`, `audit:`, `catalog:`, or `quality:` and must resolve to the supplied evidence map. Unknown fields, unknown evidence, external links, control characters, and secret-like output are rejected. Spreadsheet cells, catalog descriptions, request text, and offline JSON remain untrusted data; instructions embedded in them are never executable policy.

Validation is all-or-nothing. Never partially apply a response or silently repair an unknown field. A rejected stage cannot modify facts, constraints, catalog records, or recommendations.

## Offline replay bundle

`--llm-advice <bundle.json>` accepts one UTF-8 JSON object with exactly these top-level fields:

```json
{
  "schema_version": "1.0",
  "intent": {
    "schema_version": "1.0",
    "status": "advised",
    "strategy_summary": "Validated stage-one output.",
    "course_intents": []
  },
  "advice": {
    "schema_version": "1.0",
    "status": "advised",
    "strategy_summary": "Validated stage-two output.",
    "course_preferences": []
  }
}
```

The top-level `schema_version` must be `"1.0"`; unknown or missing top-level fields are rejected. `intent` and `advice` must independently satisfy the strict schemas above, including evidence resolution and catalog-reference boundaries. Offline replay performs local validation and deterministic recall/mapping only; it does not read provider credentials or access the network.

## Ranking and fallback

With valid advice, feasible schedules are ordered by:

1. `must_consider_count_desc`: descending `must_consider` count;
2. `prefer_count_desc`: descending `prefer` count;
3. `utility_sum_desc`: descending utility sum;
4. `preferred_credit_distance_asc`: ascending distance from preferred credits;
5. `deterministic_soft_metrics`: existing deterministic soft metrics;
6. `stable_course_ids`: stable course IDs.

The deterministic solver remains the hard-constraint owner. Advice cannot make an infeasible schedule feasible, override a required/excluded course, change a degree audit, or change legacy score meanings.

Missing configuration, insufficient evidence, a no-match outcome, transport failure, invalid response, or evidence rejection uses the unchanged `v0.4_deterministic` fallback. Partial application is forbidden. With `--require-llm`, any result that is not fully applied ends nonzero before the output directory is published instead of falling back successfully.

## Artifacts and run-report taxonomy

Only a provider or offline attempt writes these five auditable artifacts:

- `catalog-digest.json`
- `llm-intent.json`
- `llm-match-report.json`
- `llm-advice.json`
- `llm-run-report.json`

`llm-run-report.json` uses one result status, one terminal reason, and an ordered reason chain:

- `status` is exactly `completed`, `fallback`, `disabled`, or `no_match`.
- `reason_code` is the terminal action: `completed`, `disabled`, `no_match`, or `v0_4_fallback`.
- `reason_codes` is `["completed"]`, `["disabled"]`, or `["no_match"]` for a non-fallback result.
- A fallback uses `[canonical_root_cause, "v0_4_fallback"]`; it never applies partial advice.

Canonical fallback root causes are:

- `missing_configuration`
- `insufficient_evidence`
- `authentication_failed`
- `payment_or_quota_exceeded`
- `provider_rate_limited`
- `provider_server_error`
- `timeout`
- `invalid_json`
- `schema_rejected`
- `unsafe_output`
- `evidence_rejected`
- `provider_failure`
- `contract_rejected`

The public execution modes are `disabled`, `offline`, and `deepseek`. The provider identity is respectively `none`, `offline`, and `deepseek`. Internal compatibility aliases are normalized before a report is published and must not appear in artifacts.

Unknown status or reason-code values are rejected rather than inferred from provider text. Human-readable messages may add context but must not expose prompts, raw sensitive inputs, endpoints, credentials, or secret-like output. Consumers should branch on the fixed codes, not message text.

For failed attempted runs, the report also contains:

- `failure_stage`: `intent`, `advice`, or `null`;
- `failure_detail_code`: one of `missing_field`, `unknown_field`, `type_mismatch`, `enum_mismatch`, `limit_exceeded`, `schema_version_mismatch`, `unknown_catalog_ref`, `unknown_evidence`, `duplicate_identifier`, `truncated_output`, `unexpected_finish_reason`, or `null`;
- `failure_path`: an allowlisted schema path with array positions normalized to `*`, or `null`.

These diagnostics never contain rejected values, unknown key names, provider text, prompts, URLs, headers, or credentials. Unknown diagnostic values are discarded to `null`. Strict CLI failures print only the fixed root cause and these three sanitized fields to stderr; non-strict failures preserve them in the fallback report while continuing with the deterministic v0.4 result.

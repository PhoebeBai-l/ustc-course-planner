# Maintainer runbook

This document covers controlled provider smoke testing and cleanup. It is not part of the user-facing planning workflow.

## Authorization and budget

- Run a live smoke only when the current request explicitly authorizes the provider, credential source, endpoint, model, data class, and call budget.
- One explicit authorization permits one smoke round by default. A second round is allowed only when the same request explicitly budgets it and the first round exposes a locally repairable, sanitized contract diagnostic.
- A stage may use the adapter's built-in transport retry: retry HTTP 429, 500, or 503 once after two seconds. This retry stays inside the authorized round.
- Never switch credentials, models, origins, or providers to work around a failure unless separately authorized.

## Minimal preflight

1. Confirm the relevant adapter and offline end-to-end tests pass.
2. Use anonymous synthetic catalog and planning inputs only.
3. Require the exact official origin `https://api.deepseek.com` and `/chat/completions`.
4. Use non-streaming JSON output, disabled thinking, and the configured per-stage timeout and token limit.
5. Create a private temporary directory outside tracked project content.
6. Pass `--skip-paike`; the smoke round must not contact any service other than the authorized DeepSeek endpoint.

Do not rerun unrelated test matrices as an additional smoke gate.

## Credential handling

- Read a credential only from the source explicitly authorized for this round.
- Inject it only into the isolated smoke subprocess environment.
- Do not copy it into the parent process environment, command line, log, report, fixture, or project file.
- Do not print raw requests, responses, headers, endpoints containing query data, or exception text that could contain a secret.
- Destroy the subprocess environment and temporary files when the round ends.

## Acceptance

Validate the complete public result, not only the first HTML file:

- all five LLM artifacts;
- `recommendations.json`, normalized data, degree audit, and summary;
- every emitted `version-*.html`;
- every advice `catalog_ref` belongs to deterministic recall;
- at least one advised course enters the first version;
- target credits, campus rules, overlaps, same-course section exclusion, and all remaining hard constraints still pass.

Emit exactly one compact, secret-free `ResultEvent`:

```json
{
  "status": "success | external_blocked | code_blocked",
  "summary_code": "smoke_accepted | local_acceptance_rejected | invalid_invocation | missing_configuration | provider_failure | contract_rejected"
}
```

- Use `success/smoke_accepted` only when every acceptance check passes.
- Use `external_blocked` only for `authentication_failed`, `missing_configuration`, `payment_or_quota_exceeded`, `provider_rate_limited`, `provider_server_error`, `timeout`, or a fixed transport-level `provider_failure`.
- Use `code_blocked` for `schema_rejected`, `contract_rejected`, `invalid_json`, `evidence_rejected`, `unsafe_output`, `no_match`, `insufficient_evidence`, invocation, artifact, leak, or cleanup failure.
- Never place free text, provider output, request headers, URLs, credentials, identity data, or local credential paths in the event.

When the first authorized round is `code_blocked` and the run report contains an allowlisted `failure_stage`, `failure_detail_code`, and `failure_path`, make at most one in-contract local fix and run only the affected focused tests before the explicitly budgeted second round. Do not retain the rejected response or start a third round.

## Cleanup and handoff

1. Terminate only subprocesses created for this round.
2. Remove only the private temporary inputs and outputs created for this round.
3. Verify the project contains no credential value, credential fragment, private path, or new bytecode cache.
4. Report the model alias, result status, fixed summary code, call/retry counts, token and latency buckets, and artifact hashes without secrets.
5. Stop after the authorized round. Record an external blocker without automatically launching another live call.

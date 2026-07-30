# Project instructions

These instructions apply to the whole repository. Follow the latest user request and any narrower task brief first.

## Work completion first

- Treat historical plans, archived tasks, manifests, execution graphs, and acceptance ledgers as background evidence, not current gates.
- Do ordinary local inspection, editing, focused testing, and in-scope fixes without extra approval.
- Preserve unrelated files and partial user work. Do not reset, regenerate, or delete them as cleanup.
- Keep public contracts, shared architecture, integration, and final acceptance in the coordinating task.

## Parallel work

- Use at most three temporary subagents, and only for dependency-ready work with disjoint write scopes.
- Do not allow subagents to delegate recursively.
- Give every subagent one bounded outcome, an exclusive write scope, focused tests, and explicit prohibited actions.
- Let subagents run only the focused tests for their changes. The coordinating task runs one final full test suite after integration.
- Do not create persistent tasks, heartbeat monitors, plan hashes, baseline manifests, or task ledgers for ordinary single-session work.

## Verification

- Start with the smallest test that exercises the changed behavior.
- Fix reproducible failures within the assigned scope and rerun that focused check.
- Run `python -B -m unittest discover -s tests` once after all integrated changes that affect shared contracts.
- Run Skill Creator validation after changing `SKILL.md` or `agents/openai.yaml`.
- Do not duplicate equivalent test matrices merely to satisfy superseded process language.

## Controlled actions

Network access, credentials, real student data, installation, commit, push, pull request, publication, deployment, and destructive cleanup require explicit authorization for that exact action. A subagent does not inherit such authority unless its brief says so.

For an authorized DeepSeek smoke test, follow [docs/maintainer-runbook.md](docs/maintainer-runbook.md). Product instructions belong in `SKILL.md` and `references/`; maintenance and release procedures do not.

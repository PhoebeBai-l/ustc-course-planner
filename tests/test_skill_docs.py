from pathlib import Path
import re
import tomllib
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]


def read(relative_path: str) -> str:
    return (SKILL_ROOT / relative_path).read_text(encoding="utf-8")


PUBLIC_LLM_DOCS = (
    "SKILL.md",
    "README.md",
    "agents/openai.yaml",
    "references/llm-advice.md",
)


class SkillDocumentationTests(unittest.TestCase):
    def test_v052_metadata_keeps_dependencies_and_scopes_planning(self):
        project = tomllib.loads(read("pyproject.toml"))["project"]

        self.assertEqual(project["name"], "ustc-course-planner")
        self.assertEqual(project["version"], "0.5.2")
        self.assertEqual(project["dependencies"], ["PyYAML>=6.0"])
        self.assertIn("term-planning", project["description"])
        self.assertNotIn("read-only", project["description"].lower())

    def test_skill_is_lean_and_uses_progressive_disclosure(self):
        skill = read("SKILL.md")

        self.assertLess(len(skill), 5_000)
        self.assertIn("specified target term", skill)
        self.assertIn("Planning-only with respect to university systems", skill)
        self.assertIn("writes local planning artifacts", skill)
        self.assertIn("never changes enrollment state", skill)

        references = re.findall(r"\]\((references/[^)]+)\)", skill)
        self.assertGreaterEqual(len(references), 6)
        for relative_path in references:
            with self.subTest(reference=relative_path):
                self.assertTrue((SKILL_ROOT / relative_path).is_file())

        for schema_detail in [
            "max_course_intents",
            "max_course_preferences",
            "max_reason_message_chars",
            "max_reason_evidence_refs",
            "authentication_failed",
            "provider_rate_limited",
        ]:
            self.assertNotIn(schema_detail, skill)

    def test_llm_enablement_is_explicit_on_every_public_surface(self):
        documents = {path: read(path) for path in PUBLIC_LLM_DOCS}

        for path, document in documents.items():
            with self.subTest(path=path):
                self.assertNotIn("credentials are already configured", document)
                self.assertNotIn("supported credentials", document)

        self.assertIn(
            "only when the user explicitly requests DeepSeek, LLM, or AI advice",
            documents["SKILL.md"],
        )
        self.assertIn(
            "环境中存在凭据本身不会触发联网",
            documents["README.md"],
        )
        self.assertIn(
            "credential availability alone never selects provider mode",
            documents["references/llm-advice.md"],
        )
        self.assertIn(
            "Keep LLM advice off unless I explicitly request",
            documents["agents/openai.yaml"],
        )

    def test_public_docs_exclude_maintainer_smoke_process(self):
        prohibited = [
            "ResultEvent",
            "coordinator-owned",
            "Child tasks",
            "at most two official",
            "second official smoke",
            "no third round",
            "live-smoke",
            "完整本地门禁",
            "最多进行两轮",
        ]

        for path in PUBLIC_LLM_DOCS:
            document = read(path)
            with self.subTest(path=path):
                for phrase in prohibited:
                    self.assertNotIn(phrase.lower(), document.lower())

    def test_agents_metadata_is_short_and_matches_the_skill(self):
        metadata = read("agents/openai.yaml")
        prompt_match = re.search(r'^\s*default_prompt: "(.*)"$', metadata, re.MULTILINE)

        self.assertIsNotNone(prompt_match)
        prompt = prompt_match.group(1)
        self.assertGreaterEqual(len(prompt), 300)
        self.assertLessEqual(len(prompt), 500)
        self.assertIn("$ustc-course-planner", prompt)
        self.assertIn("target term", prompt)
        self.assertIn("soft ranking", prompt)
        self.assertIn("hard constraint", prompt)
        self.assertNotIn("--llm-model", prompt)
        self.assertNotIn("catalog-digest.json", prompt)

    def test_maintainer_process_lives_only_in_the_runbook(self):
        agents = read("AGENTS.md")
        runbook = read("docs/maintainer-runbook.md")

        for rule in [
            "historical plans",
            "not current gates",
            "at most three temporary subagents",
            "Do not allow subagents to delegate recursively",
            "disjoint write scopes",
            "one final full test suite",
            "Network access, credentials",
        ]:
            self.assertIn(rule, agents)

        for rule in [
            "One explicit authorization permits one smoke round by default",
            "HTTP 429, 500, or 503",
            "once after two seconds",
            "https://api.deepseek.com",
            "ResultEvent",
            "success | external_blocked | code_blocked",
            "Remove only the private temporary",
            "--skip-paike",
            "schema_rejected",
            "code_blocked",
        ]:
            self.assertIn(rule, runbook)
        self.assertNotIn("at most two official", runbook.lower())
        self.assertNotIn("no third round", runbook.lower())

    def test_llm_reference_covers_cli_two_stage_and_trust_boundary(self):
        contract = read("references/llm-advice.md")

        for phrase in [
            "--llm-provider deepseek",
            "--llm-model deepseek-v4-flash|deepseek-v4-pro",
            "--llm-advice <bundle.json>",
            "--require-llm",
            "mutually exclusive",
            "unchanged v0.4 deterministic path remains the default",
            "https://api.deepseek.com",
            "Stage one",
            "Deterministic matching",
            "Stage two",
            "catalog_ref",
            "Partial application is forbidden",
        ]:
            self.assertIn(phrase, contract)

        for prohibited in [
            "student ID",
            "raw transcript",
            "source paths",
            "complete workbook",
            "raw provenance",
        ]:
            self.assertIn(prohibited, contract)

    def test_offline_bundle_is_exact_and_local_only(self):
        contract = read("references/llm-advice.md")

        for phrase in [
            "exactly these top-level fields",
            '"schema_version": "1.0"',
            '"intent"',
            '"advice"',
            "unknown or missing top-level fields are rejected",
            "does not read provider credentials or access the network",
        ]:
            self.assertIn(phrase, contract)

    def test_llm_run_report_taxonomy_matches_the_runtime_contract(self):
        contract = read("references/llm-advice.md")

        for status in ["completed", "fallback", "disabled", "no_match"]:
            self.assertIn(f"`{status}`", contract)
        for terminal_reason in [
            "completed",
            "disabled",
            "no_match",
            "v0_4_fallback",
        ]:
            self.assertIn(f"`{terminal_reason}`", contract)
        for root_cause in [
            "missing_configuration",
            "insufficient_evidence",
            "authentication_failed",
            "payment_or_quota_exceeded",
            "provider_rate_limited",
            "provider_server_error",
            "timeout",
            "invalid_json",
            "schema_rejected",
            "unsafe_output",
            "evidence_rejected",
            "provider_failure",
            "contract_rejected",
        ]:
            self.assertIn(f"`{root_cause}`", contract)

        self.assertIn(
            '[canonical_root_cause, "v0_4_fallback"]',
            contract,
        )
        self.assertIn("Unknown status or reason-code values are rejected", contract)
        self.assertIn("v0.5.2-p1", contract)
        self.assertIn("at most 3000 output tokens per stage", contract)
        self.assertIn("failure_detail_code", contract)
        self.assertIn("failure_path", contract)
        self.assertIn("Unknown diagnostic values are discarded to `null`", contract)

    def test_public_docs_do_not_claim_unverified_export_compatibility(self):
        public_docs = "\n".join(
            [
                read("SKILL.md"),
                read("README.md"),
                read("references/source-inputs.md"),
            ]
        )

        self.assertNotIn("official-export compatible", public_docs)
        self.assertNotIn("compatible with all official exports", public_docs)
        self.assertIn(
            "compatibility claims are limited to synthetic structured fixtures",
            public_docs,
        )


if __name__ == "__main__":
    unittest.main()

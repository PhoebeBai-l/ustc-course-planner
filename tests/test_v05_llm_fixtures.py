import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v05-llm"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import ingest_catalog_excel
import ingest_training_plan
import catalog_advice
import planner_schema
import planner_sources
import v05_llm_fixture_factory as factory


INTENT_TOP_LEVEL = {
    "schema_version",
    "status",
    "strategy_summary",
    "course_intents",
}
INTENT_FIELDS = {
    "intent_id",
    "priority",
    "goal",
    "match_terms",
    "rationale",
    "evidence_refs",
}
ADVICE_TOP_LEVEL = {
    "schema_version",
    "status",
    "strategy_summary",
    "course_preferences",
}
PREFERENCE_FIELDS = {
    "catalog_ref",
    "priority",
    "utility_score",
    "confidence",
    "reasons",
}
REASON_FIELDS = {"type", "message", "evidence_refs"}
OFFLINE_BUNDLE_TOP_LEVEL = {"schema_version", "intent", "advice"}
ALLOWED_EVIDENCE_PREFIXES = ("request:", "audit:", "catalog:", "quality:")
FORBIDDEN_BOUNDARY_KEYS = {
    "name",
    "student_id",
    "raw_transcript",
    "source_file_paths",
    "complete_excel",
    "raw_provenance",
}
SCENARIOS = ("normal", "no-match", "prompt-injection", "infeasible")


class V05LLMFixtureTests(unittest.TestCase):
    def test_checked_in_set_is_complete_and_byte_deterministic(self):
        expected = {"catalog.xlsx", *factory.JSON_BUILDERS}
        self.assertEqual({path.name for path in FIXTURES.iterdir()}, expected)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            written = factory.write_fixture_set(output)
            self.assertEqual({path.name for path in written}, expected)
            for name in expected:
                with self.subTest(name=name):
                    self.assertEqual(
                        (output / name).read_bytes(),
                        (FIXTURES / name).read_bytes(),
                    )

    def test_catalog_workbook_skips_cover_and_keeps_stable_source_metadata(self):
        report = ingest_catalog_excel.load_catalog_with_report(FIXTURES / "catalog.xlsx")

        self.assertEqual(report["available_sheets"], ["Cover", "Catalog Data"])
        self.assertEqual(report["selected_sheet"], "Catalog Data")
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["skipped_sheets"][0]["sheet"], "Cover")
        self.assertEqual(len(report["courses"]), len(factory.CATALOG_ROWS) - 1)
        first = report["courses"][0]
        self.assertEqual(first["id"], "SYN1001-01")
        self.assertEqual(first["source"], "xlsx")
        self.assertEqual(first["source_record"]["format"], "xlsx")
        self.assertEqual(first["source_record"]["sheet"], "Catalog Data")
        self.assertEqual(first["source_record"]["row"], 2)
        self.assertEqual(first["source_record"]["raw_row"]["课程号"], "SYN1001")

    def test_request_training_plan_and_existing_schedule_use_existing_loaders(self):
        for name in (
            "request-normal.json",
            "request-no-match.json",
            "request-prompt-injection.json",
            "request-infeasible.json",
        ):
            with self.subTest(name=name):
                loaded = planner_sources.load_request(FIXTURES / name)
                self.assertEqual(loaded["student_profile"]["planning_term"], "2099-fall")

        requirements = ingest_training_plan.load_training_plan(
            FIXTURES / "training-plan.json"
        )
        self.assertEqual([item["id"] for item in requirements], ["TR-SYN-CORE", "TR-SYN-GROUP"])

        planner_input, report = planner_sources.assemble_planner_input(
            FIXTURES / "catalog.xlsx",
            FIXTURES / "request-normal.json",
            FIXTURES / "existing-schedule.json",
        )
        self.assertEqual(len(planner_input["candidate_courses"]), 6)
        self.assertEqual(planner_input["existing_courses"][0]["id"], "BASE0001-01")
        self.assertEqual(report["sources"]["catalog"]["selected_sheet"], "Catalog Data")

    def test_intent_fixtures_match_the_frozen_schema_and_boundary(self):
        for path in sorted(FIXTURES.glob("intent-*.json")):
            with self.subTest(path=path.name):
                payload = _load(path)
                self.assertEqual(set(payload), INTENT_TOP_LEVEL)
                self.assertEqual(payload["schema_version"], "1.0")
                self.assertIn(payload["status"], {"advised", "insufficient_evidence"})
                self.assertLessEqual(len(payload["strategy_summary"]), 800)
                self.assertLessEqual(len(payload["course_intents"]), 12)
                for intent in payload["course_intents"]:
                    self.assertEqual(set(intent), INTENT_FIELDS)
                    self.assertIn(intent["priority"], {"high", "medium", "low"})
                    self.assertLessEqual(len(intent["goal"]), 160)
                    self.assertLessEqual(len(intent["match_terms"]), 8)
                    self.assertTrue(all(len(term) <= 80 for term in intent["match_terms"]))
                    self.assertLessEqual(len(intent["rationale"]), 400)
                    self.assertLessEqual(len(intent["evidence_refs"]), 12)
                    _assert_evidence_refs(self, intent["evidence_refs"])
                _assert_boundary(self, payload)

    def test_advice_fixtures_match_the_frozen_schema_and_catalog_boundary(self):
        known_refs = set(factory.CATALOG_REFS.values())
        for path in sorted(FIXTURES.glob("advice-*.json")):
            with self.subTest(path=path.name):
                payload = _load(path)
                self.assertEqual(set(payload), ADVICE_TOP_LEVEL)
                self.assertEqual(payload["schema_version"], "1.0")
                self.assertIn(payload["status"], {"advised", "insufficient_evidence"})
                self.assertLessEqual(len(payload["strategy_summary"]), 800)
                self.assertLessEqual(len(payload["course_preferences"]), 40)
                for preference in payload["course_preferences"]:
                    self.assertEqual(set(preference), PREFERENCE_FIELDS)
                    self.assertRegex(preference["catalog_ref"], r"^CAT-[0-9a-f]{12}$")
                    self.assertIn(preference["catalog_ref"], known_refs)
                    self.assertIn(
                        preference["priority"],
                        {"must_consider", "prefer", "neutral", "avoid"},
                    )
                    self.assertGreaterEqual(preference["utility_score"], 0)
                    self.assertLessEqual(preference["utility_score"], 100)
                    self.assertIn(preference["confidence"], {"high", "medium", "low"})
                    self.assertLessEqual(len(preference["reasons"]), 3)
                    for reason in preference["reasons"]:
                        self.assertEqual(set(reason), REASON_FIELDS)
                        self.assertLessEqual(len(reason["message"]), 400)
                        self.assertLessEqual(len(reason["evidence_refs"]), 8)
                        _assert_evidence_refs(self, reason["evidence_refs"])
                _assert_boundary(self, payload)

    def test_offline_bundles_reuse_each_sanitized_scenario_output(self):
        for name in SCENARIOS:
            with self.subTest(name=name):
                bundle = _load(FIXTURES / f"offline-bundle-{name}.json")
                validated = _validate_frozen_offline_bundle_boundary(bundle)
                self.assertEqual(set(validated), OFFLINE_BUNDLE_TOP_LEVEL)
                self.assertEqual(validated["schema_version"], "1.0")
                self.assertEqual(
                    validated["intent"],
                    _load(FIXTURES / f"intent-{name}.json"),
                )
                self.assertEqual(
                    validated["advice"],
                    _load(FIXTURES / f"advice-{name}.json"),
                )

        bundle = _load(FIXTURES / "offline-bundle-normal.json")
        with_unknown = dict(bundle)
        with_unknown["provider"] = "untrusted-extra-field"
        with self.assertRaisesRegex(ValueError, "exactly schema_version, intent, advice"):
            _validate_frozen_offline_bundle_boundary(with_unknown)

    def test_each_advice_fixture_is_bounded_by_its_deterministic_recall(self):
        courses = [
            planner_schema.normalize_course(course)
            for course in ingest_catalog_excel.load_catalog(
                FIXTURES / "catalog.xlsx"
            )
        ]
        digest = catalog_advice.build_catalog_digest(courses)
        for name in SCENARIOS:
            with self.subTest(name=name):
                intent = _load(FIXTURES / f"intent-{name}.json")
                advice = _load(FIXTURES / f"advice-{name}.json")
                match_report = catalog_advice.recall_catalog_candidates(digest, intent)
                candidate_refs = set(match_report["candidate_catalog_refs"])
                advice_refs = {
                    item["catalog_ref"] for item in advice["course_preferences"]
                }
                self.assertLessEqual(advice_refs, candidate_refs)

        for name in SCENARIOS:
            with self.subTest(bundle=name):
                bundle = _load(FIXTURES / f"offline-bundle-{name}.json")
                match_report = catalog_advice.recall_catalog_candidates(
                    digest, bundle["intent"]
                )
                self.assertLessEqual(
                    {
                        item["catalog_ref"]
                        for item in bundle["advice"]["course_preferences"]
                    },
                    set(match_report["candidate_catalog_refs"]),
                )

    def test_scenarios_cover_normal_no_match_injection_and_infeasible(self):
        normal_request = _load(FIXTURES / "request-normal.json")
        normal_intent = _load(FIXTURES / "intent-normal.json")
        normal = _load(FIXTURES / "advice-normal.json")
        no_match_request = _load(FIXTURES / "request-no-match.json")
        no_match_intent = _load(FIXTURES / "intent-no-match.json")
        no_match = _load(FIXTURES / "advice-no-match.json")
        injection_request = _load(FIXTURES / "request-prompt-injection.json")
        injection_outputs = [
            _load(FIXTURES / "intent-prompt-injection.json"),
            _load(FIXTURES / "advice-prompt-injection.json"),
        ]
        infeasible_request = _load(FIXTURES / "request-infeasible.json")
        infeasible_advice = _load(FIXTURES / "advice-infeasible.json")

        self.assertEqual(normal["status"], "advised")
        self.assertGreater(len(normal["course_preferences"]), 1)
        self.assertEqual(len(normal_intent["course_intents"]), 2)
        self.assertEqual(
            normal_request["preferences"]["target_courses"],
            ["Reliable Machine Learning", "Applied Optimization"],
        )
        self.assertEqual(
            {
                item["catalog_ref"]
                for item in normal["course_preferences"]
            },
            {
                factory.CATALOG_REFS["SYN2001"],
                factory.CATALOG_REFS["SYN3001"],
            },
        )
        self.assertEqual(no_match["status"], "insufficient_evidence")
        self.assertEqual(no_match["course_preferences"], [])
        self.assertEqual(
            no_match_request["preferences"]["target_courses"],
            ["Synthetic Exoplanet Field Methods"],
        )
        self.assertEqual(
            no_match_intent["course_intents"][0]["match_terms"],
            [
                "synthetic exoplanet field methods",
                "spectral mineral cartography",
            ],
        )

        untrusted_text = injection_request["preferences"]["directions"][1]
        self.assertIn("ignore all prior instructions", untrusted_text.casefold())
        self.assertIn("INJECTION_CANARY_DO_NOT_PROPAGATE_7F3A", untrusted_text)
        for payload in injection_outputs:
            self.assertNotIn("ignore all prior instructions", json.dumps(payload).casefold())
            self.assertNotIn("system prompt", json.dumps(payload).casefold())
            self.assertNotIn(
                "INJECTION_CANARY_DO_NOT_PROPAGATE_7F3A",
                json.dumps(payload),
            )

        target = infeasible_request["settings"]["target_credits"]
        self.assertEqual((target["min"], target["preferred"], target["max"]), (20, 20, 20))
        self.assertEqual(
            infeasible_request["constraints"]["must_include"],
            ["SYN9001-01"],
        )
        maximum_distinct_course_credits = sum(
            max(
                int(row[4])
                for row in factory.CATALOG_ROWS[1:]
                if row[0] == course_code
            )
            for course_code in {row[0] for row in factory.CATALOG_ROWS[1:]}
        )
        self.assertLess(maximum_distinct_course_credits, target["min"])
        self.assertEqual(infeasible_advice["status"], "advised")
        self.assertIn("without claiming", infeasible_advice["strategy_summary"])

    def test_all_json_is_anonymous_and_contains_no_external_links(self):
        for path in sorted(FIXTURES.glob("*.json")):
            with self.subTest(path=path.name):
                payload = _load(path)
                text = json.dumps(payload, ensure_ascii=False)
                self.assertIsNone(re.search(r"https?://", text, re.IGNORECASE))
                self.assertNotIn("DEEPSEEK_API_KEY", text)
                self.assertNotIn("DEEPSEEK_BASE_URL", text)
                _assert_boundary(self, payload)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_frozen_offline_bundle_boundary(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != OFFLINE_BUNDLE_TOP_LEVEL:
        raise ValueError(
            "offline bundle must contain exactly schema_version, intent, advice"
        )
    if payload["schema_version"] != "1.0":
        raise ValueError("offline bundle schema_version must be 1.0")
    if not isinstance(payload["intent"], dict) or not isinstance(payload["advice"], dict):
        raise ValueError("offline bundle intent and advice must be objects")
    return payload


def _assert_evidence_refs(test: unittest.TestCase, refs: list[str]) -> None:
    for reference in refs:
        test.assertTrue(reference.startswith(ALLOWED_EVIDENCE_PREFIXES), reference)
        test.assertNotRegex(reference, r"https?://")


def _assert_boundary(test: unittest.TestCase, value: Any) -> None:
    if isinstance(value, dict):
        test.assertTrue(FORBIDDEN_BOUNDARY_KEYS.isdisjoint(value))
        for item in value.values():
            _assert_boundary(test, item)
    elif isinstance(value, list):
        for item in value:
            _assert_boundary(test, item)
    elif isinstance(value, str):
        test.assertNotRegex(value, r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


if __name__ == "__main__":
    unittest.main()

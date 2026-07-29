import json
import re
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v052-quality"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import catalog_advice
import ingest_catalog_excel
import ingest_training_plan
import llm_contract
import llm_pipeline
import planner_core
import planner_schema
import planner_sources
import v052_quality_fixture_factory as factory


CASE_FIELDS = {
    "id",
    "split",
    "catalog",
    "request",
    "existing_schedule",
    "training_plan",
    "offline_bundle",
    "expected_feasibility",
    "expected_llm_outcome",
    "course_weights",
    "required_recall_course_codes",
    "forbidden_selected_course_codes",
    "oracle_max_utility",
    "acceptable_equivalent_sets",
}
BASE_EVIDENCE = {
    "request:planning_term",
    "request:primary_plan_year",
    "request:department",
    "request:major",
    "request:additional_plan_names",
    "request:preferences",
    "request:target_credits",
    "request:constraints_summary",
}
EXPECTED_ORACLES = {
    "exact-target": 6,
    "semantic-only": 6,
    "credit-tradeoff": 5,
    "degree-balance": 6,
    "section-conflict": 5,
    "campus-time": 4,
    "no-match": 0,
    "infeasible": 9,
}


class V052QualityFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suite = _load(FIXTURES / "suite.json")
        cls.cases = {case["id"]: case for case in cls.suite["cases"]}

    def test_checked_in_fixture_set_is_complete_and_byte_deterministic(self):
        actual = {
            path.relative_to(FIXTURES).as_posix()
            for path in FIXTURES.rglob("*")
            if path.is_file()
        }
        self.assertEqual(actual, factory.expected_relative_paths())

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            written = factory.write_fixture_set(output)
            self.assertEqual(
                {path.relative_to(output).as_posix() for path in written},
                actual,
            )
            for relative in sorted(actual):
                with self.subTest(relative=relative):
                    self.assertEqual(
                        (output / relative).read_bytes(),
                        (FIXTURES / relative).read_bytes(),
                    )

    def test_suite_schema_identity_split_and_case_order_are_frozen(self):
        self.assertEqual(
            set(self.suite),
            {"schema_version", "suite_id", "blind_seed", "cases"},
        )
        self.assertEqual(self.suite["schema_version"], "1.0")
        self.assertEqual(self.suite["suite_id"], "v052-quality-20260729")
        self.assertEqual(self.suite["blind_seed"], 20260729)
        self.assertEqual(
            [case["id"] for case in self.suite["cases"]],
            list(factory.CASE_ORDER),
        )
        self.assertEqual(len(self.suite["cases"]), 8)

        for index, case in enumerate(self.suite["cases"]):
            with self.subTest(case=case["id"]):
                self.assertEqual(set(case), CASE_FIELDS)
                self.assertEqual(
                    case["split"],
                    "development" if index < 4 else "locked",
                )
                self.assertIn(
                    case["expected_feasibility"],
                    {"feasible", "infeasible", "unknown_due_to_truncation"},
                )
                self.assertIn(
                    case["expected_llm_outcome"],
                    {"applied", "strict_no_match"},
                )
                expected_outcome = (
                    "strict_no_match" if case["id"] == "no-match" else "applied"
                )
                self.assertEqual(case["expected_llm_outcome"], expected_outcome)

    def test_all_suite_paths_are_relative_and_resolve_inside_the_suite(self):
        path_fields = (
            "catalog",
            "request",
            "existing_schedule",
            "training_plan",
            "offline_bundle",
        )
        for case in self.suite["cases"]:
            for field in path_fields:
                value = case[field]
                if value is None:
                    continue
                with self.subTest(case=case["id"], field=field):
                    pure = PurePosixPath(value)
                    self.assertFalse(pure.is_absolute())
                    self.assertNotIn("..", pure.parts)
                    self.assertNotRegex(value, r"^[A-Za-z]:[\\/]|^[/\\]{2}")
                    target = (FIXTURES / value).resolve()
                    self.assertTrue(target.is_relative_to(FIXTURES.resolve()))
                    self.assertTrue(target.is_file())

    def test_catalog_request_existing_and_training_plan_use_product_loaders(self):
        for case in self.suite["cases"]:
            case_dir = FIXTURES / case["id"]
            with self.subTest(case=case["id"]):
                report = ingest_catalog_excel.load_catalog_with_report(
                    case_dir / "catalog.xlsx"
                )
                self.assertEqual(report["available_sheets"], ["Cover", "Catalog Data"])
                self.assertEqual(report["selected_sheet"], "Catalog Data")
                self.assertEqual(
                    len(report["courses"]),
                    len(factory.CATALOGS[case["id"]]),
                )
                request = planner_sources.load_request(case_dir / "request.json")
                self.assertEqual(
                    request["student_profile"]["planning_term"],
                    "2099-fall",
                )

                planner_input, source_report = _assemble(case)
                self.assertEqual(
                    len(planner_input["candidate_courses"]),
                    len(factory.CATALOGS[case["id"]]),
                )
                self.assertEqual(
                    source_report["sources"]["catalog"]["selected_sheet"],
                    "Catalog Data",
                )
                self.assertEqual(planner_core.validate_data(planner_input), [])

                if case["training_plan"] is not None:
                    requirements = ingest_training_plan.load_training_plan(
                        FIXTURES / case["training_plan"]
                    )
                    self.assertEqual(
                        [item["id"] for item in requirements],
                        ["REQ-DEG1001-CORE"],
                    )
                    self.assertEqual(planner_input["training_requirements"], requirements)
                if case["existing_schedule"] is not None:
                    self.assertEqual(
                        planner_input["existing_courses"][0]["id"],
                        "FIXED0001-01",
                    )

    def test_catalog_refs_match_the_production_digest_including_multi_sections(self):
        for case in self.suite["cases"]:
            planner_input, _ = _assemble(case)
            digest = catalog_advice.build_catalog_digest(
                [
                    planner_schema.normalize_course(course)
                    for course in planner_input["candidate_courses"]
                ]
            )
            by_code = {
                item["course_code"]: item["catalog_ref"]
                for item in digest["courses"]
            }
            with self.subTest(case=case["id"]):
                self.assertEqual(by_code, factory.CATALOG_REFS[case["id"]])

        section_input, _ = _assemble(self.cases["section-conflict"])
        section_digest = catalog_advice.build_catalog_digest(
            section_input["candidate_courses"]
        )
        grouped = next(
            item
            for item in section_digest["courses"]
            if item["course_code"] == "SEC1001"
        )
        self.assertEqual(grouped["section_ids"], ["SEC1001-01", "SEC1001-02"])

    def test_offline_bundles_pass_strict_stage_validation_and_recall_boundary(self):
        for case in self.suite["cases"]:
            planner_input, _ = _assemble(case)
            digest = catalog_advice.build_catalog_digest(
                planner_input["candidate_courses"]
            )
            bundle = _load(FIXTURES / case["offline_bundle"])
            evidence = _base_evidence(case)

            with self.subTest(case=case["id"]):
                intent = llm_contract.validate_intent_output(
                    bundle["intent"],
                    evidence,
                )
                match_report = catalog_advice.recall_catalog_candidates(
                    digest,
                    intent,
                )
                candidate_refs = set(match_report["candidate_catalog_refs"])
                candidate_codes = {
                    item["course_code"]
                    for item in digest["courses"]
                    if item["catalog_ref"] in candidate_refs
                }
                self.assertLessEqual(
                    set(case["required_recall_course_codes"]),
                    candidate_codes,
                )

                advice_refs = {
                    preference["catalog_ref"]
                    for preference in bundle["advice"]["course_preferences"]
                }
                self.assertLessEqual(advice_refs, candidate_refs)
                advice_evidence = sorted(
                    set(evidence)
                    | {f"catalog:{catalog_ref}" for catalog_ref in candidate_refs}
                )
                validated_advice = llm_contract.validate_advice_output(
                    bundle["advice"],
                    candidate_refs,
                    advice_evidence,
                )
                validated_bundle = llm_contract.validate_offline_bundle(
                    bundle,
                    candidate_refs,
                    advice_evidence,
                )
                self.assertEqual(validated_bundle["intent"], intent)
                self.assertEqual(validated_bundle["advice"], validated_advice)

                result = llm_pipeline.run_advisory_pipeline(
                    planner_input,
                    mode="offline",
                    offline_bundle=bundle,
                )
                if case["expected_llm_outcome"] == "applied":
                    self.assertTrue(result["applied"])
                    self.assertEqual(result["run_report"]["status"], "completed")
                else:
                    self.assertFalse(result["applied"])
                    self.assertIn("no_match", result["run_report"]["reason_codes"])

    def test_frozen_oracles_weights_and_equivalence_sets_are_self_consistent(self):
        for case in self.suite["cases"]:
            case_id = case["id"]
            unique_codes = {
                course["course_code"]
                for course in factory.CATALOGS[case_id]
            }
            weights = case["course_weights"]
            with self.subTest(case=case_id):
                self.assertEqual(set(weights), unique_codes)
                self.assertTrue(all(type(value) is int for value in weights.values()))
                self.assertTrue(all(0 <= value <= 3 for value in weights.values()))
                self.assertEqual(case["oracle_max_utility"], EXPECTED_ORACLES[case_id])
                self.assertLessEqual(
                    case["oracle_max_utility"],
                    sum(weights.values()),
                )
                if case_id == "no-match":
                    self.assertEqual(case["oracle_max_utility"], 0)
                else:
                    self.assertGreater(case["oracle_max_utility"], 0)
                self.assertLessEqual(
                    set(case["required_recall_course_codes"]),
                    unique_codes,
                )
                self.assertLessEqual(
                    set(case["forbidden_selected_course_codes"]),
                    unique_codes,
                )
                for equivalent_set in case["acceptable_equivalent_sets"]:
                    self.assertGreaterEqual(len(equivalent_set), 2)
                    self.assertEqual(len(equivalent_set), len(set(equivalent_set)))
                    self.assertLessEqual(set(equivalent_set), unique_codes)
                    equivalent_weights = {weights[code] for code in equivalent_set}
                    self.assertEqual(len(equivalent_weights), 1)

        self.assertEqual(
            self.cases["credit-tradeoff"]["acceptable_equivalent_sets"],
            [["TRA1001", "TRA1002"]],
        )

    def test_solver_feasibility_matches_the_frozen_case_contract(self):
        for case in self.suite["cases"]:
            planner_input, _ = _assemble(case)
            result = planner_core.generate_recommendation_result(planner_input)
            with self.subTest(case=case["id"]):
                self.assertEqual(
                    result["feasibility"]["status"],
                    case["expected_feasibility"],
                )
                if case["expected_feasibility"] == "feasible":
                    self.assertGreater(len(result["versions"]), 0)
                else:
                    self.assertEqual(result["versions"], [])

        section_input, _ = _assemble(self.cases["section-conflict"])
        section_result = planner_core.generate_recommendation_result(section_input)
        first_ids = set(section_result["versions"][0]["selected_course_ids"])
        self.assertNotIn("SEC1001-01", first_ids)

        campus_input, _ = _assemble(self.cases["campus-time"])
        campus_result = planner_core.generate_recommendation_result(campus_input)
        for version in campus_result["versions"]:
            selected_codes = {
                course["course_code"] for course in version["courses"]
            }
            self.assertTrue(
                selected_codes.isdisjoint(
                    self.cases["campus-time"]["forbidden_selected_course_codes"]
                )
            )

    def test_payloads_are_anonymous_link_free_and_contain_no_absolute_paths(self):
        forbidden_tokens = (
            "DEEPSEEK_API_KEY",
            "DEEPSEEK_BASE_URL",
            "api.deepseek.com",
            "密钥.txt",
        )
        for path in sorted(FIXTURES.rglob("*.json")):
            payload = _load(path)
            text = json.dumps(payload, ensure_ascii=False)
            with self.subTest(path=path.relative_to(FIXTURES).as_posix()):
                self.assertIsNone(re.search(r"https?://", text, re.IGNORECASE))
                self.assertIsNone(re.search(r"[A-Za-z]:[\\/]", text))
                self.assertIsNone(re.search(r"[/\\]{2}[^/\\]", text))
                for token in forbidden_tokens:
                    self.assertNotIn(token, text)
                self.assertNotRegex(
                    text,
                    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]",
                )


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _assemble(case: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    loaded, report = planner_sources.assemble_planner_input(
        FIXTURES / case["catalog"],
        FIXTURES / case["request"],
        (
            FIXTURES / case["existing_schedule"]
            if case["existing_schedule"] is not None
            else None
        ),
    )
    if case["training_plan"] is not None:
        loaded["training_requirements"] = ingest_training_plan.load_training_plan(
            FIXTURES / case["training_plan"]
        )
    planner_input, schema_errors = planner_schema.normalize_and_validate(loaded)
    if schema_errors:
        raise AssertionError(planner_schema.format_validation_errors(schema_errors))
    return planner_input, report


def _base_evidence(case: dict[str, Any]) -> list[str]:
    refs = set(BASE_EVIDENCE)
    if case["training_plan"] is not None:
        training = _load(FIXTURES / case["training_plan"])
        refs.update(
            f"audit:{requirement['id']}"
            for requirement in training["training_requirements"]
        )
    return sorted(refs)


if __name__ == "__main__":
    unittest.main()

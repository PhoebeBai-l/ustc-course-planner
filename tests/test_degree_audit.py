import json
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import degree_audit


class DegreeAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(
            (SKILL_ROOT / "tests/fixtures/degree-audit/audit_case.json").read_text(
                encoding="utf-8"
            )
        )

    def audit(self):
        return degree_audit.audit_degree_progress(
            self.fixture["transcript"],
            self.fixture["training_requirements"],
            self.fixture["substitution_relations"],
        )

    def test_four_outcomes_and_remaining_credits(self):
        result = self.audit()
        self.assertEqual(
            result["assessment"],
            {
                "status": "assessed",
                "training_requirements_present": True,
                "transcript_provided": True,
                "needs_confirmation_count": 2,
                "claim_ceiling": "planning_aid_not_official_graduation_audit",
            },
        )
        self.assertEqual(
            result["credit_accounting_policy"],
            "independent_requirements",
        )
        self.assertTrue(result["warnings"])
        self.assertEqual(
            {entry["requirement_id"] for entry in result["satisfied"]},
            {"REQ-DIRECT", "REQ-GROUP"},
        )
        self.assertEqual(
            {entry["requirement_id"] for entry in result["covered_by_substitution"]},
            {"REQ-SUB"},
        )
        self.assertEqual(
            {entry["requirement_id"] for entry in result["unmet"]},
            {"REQ-UNMET"},
        )
        self.assertEqual(
            {entry["requirement_id"] for entry in result["needs_confirmation"]},
            {"REQ-CONF-LOW", "REQ-CONF-NOSRC"},
        )
        self.assertEqual(result["remaining_credits"], 9)
        self.assertTrue(result["evidence"])

    def test_repeated_attempts_and_group_credits_count_once(self):
        result = self.audit()
        direct = next(
            entry for entry in result["satisfied"]
            if entry["requirement_id"] == "REQ-DIRECT"
        )
        self.assertEqual(direct["evidence"][0]["attempt_count"], 2)
        self.assertEqual(direct["evidence"][0]["ignored_attempts"], 1)

        group = next(
            entry for entry in result["satisfied"]
            if entry["requirement_id"] == "REQ-GROUP"
        )
        self.assertEqual(group["covered_credits"], 5)
        self.assertEqual(
            {item["course_code"] for item in group["evidence"]},
            {"ELEC1", "ELEC2"},
        )

    def test_low_confidence_and_sourceless_edges_never_auto_cover(self):
        result = self.audit()
        covered_ids = {
            entry["requirement_id"]
            for entry in result["covered_by_substitution"]
        }
        self.assertNotIn("REQ-CONF-LOW", covered_ids)
        self.assertNotIn("REQ-CONF-NOSRC", covered_ids)

        pending = {
            entry["requirement_id"]: entry
            for entry in result["needs_confirmation"]
        }
        low_evidence = pending["REQ-CONF-LOW"]["evidence"][0]
        missing_source_evidence = pending["REQ-CONF-NOSRC"]["evidence"][0]
        self.assertTrue(low_evidence["low_confidence"])
        self.assertTrue(missing_source_evidence["source_missing"])
        self.assertEqual(low_evidence["decision"], "needs_confirmation")
        self.assertEqual(missing_source_evidence["decision"], "needs_confirmation")

    def test_explicit_user_confirmation_can_accept_an_uncertain_edge(self):
        relations = [
            {
                "source_course_code": "CHEM101",
                "target_course_code": "CHEM201",
                "source": None,
                "confidence": "low",
                "confirmed_by_user": True,
            }
        ]
        requirements = [
            {
                "id": "REQ-CONFIRMED",
                "requirement_type": "course",
                "course_code": "CHEM101",
                "required": True,
                "required_credits": 3,
            }
        ]
        result = degree_audit.audit_degree_progress(
            self.fixture["transcript"],
            requirements,
            relations,
        )
        self.assertEqual(
            [entry["requirement_id"] for entry in result["covered_by_substitution"]],
            ["REQ-CONFIRMED"],
        )
        evidence = result["covered_by_substitution"][0]["evidence"][0]
        self.assertTrue(evidence["confirmed_by_user"])

    def test_unlisted_course_is_not_inferred_into_group(self):
        result = self.audit()
        group = next(
            entry for entry in result["satisfied"]
            if entry["requirement_id"] == "REQ-GROUP"
        )
        self.assertNotIn(
            "UNLISTED",
            {item.get("course_code") for item in group["evidence"]},
        )

    def test_missing_training_requirements_is_not_assessable(self):
        result = degree_audit.audit_degree_progress([], [], [])

        self.assertEqual(result["assessment"]["status"], "not_assessable")
        self.assertFalse(result["assessment"]["training_requirements_present"])
        self.assertTrue(result["assessment"]["transcript_provided"])
        self.assertEqual(result["assessment"]["needs_confirmation_count"], 0)
        self.assertIsNone(result["remaining_credits"])

    def test_missing_transcript_is_provisional(self):
        result = degree_audit.audit_planner_data(
            {
                "student_profile": {},
                "training_requirements": [
                    {
                        "id": "REQ-MISSING-TRANSCRIPT",
                        "requirement_type": "course",
                        "course_code": "CS101",
                        "required": True,
                        "required_credits": 4,
                    }
                ],
                "substitution_relations": [],
            }
        )

        self.assertEqual(result["assessment"]["status"], "provisional")
        self.assertTrue(result["assessment"]["training_requirements_present"])
        self.assertFalse(result["assessment"]["transcript_provided"])

    def test_explicit_empty_transcript_is_assessed(self):
        requirement = {
            "id": "REQ-EMPTY-TRANSCRIPT",
            "requirement_type": "course",
            "course_code": "CS101",
            "required": True,
            "required_credits": 4,
        }
        from_transcript_key = degree_audit.audit_planner_data(
            {
                "training_requirements": [requirement],
                "substitution_relations": [],
                "transcript": [],
            }
        )
        from_learned_key = degree_audit.audit_planner_data(
            {
                "training_requirements": [requirement],
                "substitution_relations": [],
                "learned_courses": [],
            }
        )

        self.assertEqual(from_transcript_key["assessment"]["status"], "assessed")
        self.assertTrue(from_transcript_key["assessment"]["transcript_provided"])
        self.assertEqual(from_learned_key["assessment"]["status"], "assessed")
        self.assertTrue(from_learned_key["assessment"]["transcript_provided"])

    def test_cross_requirement_reuse_is_independent_and_warned(self):
        transcript = {
            "completed_courses": [
                {
                    "course_code": "ELEC1",
                    "credits": 2,
                    "status": "passed",
                    "source": "synthetic_fixture",
                }
            ]
        }
        requirements = [
            {
                "id": "REQ-GROUP-A",
                "requirement_type": "group",
                "course_codes": ["ELEC1"],
                "required": True,
                "required_credits": 2,
            },
            {
                "id": "REQ-GROUP-B",
                "requirement_type": "credit_bucket",
                "course_codes": ["ELEC1"],
                "required": True,
                "required_credits": 2,
            },
        ]

        result = degree_audit.audit_degree_progress(transcript, requirements, [])

        self.assertEqual(result["credit_accounting_policy"], "independent_requirements")
        self.assertEqual(
            {entry["requirement_id"] for entry in result["satisfied"]},
            {"REQ-GROUP-A", "REQ-GROUP-B"},
        )
        self.assertTrue(any("跨要求复用" in warning for warning in result["warnings"]))
        self.assertEqual(result["assessment"]["status"], "assessed")


if __name__ == "__main__":
    unittest.main()

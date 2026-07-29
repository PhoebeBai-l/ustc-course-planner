import copy
import json
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_schema


class PlannerSchemaV2Tests(unittest.TestCase):
    def test_audit_assessment_contract_is_fixed(self):
        self.assertEqual(
            planner_schema.AUDIT_ASSESSMENT_FIELDS,
            (
                "status",
                "training_requirements_present",
                "transcript_provided",
                "needs_confirmation_count",
                "claim_ceiling",
            ),
        )
        self.assertEqual(
            planner_schema.AUDIT_ASSESSMENT_STATUSES,
            {"not_assessable", "provisional", "assessed"},
        )
        self.assertEqual(
            planner_schema.AUDIT_CLAIM_CEILING,
            "planning_aid_not_official_graduation_audit",
        )

    def test_v1_sample_migrates_without_mutating_input(self):
        sample_path = SKILL_ROOT / "tests/fixtures/sample_input.json"
        source = json.loads(sample_path.read_text(encoding="utf-8"))
        original = copy.deepcopy(source)

        migrated = planner_schema.normalize_v1_to_v2(source)

        self.assertEqual(source, original)
        self.assertEqual(migrated["schema_version"], "2.0")
        self.assertEqual(
            migrated["settings"]["target_credits"],
            {"min": None, "preferred": None, "max": None},
        )
        self.assertEqual(migrated["constraints"]["must_include"], [])
        self.assertEqual(migrated["constraints"]["allowed_campuses"], [])
        course = migrated["candidate_courses"][0]
        self.assertEqual(course["section_group"], course["base_course_code"])
        self.assertIn("prerequisites", course)
        self.assertIn("provenance", course)
        self.assertEqual(planner_schema.validate_v2(migrated), [])

    def test_v2_constraints_validate(self):
        source = json.loads(
            (SKILL_ROOT / "tests/fixtures/sample_input.json").read_text(encoding="utf-8")
        )
        data = planner_schema.normalize_to_v2(source)
        data["settings"]["target_credits"] = {"min": 12, "preferred": 16, "max": 20}
        data["constraints"] = {
            "must_include": ["CS101"],
            "must_exclude": ["ART101"],
            "allowed_campuses": ["east", "west"],
            "max_conflict_units": 2,
            "max_simultaneous_overlaps": 1,
            "avoid_time_windows": [{"weekday": 5, "periods": [11, 12, 13]}],
            "desired_free_days": [7],
        }
        self.assertEqual(planner_schema.validate_v2(data), [])

    def test_validation_errors_have_exact_paths(self):
        source = json.loads(
            (SKILL_ROOT / "tests/fixtures/sample_input.json").read_text(encoding="utf-8")
        )
        data = planner_schema.normalize_to_v2(source)
        data["settings"]["target_credits"] = {"min": 20, "preferred": 16, "max": 12}
        data["constraints"]["allowed_campuses"] = ["moon"]
        data["constraints"]["avoid_time_windows"] = [{"weekday": 9, "periods": []}]
        data["candidate_courses"][0]["prerequisites"] = "MATH101"

        errors = planner_schema.validate_v2(data)
        paths = {error["path"] for error in errors}

        self.assertIn("settings.target_credits", paths)
        self.assertIn("constraints.allowed_campuses", paths)
        self.assertIn("constraints.avoid_time_windows[0].weekday", paths)
        self.assertIn("constraints.avoid_time_windows[0].periods", paths)
        self.assertIn("candidate_courses[0].prerequisites", paths)

    def test_substitution_defaults_are_conservative(self):
        relation = planner_schema.normalize_substitution_relation(
            {"source_course_code": "MATH101", "target_course_code": "MATH201"}
        )
        self.assertIsNone(relation["source"])
        self.assertEqual(relation["confidence"], "low")
        self.assertFalse(relation["confirmed_by_user"])

    def test_normalizer_preserves_explicit_invalid_types_for_validation(self):
        source = json.loads(
            (SKILL_ROOT / "tests/fixtures/sample_input.json").read_text(encoding="utf-8")
        )
        source["settings"]["target_credits"] = "sixteen"
        source["constraints"] = ["not", "an", "object"]

        migrated = planner_schema.normalize_to_v2(source)
        errors = planner_schema.validate_v2(migrated)
        paths = {error["path"] for error in errors}

        self.assertEqual(migrated["settings"]["target_credits"], "sixteen")
        self.assertEqual(migrated["constraints"], ["not", "an", "object"])
        self.assertIn("settings.target_credits", paths)
        self.assertIn("constraints", paths)


if __name__ == "__main__":
    unittest.main()

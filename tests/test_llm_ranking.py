import copy
import json
import sys
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_core
import catalog_advice


def course(
    course_id,
    weekday,
    periods,
    *,
    credits=3,
    campus="west",
):
    location = "3A101" if campus == "west" else "East Campus"
    return {
        "id": course_id,
        "course_code": course_id,
        "class_code": course_id,
        "course_name": f"Course {course_id}",
        "teacher": f"Teacher {course_id}",
        "credits": credits,
        "hours": credits * 20,
        "course_type": "interest",
        "campus": campus,
        "location": location,
        "meetings": [
            {
                "weekday": weekday,
                "periods": list(periods),
                "weeks": [1, 2, 3, 4],
                "location": location,
                "campus": campus,
            }
        ],
        "source": "test_fixture",
        "confidence": "high",
    }


def planner_data(candidates, *, target=6, constraints=None):
    target_credits = (
        dict(target)
        if isinstance(target, dict)
        else {"min": target, "preferred": target, "max": target}
    )
    return {
        "student_profile": {"primary_plan": {}, "additional_plans": []},
        "existing_courses": [],
        "candidate_courses": list(candidates),
        "training_requirements": [],
        "substitution_relations": [],
        "preferences": {
            "directions": [],
            "knowledge_points": [],
            "target_courses": [],
            "preferred_teachers": [],
            "avoid": [],
        },
        "settings": {
            "allow_conflicts": True,
            "high_tech_adjacent_transfer": "ban",
            "heavy_credit_threshold": 24,
            "target_credits": target_credits,
            "solver_min_course_difference": 0,
        },
        "constraints": dict(constraints or {}),
    }


class LLMAdvisoryRankingTests(unittest.TestCase):
    def test_catalog_mapping_feeds_every_section_into_solver_ranking(self):
        systems_one = course("Z-SYS-01", 1, [1])
        systems_two = course("Z-SYS-02", 2, [1])
        for item in (systems_one, systems_two):
            item["course_code"] = "SYS1001"
            item["base_course_code"] = "SYS1001"
            item["section_group"] = "SYS1001"
            item["course_name"] = "Systems"
        data = planner_data(
            [
                course("A-BASELINE", 3, [1]),
                systems_one,
                systems_two,
            ],
            target=3,
        )
        digest = catalog_advice.build_catalog_digest(data["candidate_courses"])
        systems_entry = next(
            entry
            for entry in digest["courses"]
            if entry["group_key"] == "SYS1001"
        )
        mapped = catalog_advice.map_advice_to_sections(
            digest,
            {
                "course_preferences": [
                    {
                        "catalog_ref": systems_entry["catalog_ref"],
                        "priority": "must_consider",
                        "utility_score": 100,
                    }
                ]
            },
        )

        result = planner_core.generate_recommendation_result(
            data,
            limit=10,
            validated_advice_by_course_id=mapped["preferences_by_section_id"],
        )

        self.assertEqual(mapped["status"], "applied")
        self.assertEqual(
            set(mapped["preferences_by_section_id"]),
            {"Z-SYS-01", "Z-SYS-02"},
        )
        self.assertIn(
            result["versions"][0]["selected_course_ids"][0],
            {"Z-SYS-01", "Z-SYS-02"},
        )
        self.assertEqual(
            result["versions"][0]["ranking_breakdown"]["must_consider_count"],
            1,
        )

    def test_no_advice_is_exact_legacy_solver_fallback(self):
        data = planner_data(
            [
                course("A", 1, [1]),
                course("B", 2, [1]),
                course("C", 3, [1]),
            ]
        )

        baseline = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
        )
        explicit_none = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
            validated_advice_by_course_id=None,
        )

        self.assertEqual(explicit_none, baseline)
        self.assertEqual(
            json.dumps(explicit_none, ensure_ascii=False).encode("utf-8"),
            json.dumps(baseline, ensure_ascii=False).encode("utf-8"),
        )
        self.assertNotIn("ranking_policy", baseline["search_summary"])
        self.assertTrue(
            all("ranking_breakdown" not in version for version in baseline["versions"])
        )

    def test_verified_advice_reorders_only_feasible_schedules_deterministically(self):
        data = planner_data(
            [
                course("A", 1, [1]),
                course("B", 2, [1]),
                course("C", 3, [1]),
            ]
        )
        advice = {
            "A": {"priority": "prefer", "utility_score": 100},
            "B": {"priority": "must_consider", "utility_score": 1},
            "C": {"priority": "must_consider", "utility_score": 100},
        }
        baseline = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
        )

        first = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
            validated_advice_by_course_id=copy.deepcopy(advice),
        )
        second = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
            validated_advice_by_course_id=copy.deepcopy(advice),
        )

        self.assertEqual(first, second)
        self.assertEqual(baseline["versions"][0]["selected_course_ids"], ["A", "B"])
        self.assertEqual(first["versions"][0]["selected_course_ids"], ["B", "C"])
        self.assertEqual(first["search_summary"]["ranking_policy"], "llm_advisory_v1")
        self.assertEqual(first["versions"][0]["ranking_policy"], "llm_advisory_v1")
        self.assertEqual(
            first["versions"][0]["ranking_breakdown"]["must_consider_count"],
            2,
        )

    def test_advice_precedes_target_distance_then_distance_breaks_advice_ties(self):
        data = planner_data(
            [
                course("A", 1, [1], credits=2),
                course("B", 2, [1], credits=3),
                course("C", 3, [1], credits=3),
            ],
            target={"min": 2, "preferred": 3, "max": 3},
        )
        advice = {
            "A": {"priority": "must_consider", "utility_score": 60},
            "B": {"priority": "prefer", "utility_score": 100},
            "C": {"priority": "must_consider", "utility_score": 60},
        }

        result = planner_core.generate_recommendation_result(
            data,
            limit=10,
            validated_advice_by_course_id=advice,
        )

        self.assertEqual(
            [version["selected_course_ids"] for version in result["versions"]],
            [["C"], ["A"], ["B"]],
        )
        self.assertEqual(
            [
                version["ranking_breakdown"]["preferred_credit_distance"]
                for version in result["versions"]
            ],
            [0, 1, 0],
        )

    def test_advice_cannot_bypass_conflict_or_campus_hard_constraints(self):
        data = planner_data(
            [
                course("CONFLICT-A", 1, [1]),
                course("CONFLICT-B", 1, [1]),
                course("SAFE", 2, [1]),
                course("EAST", 3, [1], campus="east"),
            ],
            constraints={
                "allowed_campuses": ["west"],
                "max_conflict_units": 0,
                "max_simultaneous_overlaps": 0,
            },
        )
        advice = {
            "CONFLICT-A": {"priority": "must_consider", "utility_score": 100},
            "CONFLICT-B": {"priority": "must_consider", "utility_score": 100},
            "EAST": {"priority": "must_consider", "utility_score": 100},
        }

        result = planner_core.generate_recommendation_result(
            data,
            limit=10,
            validated_advice_by_course_id=advice,
        )

        self.assertTrue(result["versions"])
        for version in result["versions"]:
            selected = set(version["selected_course_ids"])
            self.assertNotIn("EAST", selected)
            self.assertFalse({"CONFLICT-A", "CONFLICT-B"}.issubset(selected))
            self.assertEqual(version["conflict_units"], 0)
            self.assertEqual(version["campus_hard_violations"], [])

    def test_advisory_ranking_preserves_score_and_objective_semantics(self):
        data = planner_data(
            [
                course("A", 1, [1]),
                course("B", 2, [1]),
                course("C", 3, [1]),
                course("D", 4, [1]),
            ]
        )
        baseline = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
        )
        advised = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
            validated_advice_by_course_id={
                "D": {"priority": "must_consider", "utility_score": 100},
            },
        )

        baseline_scores = {
            tuple(version["selected_course_ids"]): (
                version["score"],
                version["solver_objective_score"],
            )
            for version in baseline["versions"]
        }
        advised_scores = {
            tuple(version["selected_course_ids"]): (
                version["score"],
                version["solver_objective_score"],
            )
            for version in advised["versions"]
        }
        self.assertEqual(advised_scores, baseline_scores)
        for version in advised["versions"]:
            breakdown = version["ranking_breakdown"]
            self.assertEqual(
                breakdown["deterministic_soft_metrics"]["score"],
                version["score"],
            )
            self.assertEqual(
                breakdown["preferred_credit_distance"],
                version["target_credit_deviation"],
            )

    def test_invalid_or_raw_unverified_mapping_is_ignored_atomically(self):
        data = planner_data(
            [
                course("A", 1, [1]),
                course("B", 2, [1]),
                course("C", 3, [1]),
            ]
        )
        baseline = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=10,
        )
        partly_invalid = {
            "A": {"priority": "must_consider", "utility_score": 100},
            "B": {"priority": ["invented"], "utility_score": 100},
        }
        raw_unverified_advice = {
            "schema_version": "1.0",
            "status": "advised",
            "course_preferences": [],
        }

        for advice in (partly_invalid, raw_unverified_advice):
            with self.subTest(advice=advice):
                result = planner_core.generate_recommendation_result(
                    copy.deepcopy(data),
                    limit=10,
                    validated_advice_by_course_id=advice,
                )
                self.assertEqual(result, baseline)


if __name__ == "__main__":
    unittest.main()

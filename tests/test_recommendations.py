import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_core


def json_clone(value):
    import json

    return json.loads(json.dumps(value))


class RecommendationTests(unittest.TestCase):
    def test_legacy_result_includes_top_level_feasibility(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))

        result = planner_core.generate_recommendation_result(data, limit=5)

        self.assertEqual(result["feasibility"]["status"], "feasible")
        self.assertEqual(result["feasibility"]["reason_codes"], [])
        self.assertEqual(result["feasibility"]["relaxation_suggestions"], [])

    def test_recommendations_include_multiple_ranked_versions(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        versions = planner_core.generate_recommendations(data, limit=5)
        self.assertGreaterEqual(len(versions), 2)
        self.assertEqual(versions, sorted(versions, key=lambda item: item["score"], reverse=True))

    def test_high_tech_adjacent_transfer_is_hard_banned(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        versions = planner_core.generate_recommendations(data, limit=20)
        for version in versions:
            self.assertFalse(
                any(
                    warning["type"] == "high_tech_adjacent_transfer"
                    for warning in version.get("campus_hard_violations", [])
                )
            )
            self.assertNotIn("HT-AI-01", {course["id"] for course in version["courses"]})

    def test_high_tech_ban_uses_course_campus_when_meeting_campus_missing(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        for course in data["candidate_courses"]:
            if course["id"] == "HT-AI-01":
                for meeting in course["meetings"]:
                    meeting.pop("campus", None)
        versions = planner_core.generate_recommendations(data, limit=20)
        for version in versions:
            self.assertNotIn("HT-AI-01", {course["id"] for course in version["courses"]})

    def test_remote_campus_adjacent_transfer_is_hard_banned(self):
        data = {
            "student_profile": {"primary_plan": {}, "additional_plans": []},
            "existing_courses": [
                {
                    "id": "MAIN-01",
                    "course_code": "MAIN1001",
                    "class_code": "01",
                    "course_name": "本部课程",
                    "teacher": "甲老师",
                    "credits": 2,
                    "hours": 40,
                    "course_type": "required",
                    "campus": "west",
                    "location": "3A101",
                    "meetings": [
                        {"weekday": 2, "periods": [3, 4], "weeks": [1, 2, 3], "location": "3A101", "campus": "west"}
                    ],
                    "source": "manual_import",
                    "confidence": "high",
                }
            ],
            "candidate_courses": [
                {
                    "id": "REMOTE-01",
                    "course_code": "FIN9001",
                    "class_code": "01",
                    "course_name": "远端金融专题",
                    "teacher": "乙老师",
                    "credits": 2,
                    "hours": 40,
                    "course_type": "interest",
                    "campus": "unknown",
                    "location": "国金院报告厅",
                    "meetings": [
                        {"weekday": 2, "periods": [5, 6], "weeks": [1, 2, 3], "location": "国金院报告厅"}
                    ],
                    "source": "catalog",
                    "confidence": "high",
                }
            ],
            "training_requirements": [],
            "substitution_relations": [],
            "preferences": {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
            "settings": {"allow_conflicts": True, "high_tech_adjacent_transfer": "ban", "heavy_credit_threshold": 24},
        }

        versions = planner_core.generate_recommendations(data, limit=20)

        self.assertEqual(versions, [])

    def test_existing_existing_conflicts_are_not_charged_to_candidates(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        baseline_conflict = json_clone(data["existing_courses"][0])
        baseline_conflict["id"] = "BASELINE-CONFLICT"
        baseline_conflict["course_name"] = "已有课内部冲突"
        baseline_conflict["credits"] = 0
        baseline_conflict["hours"] = 0
        data["existing_courses"].append(baseline_conflict)

        clean_data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        with_baseline = planner_core.generate_recommendations(data, limit=1)[0]
        without_baseline = planner_core.generate_recommendations(clean_data, limit=1)[0]
        self.assertEqual(with_baseline["score"], without_baseline["score"])

    def test_full_courses_do_not_emit_capacity_risk(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        versions = planner_core.generate_recommendations(data, limit=20)
        self.assertTrue(any(course.get("selected") == course.get("capacity") for version in versions for course in version["courses"]))
        self.assertFalse(any("capacity_risks" in version for version in versions))
        self.assertFalse(
            any(
                reason["type"] == "capacity"
                for version in versions
                for reason in version["explanations"]
            )
        )

    def test_campus_warnings_are_emitted_for_cross_non_high_tech_transitions(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        versions = planner_core.generate_recommendations(data, limit=20)
        self.assertTrue(any(version["campus_warnings"] for version in versions))

    def test_explanations_cover_required_reason_types(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        versions = planner_core.generate_recommendations(data, limit=10)
        reason_types = {
            reason["type"]
            for version in versions
            for reason in version["explanations"]
        }
        self.assertTrue({"training_plan", "interest"}.issubset(reason_types))
        self.assertNotIn("capacity", reason_types)

    def test_course_quality_signals_affect_ranking_as_soft_evidence(self):
        base_candidate = {
            "class_code": "01",
            "teacher": "测试老师",
            "credits": 2,
            "hours": 40,
            "course_type": "interest",
            "capacity": 80,
            "selected": 20,
            "campus": "west",
            "location": "3A101",
            "meetings": [
                {"weekday": 7, "periods": [3, 4], "weeks": [1, 2, 3], "location": "3A101", "campus": "west"}
            ],
            "source": "catalog",
            "confidence": "high",
        }
        weak = {**base_candidate, "id": "WEAK-01", "course_code": "TEST101", "course_name": "交叉专题甲"}
        strong = {**base_candidate, "id": "STRONG-01", "course_code": "TEST102", "course_name": "交叉专题乙"}
        data = {
            "student_profile": {"primary_plan": {}, "additional_plans": []},
            "existing_courses": [],
            "candidate_courses": [weak, strong],
            "training_requirements": [],
            "substitution_relations": [],
            "preferences": {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
            "settings": {"allow_conflicts": True, "high_tech_adjacent_transfer": "ban", "heavy_credit_threshold": 24},
            "course_quality_signals": [
                {"candidate_id": "WEAK-01", "rating": 4.8, "review_count": 8, "workload": "很多", "learning_value": "较小", "confidence": "high"},
                {"candidate_id": "STRONG-01", "rating": 9.4, "review_count": 10, "workload": "中等", "learning_value": "较大", "confidence": "high"},
            ],
        }

        versions = planner_core.generate_recommendations(data, limit=2)

        self.assertEqual(versions[0]["courses"][0]["id"], "STRONG-01")
        self.assertTrue(any(reason["type"] == "course_quality" for reason in versions[0]["explanations"]))


if __name__ == "__main__":
    unittest.main()

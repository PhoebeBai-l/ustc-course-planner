import copy
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import planner_core
import schedule_solver


def course(
    course_id,
    weekday,
    periods,
    *,
    credits=3,
    campus="west",
    section_group=None,
    base_course_code=None,
):
    item = {
        "id": course_id,
        "course_code": course_id,
        "class_code": course_id,
        "course_name": f"课程 {course_id}",
        "teacher": f"教师 {course_id}",
        "credits": credits,
        "hours": credits * 20,
        "course_type": "interest",
        "campus": campus,
        "location": "3A101" if campus == "west" else "东区教学楼",
        "meetings": [
            {
                "weekday": weekday,
                "periods": list(periods),
                "weeks": [1, 2, 3, 4],
                "location": "3A101" if campus == "west" else "东区教学楼",
                "campus": campus,
            }
        ],
        "source": "test_fixture",
        "confidence": "high",
    }
    if section_group is not None:
        item["section_group"] = section_group
    if base_course_code is not None:
        item["base_course_code"] = base_course_code
    return item


def planner_data(candidates, target, *, existing=None, constraints=None, settings=None):
    merged_settings = {
        "allow_conflicts": True,
        "high_tech_adjacent_transfer": "ban",
        "heavy_credit_threshold": 24,
        "target_credits": target,
    }
    if settings:
        merged_settings.update(settings)
    return {
        "student_profile": {"primary_plan": {}, "additional_plans": []},
        "existing_courses": list(existing or []),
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
        "settings": merged_settings,
        "constraints": dict(constraints or {}),
    }


class ScheduleSolverTests(unittest.TestCase):
    def test_target_credit_total_includes_existing_and_selected_courses(self):
        fixed = course("FIXED", 1, [1], credits=2)
        added = course("ADDED", 2, [1], credits=3)
        data = planner_data(
            [added],
            {"min": 5, "preferred": 5, "max": 5},
            existing=[fixed],
        )

        result = planner_core.generate_recommendation_result(data)

        self.assertEqual(result["feasibility"]["status"], "feasible")
        self.assertEqual(len(result["versions"]), 1)
        version = result["versions"][0]
        self.assertEqual(version["total_credits"], 5)
        self.assertEqual(version["selected_course_ids"], ["ADDED"])
        self.assertTrue(
            version["constraints_summary"]["total_credits_include_existing_courses"]
        )
        self.assertIn(
            "已有课程加本轮新增课程",
            next(
                item["message"]
                for item in version["explanations"]
                if item["type"] == "target_credits"
            ),
        )

    def test_existing_credits_above_final_total_max_is_explicitly_infeasible(self):
        fixed = course("FIXED", 1, [1], credits=2)
        data = planner_data(
            [],
            {"min": 1, "preferred": 1, "max": 1},
            existing=[fixed],
        )

        result = planner_core.generate_recommendation_result(data)

        self.assertEqual(result["versions"], [])
        self.assertEqual(result["feasibility"]["status"], "infeasible")
        self.assertIn(
            (
                "existing course credits already exceed final-term "
                "target_credits.max; target totals include existing_courses"
            ),
            result["search_summary"]["validation_errors"],
        )
        self.assertTrue(
            result["constraints_summary"]["total_credits_include_existing_courses"]
        )

    def test_generates_three_diverse_complete_credit_compliant_schedules(self):
        candidates = [
            course("A", 1, [1]),
            course("B", 1, [3]),
            course("C", 2, [1]),
            course("D", 2, [3]),
            course("E", 3, [1]),
            course("F", 3, [3]),
            course("G", 4, [1]),
        ]
        data = planner_data(
            candidates,
            {"min": 9, "preferred": 9, "max": 9},
            constraints={"allowed_campuses": []},
        )

        result = planner_core.generate_recommendation_result(data, limit=5, beam_width=256)

        self.assertGreaterEqual(len(result["versions"]), 3)
        self.assertEqual(
            result["feasibility"],
            {
                "status": "feasible",
                "reason_codes": [],
                "relaxation_suggestions": [],
            },
        )
        for version in result["versions"]:
            self.assertEqual(version["total_credits"], 9)
            self.assertEqual(len(version["selected_course_ids"]), 3)
            self.assertTrue(version["constraints_summary"]["satisfied"]["target_credits"])
            self.assertIn("optimality", version)
            self.assertIn("truncation", version)
        selected_sets = [set(version["selected_course_ids"]) for version in result["versions"][:3]]
        for left_index, left in enumerate(selected_sets):
            for right in selected_sets[left_index + 1 :]:
                self.assertGreaterEqual(len(left ^ right), 2)

    def test_v2_default_null_target_keeps_legacy_behavior(self):
        data = planner_core.load_data(str(SKILL_ROOT / "tests/fixtures/sample_input.json"))
        data["settings"]["target_credits"] = {
            "min": None,
            "preferred": None,
            "max": None,
        }
        data["constraints"] = {
            "must_include": [],
            "must_exclude": [],
            "allowed_campuses": [],
            "max_conflict_units": None,
            "max_simultaneous_overlaps": None,
            "avoid_time_windows": [],
            "desired_free_days": [],
        }

        result = planner_core.generate_recommendation_result(data, limit=5)

        self.assertGreaterEqual(len(result["versions"]), 2)
        self.assertTrue(result["search_summary"]["compatibility_mode"])
        self.assertEqual(result["feasibility"]["status"], "feasible")

    def test_must_include_exclude_and_same_course_sections_are_hard_constraints(self):
        candidates = [
            course("A-01", 1, [1], section_group="A", base_course_code="A"),
            course("A-02", 1, [3], section_group="A", base_course_code="A"),
            course("B", 2, [1]),
            course("C", 3, [1]),
            course("D", 4, [1]),
        ]
        data = planner_data(
            candidates,
            {"min": 6, "preferred": 6, "max": 6},
            constraints={"must_include": ["A"], "must_exclude": ["D"]},
        )

        versions = planner_core.generate_recommendations(data, limit=10)

        self.assertGreaterEqual(len(versions), 2)
        for version in versions:
            selected = set(version["selected_course_ids"])
            self.assertEqual(len(selected & {"A-01", "A-02"}), 1)
            self.assertNotIn("D", selected)

    def test_conflict_unit_and_simultaneous_overlap_limits_prune_combinations(self):
        candidates = [
            course("A", 1, [1]),
            course("B", 1, [1]),
            course("C", 2, [1]),
            course("D", 3, [1]),
        ]
        data = planner_data(
            candidates,
            {"min": 6, "preferred": 6, "max": 6},
            constraints={"max_conflict_units": 0, "max_simultaneous_overlaps": 0},
        )

        versions = planner_core.generate_recommendations(data, limit=10)

        self.assertTrue(versions)
        for version in versions:
            self.assertEqual(version["conflict_units"], 0)
            self.assertEqual(version["max_simultaneous_overlaps"], 0)
            self.assertFalse({"A", "B"}.issubset(version["selected_course_ids"]))

    def test_allowed_campus_and_remote_adjacent_transfer_are_hard_bans(self):
        existing = [course("FIXED", 1, [3, 4], credits=2, campus="west")]
        candidates = [
            course("HT", 1, [5, 6], credits=2, campus="high_tech"),
            course("EAST", 2, [1, 2], credits=2, campus="east"),
            course("WEST-1", 3, [1, 2], credits=2, campus="west"),
            course("WEST-2", 4, [1, 2], credits=2, campus="west"),
        ]
        data = planner_data(
            candidates,
            {"min": 6, "preferred": 6, "max": 6},
            existing=existing,
            constraints={"allowed_campuses": ["west"]},
        )

        versions = planner_core.generate_recommendations(data, limit=10)

        self.assertEqual(len(versions), 1)
        self.assertEqual(set(versions[0]["selected_course_ids"]), {"WEST-1", "WEST-2"})
        self.assertEqual(versions[0]["campus_hard_violations"], [])

    def test_avoid_windows_are_hard_and_desired_free_days_are_advisory(self):
        candidates = [
            course("FRIDAY", 5, [1, 2]),
            course("MONDAY", 1, [1, 2]),
            course("TUESDAY", 2, [1, 2]),
        ]
        data = planner_data(
            candidates,
            {"min": 6, "preferred": 6, "max": 6},
            constraints={
                "avoid_time_windows": [{"weekday": 5, "periods": [1, 2]}],
                "desired_free_days": [7],
            },
        )

        versions = planner_core.generate_recommendations(data, limit=5)

        self.assertEqual(len(versions), 1)
        self.assertEqual(set(versions[0]["selected_course_ids"]), {"MONDAY", "TUESDAY"})
        self.assertEqual(
            versions[0]["constraints_summary"]["satisfied"]["desired_free_days"],
            [7],
        )
        self.assertTrue(
            any(reason["type"] == "desired_free_days" for reason in versions[0]["explanations"])
        )

    def test_medium_candidate_search_is_deterministic_and_discloses_truncation(self):
        candidates = [
            course(
                f"C{index:02d}",
                (index % 7) + 1,
                [((index // 7) % 4) * 2 + 1],
                credits=1,
            )
            for index in range(26)
        ]
        data = planner_data(
            candidates,
            {"min": 10, "preferred": 10, "max": 10},
            settings={"solver_candidate_limit": 20, "solver_beam_width": 64},
        )

        first = planner_core.generate_recommendation_result(copy.deepcopy(data), limit=5)
        second = planner_core.generate_recommendation_result(copy.deepcopy(data), limit=5)

        self.assertEqual(first, second)
        self.assertEqual(len(first["versions"]), 5)
        self.assertTrue(first["search_summary"]["candidate_truncated"])
        self.assertTrue(first["search_summary"]["beam_truncated"])
        self.assertFalse(first["search_summary"]["optimality_guaranteed"])
        self.assertTrue(all(version["total_credits"] == 10 for version in first["versions"]))

    def test_candidate_credit_shortfall_is_definitively_infeasible(self):
        data = planner_data(
            [course("ONLY", 1, [1], credits=3)],
            {"min": 6, "preferred": 6, "max": 6},
        )

        result = planner_core.generate_recommendation_result(data)

        self.assertEqual(result["versions"], [])
        self.assertFalse(result["search_summary"]["search_truncated"])
        self.assertEqual(result["feasibility"]["status"], "infeasible")
        self.assertIn(
            "target_credits_unreachable",
            result["feasibility"]["reason_codes"],
        )
        self.assertEqual(
            result["feasibility"]["relaxation_suggestions"][0]["constraint"],
            "settings.target_credits",
        )

    def test_truncated_empty_search_is_unknown_not_infeasible(self):
        data = planner_data(
            [
                course("A", 1, [1], credits=3),
                course("B", 2, [1], credits=3),
            ],
            {"min": 6, "preferred": 6, "max": 6},
            settings={"solver_candidate_limit": 1, "solver_beam_width": 16},
        )

        result = planner_core.generate_recommendation_result(data)

        self.assertEqual(result["versions"], [])
        self.assertTrue(result["search_summary"]["search_truncated"])
        self.assertEqual(
            result["feasibility"]["status"],
            "unknown_due_to_truncation",
        )
        self.assertEqual(
            result["feasibility"]["reason_codes"][0],
            "search_truncated_before_feasibility_proven",
        )
        self.assertTrue(
            any(
                suggestion["constraint"] == "settings.solver_candidate_limit"
                for suggestion in result["feasibility"]["relaxation_suggestions"]
            )
        )

    def test_must_include_exclude_conflict_is_reported_in_stable_order(self):
        data = planner_data(
            [course("A", 1, [1])],
            {"min": 3, "preferred": 3, "max": 3},
            constraints={"must_include": ["A"], "must_exclude": ["A"]},
        )

        result = planner_core.generate_recommendation_result(data)

        self.assertEqual(result["feasibility"]["status"], "infeasible")
        self.assertFalse(result["search_summary"]["search_truncated"])
        self.assertEqual(
            result["feasibility"]["reason_codes"][0],
            "must_include_exclude_conflict",
        )
        self.assertEqual(
            result["feasibility"]["relaxation_suggestions"][0]["constraint"],
            "constraints.must_include / constraints.must_exclude",
        )

    def test_filter_and_pruning_reason_codes_follow_declared_order(self):
        candidates = [
            course("EAST", 3, [1], campus="east"),
            course("FRIDAY", 5, [1], campus="west"),
            course("A-01", 1, [1], section_group="A", base_course_code="A"),
            course("A-02", 1, [3], section_group="A", base_course_code="A"),
            course("C", 2, [1]),
            course("D", 2, [1]),
        ]
        data = planner_data(
            candidates,
            {"min": 9, "preferred": 9, "max": 9},
            constraints={
                "allowed_campuses": ["west"],
                "avoid_time_windows": [{"weekday": 5, "periods": [1]}],
                "max_conflict_units": 0,
                "max_simultaneous_overlaps": 0,
            },
        )

        first = planner_core.generate_recommendation_result(copy.deepcopy(data))
        second = planner_core.generate_recommendation_result(copy.deepcopy(data))

        expected = [
            "allowed_campuses_filtered_candidates",
            "avoid_time_windows_filtered_candidates",
            "conflict_limit_pruned_combinations",
            "same_course_section_exclusion",
            "target_credits_unreachable",
        ]
        self.assertEqual(first, second)
        self.assertEqual(first["feasibility"]["status"], "infeasible")
        self.assertEqual(first["feasibility"]["reason_codes"], expected)
        order_indexes = [
            schedule_solver.REASON_CODE_ORDER.index(code) for code in expected
        ]
        self.assertEqual(order_indexes, sorted(order_indexes))
        declared_paths = {
            "constraints.allowed_campuses",
            "constraints.avoid_time_windows",
            "constraints.max_conflict_units",
            "constraints.max_simultaneous_overlaps",
            "settings.target_credits",
        }
        self.assertTrue(
            all(
                suggestion["constraint"] in declared_paths
                for suggestion in first["feasibility"]["relaxation_suggestions"]
            )
        )

    def test_cli_writes_legal_infeasible_result_with_zero_exit(self):
        data = planner_data(
            [course("ONLY", 1, [1], credits=3)],
            {"min": 6, "preferred": 6, "max": 6},
        )
        script = SKILL_ROOT / "scripts" / "plan_recommendations.py"
        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "input.json"
            output_path = Path(temporary_directory) / "recommendations.json"
            input_path.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )

            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(script),
                    str(input_path),
                    "--output",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["versions"], [])
            self.assertEqual(payload["feasibility"]["status"], "infeasible")

    def test_cli_keeps_schema_errors_nonzero(self):
        data = planner_data(
            [course("A", 1, [1])],
            {"min": 6, "preferred": 3, "max": 2},
        )
        script = SKILL_ROOT / "scripts" / "plan_recommendations.py"
        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = Path(temporary_directory) / "invalid.json"
            output_path = Path(temporary_directory) / "recommendations.json"
            input_path.write_text(
                json.dumps(data, ensure_ascii=False),
                encoding="utf-8",
            )

            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(script),
                    str(input_path),
                    "--output",
                    str(output_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )

            self.assertNotEqual(completed.returncode, 0)
            self.assertFalse(output_path.exists())


class ScheduleSolverPerformanceTests(unittest.TestCase):
    def test_1000_candidate_search_is_deterministic_under_ten_seconds(self):
        candidates = [
            course(
                f"PERF-{index:04d}",
                (index % 7) + 1,
                [((index // 7) % 13) + 1],
                credits=1,
            )
            for index in range(1000)
        ]
        data = planner_data(
            candidates,
            {"min": 10, "preferred": 10, "max": 10},
            settings={
                "solver_candidate_limit": 64,
                "solver_beam_width": 64,
            },
        )

        first_started = time.perf_counter()
        first = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=5,
        )
        first_duration = time.perf_counter() - first_started
        second_started = time.perf_counter()
        second = planner_core.generate_recommendation_result(
            copy.deepcopy(data),
            limit=5,
        )
        second_duration = time.perf_counter() - second_started

        self.assertEqual(first, second)
        self.assertEqual(first["feasibility"]["status"], "feasible")
        self.assertTrue(first["search_summary"]["candidate_truncated"])
        self.assertLess(first_duration, 10)
        self.assertLess(second_duration, 10)


if __name__ == "__main__":
    unittest.main()

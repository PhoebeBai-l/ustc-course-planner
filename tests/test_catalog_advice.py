import copy
import hashlib
import sys
import time
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import catalog_advice


def section(
    section_id,
    course_code,
    course_name,
    *,
    section_group=None,
    base_course_code=None,
    teacher="",
    campus="west",
    tags=None,
    credits=3,
    course_type="elective",
):
    item = {
        "id": section_id,
        "course_code": course_code,
        "course_name": course_name,
        "teacher": teacher,
        "campus": campus,
        "semantic_tags": list(tags or []),
        "credits": credits,
        "course_type": course_type,
    }
    if section_group is not None:
        item["section_group"] = section_group
    if base_course_code is not None:
        item["base_course_code"] = base_course_code
    return item


class CatalogDigestTests(unittest.TestCase):
    def test_group_precedence_ref_formula_and_order_are_stable(self):
        courses = [
            section(
                "SYS-02",
                "SYS1001",
                "Advanced Systems",
                section_group="Group-One",
                base_course_code="IGNORED-B",
                teacher="Bob",
                campus="east",
                tags=["distributed", "systems"],
            ),
            section(
                "SYS-01",
                "SYS1001",
                "Advanced Systems",
                section_group="Group-One",
                base_course_code="IGNORED-A",
                teacher="Alice",
                campus="west",
                tags=["systems", "reliable"],
            ),
            section(
                "BASE-01",
                "BASE1001",
                "Base Group Course",
                base_course_code="BASE1001",
            ),
            section("NAME-01", "", "Name Only Course"),
        ]

        first = catalog_advice.build_catalog_digest(copy.deepcopy(courses))
        second = catalog_advice.build_catalog_digest(list(reversed(copy.deepcopy(courses))))

        self.assertEqual(first, second)
        self.assertEqual(first["course_count"], 3)
        self.assertEqual(first["section_count"], 4)
        self.assertEqual(
            [entry["catalog_ref"] for entry in first["courses"]],
            sorted(entry["catalog_ref"] for entry in first["courses"]),
        )

        grouped = next(
            entry for entry in first["courses"] if entry["group_key"] == "Group-One"
        )
        expected_ref = "CAT-" + hashlib.sha256(
            b"Group-One|advanced systems"
        ).hexdigest()[:12]
        self.assertEqual(grouped["catalog_ref"], expected_ref)
        self.assertEqual(grouped["group_kind"], "section_group")
        self.assertEqual(grouped["course_code"], "SYS1001")
        self.assertEqual(grouped["course_name"], "Advanced Systems")
        self.assertEqual(grouped["credits"], 3)
        self.assertEqual(grouped["course_type"], "elective")
        self.assertEqual(grouped["teachers"], ["Alice", "Bob"])
        self.assertEqual(grouped["campuses"], ["east", "west"])
        self.assertEqual(
            grouped["semantic_tags"], ["distributed", "reliable", "systems"]
        )
        self.assertEqual(grouped["section_ids"], ["SYS-01", "SYS-02"])

        by_id = {entry["section_ids"][0]: entry for entry in first["courses"]}
        self.assertEqual(by_id["BASE-01"]["group_kind"], "base_course_code")
        self.assertEqual(by_id["BASE-01"]["group_key"], "BASE1001")
        self.assertEqual(by_id["NAME-01"]["group_kind"], "normalized_course_name")
        self.assertEqual(by_id["NAME-01"]["group_key"], "name only course")

    def test_same_selected_group_key_combines_sections_across_fallback_sources(self):
        digest = catalog_advice.build_catalog_digest(
            [
                section(
                    "MIX-01",
                    "MIX1001",
                    "Mixed Identity",
                    section_group="MIX1001",
                ),
                section(
                    "MIX-02",
                    "MIX1001",
                    "Mixed Identity",
                    base_course_code="MIX1001",
                ),
            ]
        )

        self.assertEqual(digest["course_count"], 1)
        self.assertEqual(digest["courses"][0]["section_ids"], ["MIX-01", "MIX-02"])
        self.assertEqual(digest["courses"][0]["group_kind"], "section_group")


class CatalogRecallTests(unittest.TestCase):
    def setUp(self):
        self.digest = catalog_advice.build_catalog_digest(
            [
                section("ALG-01", "CS1001", "Algorithms"),
                section("ML-01", "ML2001", "Machine Learning"),
                section("SYS-01", "SYS3001", "Applied Intelligent Systems"),
                section(
                    "ROB-01",
                    "ROB4001",
                    "Autonomous Platforms",
                    tags=["robotics"],
                ),
                section("BAY-01", "STAT5001", "Bayesian Inference Methods"),
                section("DM-01", "DM6001", "Data Mining I"),
                section("DM-02", "DM6002", "Data Mining II"),
            ]
        )

    def _report_for(self, intent_id, terms):
        report = catalog_advice.recall_catalog_candidates(
            self.digest,
            [{"intent_id": intent_id, "goal": "", "match_terms": terms}],
        )
        return report["intents"][0]

    def test_exact_code_and_exact_name_diagnostics(self):
        by_code = self._report_for("code", ["cs1001"])
        by_name = self._report_for("name", ["Algorithms"])

        self.assertEqual(by_code["diagnostic"], "exact_course_code")
        self.assertEqual(
            by_code["candidates"][0]["match_category"], "exact_course_code"
        )
        self.assertEqual(by_name["diagnostic"], "exact_course_name")

    def test_substring_token_tag_and_overlap_diagnostics(self):
        substring = self._report_for("substring", ["machine"])
        complete_tokens = self._report_for(
            "tokens", ["systems applied intelligent"]
        )
        semantic_tag = self._report_for("tag", ["robotics"])
        overlap = self._report_for("overlap", ["bayesian causal"])

        self.assertEqual(substring["diagnostic"], "name_substring")
        self.assertEqual(
            complete_tokens["diagnostic"], "complete_token_coverage"
        )
        self.assertEqual(semantic_tag["diagnostic"], "semantic_tag")
        self.assertEqual(overlap["diagnostic"], "token_overlap")
        self.assertEqual(overlap["candidates"][0]["coverage"], 0.5)

    def test_no_match_and_ambiguous_are_explicit_and_do_not_guess(self):
        no_match = self._report_for("missing", ["quantum pottery"])
        ambiguous = self._report_for("ambiguous", ["data mining"])

        self.assertEqual(no_match["status"], "no_match")
        self.assertEqual(no_match["diagnostic"], "no_match")
        self.assertEqual(no_match["reason"], "no_catalog_match")
        self.assertEqual(no_match["candidates"], [])
        self.assertEqual(ambiguous["status"], "ambiguous")
        self.assertEqual(ambiguous["diagnostic"], "ambiguous")
        self.assertEqual(ambiguous["best_match_category"], "name_substring")
        self.assertEqual(len(ambiguous["candidates"]), 2)

    def test_per_intent_and_global_limits_follow_stable_match_order(self):
        many_courses = [
            section(
                f"TAG-{index:02d}",
                f"TAG{index:04d}",
                f"Unrelated Course {index:02d}",
                tags=["shared"],
            )
            for index in range(50)
        ]
        digest = catalog_advice.build_catalog_digest(many_courses)
        one_intent = catalog_advice.recall_catalog_candidates(
            digest,
            [{"intent_id": "shared", "goal": "", "match_terms": ["shared"]}],
        )

        candidates = one_intent["intents"][0]["candidates"]
        self.assertEqual(len(candidates), 8)
        self.assertEqual(
            [candidate["catalog_ref"] for candidate in candidates],
            sorted(candidate["catalog_ref"] for candidate in candidates),
        )

        intents = [
            {
                "intent_id": f"intent-{index:02d}",
                "goal": "",
                "match_terms": [f"TAG{index:04d}"],
            }
            for index in range(50)
        ]
        first = catalog_advice.recall_catalog_candidates(digest, intents)
        second = catalog_advice.recall_catalog_candidates(
            copy.deepcopy(digest), copy.deepcopy(intents)
        )
        self.assertEqual(first, second)
        self.assertEqual(len(first["candidate_catalog_refs"]), 40)
        self.assertEqual(
            first["candidate_catalog_refs"],
            sorted(first["candidate_catalog_refs"]),
        )

    def test_sort_uses_category_then_coverage_without_course_value_score(self):
        digest = catalog_advice.build_catalog_digest(
            [
                section("EXACT", "EX1001", "Unrelated"),
                section("HIGH", "TOK1001", "Bayesian Inference"),
                section("LOW", "TOK1002", "Bayesian Models"),
            ]
        )
        report = catalog_advice.recall_catalog_candidates(
            digest,
            [
                {
                    "intent_id": "ordered",
                    "goal": "",
                    "match_terms": ["EX1001", "bayesian inference causal"],
                }
            ],
        )

        candidates = report["intents"][0]["candidates"]
        self.assertEqual(
            [candidate["match_category"] for candidate in candidates],
            ["exact_course_code", "token_overlap", "token_overlap"],
        )
        self.assertGreater(candidates[1]["coverage"], candidates[2]["coverage"])
        self.assertTrue(all("score" not in candidate for candidate in candidates))


class AdviceMappingTests(unittest.TestCase):
    def setUp(self):
        self.digest = catalog_advice.build_catalog_digest(
            [
                section(
                    "SYS-01",
                    "SYS1001",
                    "Advanced Systems",
                    section_group="SYS1001",
                ),
                section(
                    "SYS-02",
                    "SYS1001",
                    "Advanced Systems",
                    section_group="SYS1001",
                ),
                section("ML-01", "ML2001", "Machine Learning"),
            ]
        )

    def test_valid_base_advice_maps_to_every_section_in_group(self):
        systems = next(
            entry
            for entry in self.digest["courses"]
            if entry["course_code"] == "SYS1001"
        )
        preference = {
            "catalog_ref": systems["catalog_ref"],
            "priority": "must_consider",
            "utility_score": 92,
            "confidence": "high",
            "reasons": [],
        }

        mapped = catalog_advice.map_advice_to_sections(
            self.digest, {"course_preferences": [preference]}
        )

        self.assertEqual(mapped["status"], "applied")
        self.assertEqual(mapped["errors"], [])
        self.assertEqual(
            set(mapped["preferences_by_section_id"]), {"SYS-01", "SYS-02"}
        )
        self.assertEqual(
            mapped["preferences_by_section_id"]["SYS-01"]["utility_score"], 92
        )

    def test_unknown_ref_rejects_atomically_without_partial_course_facts(self):
        known_ref = self.digest["courses"][0]["catalog_ref"]
        mapped = catalog_advice.map_advice_to_sections(
            self.digest,
            {
                "course_preferences": [
                    {
                        "catalog_ref": known_ref,
                        "priority": "prefer",
                        "utility_score": 80,
                    },
                    {
                        "catalog_ref": "CAT-doesnotexist",
                        "priority": "must_consider",
                        "utility_score": 100,
                    },
                ]
            },
        )

        self.assertEqual(mapped["status"], "rejected")
        self.assertTrue(
            any(error["code"] == "unknown_catalog_ref" for error in mapped["errors"])
        )
        self.assertEqual(mapped["preferences_by_catalog_ref"], {})
        self.assertEqual(mapped["preferences_by_section_id"], {})


class CatalogPerformanceTests(unittest.TestCase):
    def test_1000_course_digest_and_recall_complete_under_ten_seconds(self):
        courses = [
            section(
                f"PERF-{index:04d}",
                f"PERF{index:04d}",
                f"Synthetic Topic {index:04d}",
                tags=["synthetic"],
            )
            for index in range(1000)
        ]

        started = time.perf_counter()
        digest = catalog_advice.build_catalog_digest(courses)
        report = catalog_advice.recall_catalog_candidates(
            digest,
            [
                {
                    "intent_id": "performance",
                    "goal": "",
                    "match_terms": ["synthetic"],
                }
            ],
        )
        duration = time.perf_counter() - started

        self.assertEqual(digest["course_count"], 1000)
        self.assertEqual(len(report["intents"][0]["candidates"]), 8)
        self.assertLess(duration, 10)


if __name__ == "__main__":
    unittest.main()

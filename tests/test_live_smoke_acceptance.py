import hashlib
import html
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "tests"))

import live_smoke_acceptance as acceptance


CAT_A = "CAT-111111111111"
CAT_B = "CAT-222222222222"


def course(course_id, *, campus="west", weekday=1, periods=None):
    return {
        "id": course_id,
        "course_code": course_id.split("-")[0],
        "base_course_code": course_id.split("-")[0],
        "class_code": course_id.split("-")[-1],
        "section_group": course_id.split("-")[0],
        "course_name": f"Anonymous Course {course_id}",
        "teacher": "Anonymous Instructor",
        "credits": 2,
        "hours": 32,
        "course_type": "interest",
        "campus": campus,
        "location": f"Anonymous {campus.title()} Room",
        "meetings": [
            {
                "weekday": weekday,
                "periods": periods or [1, 2],
                "weeks": [1, 2, 3, 4],
                "campus": campus,
                "location": f"Anonymous {campus.title()} Room",
            }
        ],
        "locked": False,
        "replaceable": False,
        "source": "anonymous-smoke-fixture",
        "confidence": "high",
    }


def preference(catalog_ref=CAT_A):
    return {
        "catalog_ref": catalog_ref,
        "priority": "prefer",
        "utility_score": 90,
        "confidence": "high",
        "reasons": [
            {
                "type": "intent_alignment",
                "message": "Matches the anonymous request.",
                "evidence_refs": [
                    "request:preferences",
                    f"catalog:{catalog_ref}",
                ],
            }
        ],
    }


def llm_html(reason_codes, *, version_links=(), course_advice=None):
    codes = "".join(f"<li><code>{html.escape(code)}</code></li>" for code in reason_codes)
    links = "".join(
        f'<a href="{html.escape(filename)}">{html.escape(filename)}</a>'
        for filename in version_links
    )
    advice_cards = ""
    for course_id, advice in sorted((course_advice or {}).items()):
        reason_items = ""
        for reason in advice.get("reasons", []):
            evidence = "".join(
                f"<code>{html.escape(reference)}</code>"
                for reference in reason.get("evidence_refs", [])
            )
            reason_items += (
                "<li><div>"
                f"<code>{html.escape(reason.get('type', ''))}</code> "
                f"<span>{html.escape(reason.get('message', ''))}</span>"
                "</div><div><strong>Evidence:</strong>"
                f"{evidence}</div></li>"
            )
        advice_cards += (
            '<article class="llm-course-advice" '
            f'data-course-id="{html.escape(course_id)}">'
            f"<h4><code>{html.escape(course_id)}</code></h4>"
            f'<ul class="diagnostic-list">{reason_items}</ul>'
            "</article>"
        )
    return (
        f"<!doctype html><html><body>{links}<section class=\"card llm-advisory\" "
        'data-llm-advisory-state="applied"><dl>'
        "<dt>Provider</dt><dd><code>deepseek</code></dd>"
        "</dl><h3>Reason codes</h3>"
        f'<ul class="diagnostic-list">{codes}</ul>'
        f"{advice_cards}"
        "</section></body></html>"
    )


class LiveSmokeAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self._write_valid_output()

    def tearDown(self):
        self.temporary.cleanup()

    def test_accepts_complete_anonymous_smoke_and_records_all_hashes(self):
        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["summary_code"], "smoke_accepted")
        self.assertFalse(result["follow_up_required"])
        self.assertTrue(all(result["checks"].values()))
        self.assertEqual(
            set(result["artifact_hashes"]),
            {
                *acceptance.LLM_ARTIFACTS,
                *acceptance.SUPPORTING_JSON,
                acceptance.SUMMARY_HTML,
                "version-001.html",
                "version-002.html",
            },
        )
        self.assertEqual(
            result["artifact_hashes"]["llm-advice.json"],
            hashlib.sha256((self.root / "llm-advice.json").read_bytes()).hexdigest(),
        )
        self.assertEqual(
            result["leaks"],
            {
                "secret_like_text": False,
                "forbidden_sensitive_field": False,
                "external_link": False,
            },
        )

    def test_rejects_missing_one_of_five_llm_artifacts(self):
        (self.root / "llm-match-report.json").unlink()

        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "code_blocked")
        self.assertEqual(result["summary_code"], "local_acceptance_rejected")
        self.assertTrue(result["follow_up_required"])
        self.assertFalse(result["checks"]["five_llm_artifacts"])
        self.assertFalse(result["checks"]["artifact_hashes_recorded"])

    def test_rejects_missing_degree_audit(self):
        (self.root / "degree_audit.json").unlink()

        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "code_blocked")
        self.assertFalse(result["checks"]["supporting_artifacts"])
        self.assertFalse(result["checks"]["artifact_hashes_recorded"])

    def test_rejects_missing_or_extra_version_html(self):
        with self.subTest("missing"):
            (self.root / "version-002.html").unlink()
            result = acceptance.validate_output(self.root)
            self.assertFalse(result["checks"]["supporting_artifacts"])
            self.assertIn(
                "supporting_artifacts:version_html_set_mismatch",
                result["failures"],
            )

        self._write_valid_output()
        with self.subTest("extra"):
            (self.root / "version-003.html").write_text(
                llm_html(["completed"]),
                encoding="utf-8",
            )
            result = acceptance.validate_output(self.root)
            self.assertFalse(result["checks"]["supporting_artifacts"])
            self.assertIn(
                "supporting_artifacts:version_html_set_mismatch",
                result["failures"],
            )

    def test_rejects_advice_catalog_ref_outside_deterministic_recall(self):
        advice = self._load("llm-advice.json")
        advice["course_preferences"][0] = preference(CAT_B)
        self._write_json("llm-advice.json", advice)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["intent_recall_membership"])
        self.assertIn(
            "intent_recall_membership:advice_outside_recall",
            result["failures"],
        )

    def test_rejects_incomplete_advice_to_section_mapping(self):
        recommendations = self._load("recommendations.json")
        del recommendations["llm_advisory"]["advice_by_course_id"]["SYN1001-02"]
        self._write_json("recommendations.json", recommendations)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["section_mapping"])

    def test_rejects_first_version_without_an_advised_course(self):
        recommendations = self._load("recommendations.json")
        recommendations["versions"][0] = self._version(
            1,
            "SYN2001-01",
            weekday=3,
        )
        self._write_json("recommendations.json", recommendations)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["first_version_advised_course"])
        self.assertTrue(result["checks"]["solver_hard_constraints"])

    def test_rejects_a_hard_constraint_violation_in_later_version(self):
        normalized = self._load("normalized_with_paike.json")
        normalized["candidate_courses"][2]["campus"] = "east"
        normalized["candidate_courses"][2]["meetings"][0]["campus"] = "east"
        self._write_json("normalized_with_paike.json", normalized)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["solver_hard_constraints"])

    def test_rejects_later_detail_reason_code_drift(self):
        (self.root / "version-002.html").write_text(
            llm_html(["provider_failure"]),
            encoding="utf-8",
        )

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["summary_detail_reason_consistency"])

    def test_rejects_rendered_advice_message_or_evidence_drift(self):
        recommendations = self._load("recommendations.json")
        expected = recommendations["llm_advisory"]["advice_by_course_id"][
            "SYN1001-01"
        ]
        for label, mutate in (
            (
                "message",
                lambda reason: reason.update(
                    {"message": "Rendered message drift."}
                ),
            ),
            (
                "evidence",
                lambda reason: reason.update(
                    {"evidence_refs": ["catalog:CAT-999999999999"]}
                ),
            ),
        ):
            with self.subTest(label=label):
                changed = json.loads(json.dumps(expected))
                mutate(changed["reasons"][0])
                (self.root / "version-001.html").write_text(
                    llm_html(
                        ["completed"],
                        course_advice={"SYN1001-01": changed},
                    ),
                    encoding="utf-8",
                )

                result = acceptance.validate_output(self.root)

                self.assertFalse(
                    result["checks"]["summary_detail_reason_consistency"]
                )
                self._write_valid_output()

    def test_rejects_summary_version_link_drift(self):
        (self.root / acceptance.SUMMARY_HTML).write_text(
            llm_html(["completed"], version_links=("version-001.html",)),
            encoding="utf-8",
        )

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["summary_detail_reason_consistency"])
        self.assertIn(
            "summary_detail_reason_consistency:summary_version_links_mismatch",
            result["failures"],
        )

    def test_rejects_unknown_telemetry_contract_values(self):
        run_report = self._load("llm-run-report.json")
        run_report["token_bucket"] = "raw-token-count:1234"
        run_report["call_count"] = 3
        run_report["retry_count"] = 0
        self._write_json("llm-run-report.json", run_report)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["artifact_contracts"])
        self.assertTrue(
            any(
                failure
                in {
                    "artifact_contracts:call_retry_relation",
                    "artifact_contracts:token_bucket",
                }
                for failure in result["failures"]
            )
        )

    def test_rejects_secret_like_text_and_sets_only_boolean_evidence(self):
        intent = self._load("llm-intent.json")
        intent["strategy_summary"] = "Never persist sk-1234567890abcdef."
        self._write_json("llm-intent.json", intent)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["no_secret_like_leak"])
        self.assertTrue(result["leaks"]["secret_like_text"])
        self.assertNotIn("sk-1234567890abcdef", json.dumps(result))

    def test_rejects_desktop_path_without_echoing_its_value(self):
        canary = r"C:\Users\Anonymous\Desktop\private-smoke"
        intent = self._load("llm-intent.json")
        intent["strategy_summary"] = canary
        self._write_json("llm-intent.json", intent)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["no_secret_like_leak"])
        self.assertTrue(result["leaks"]["secret_like_text"])
        self.assertNotIn(canary, json.dumps(result))

    def test_decoded_json_drive_path_does_not_look_like_unc(self):
        project_path = (
            r"E:\example-workspace\skill-drafts"
            r"\course-planner-review\course-planner-main"
        )
        self._write_json(
            "input-report.json",
            {
                "sources": {
                    "catalog": {
                        "path": project_path,
                    }
                }
            },
        )

        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "success")
        self.assertTrue(result["checks"]["no_secret_like_leak"])
        self.assertFalse(result["leaks"]["secret_like_text"])

    def test_rejects_decoded_json_unc_path_without_echoing_value(self):
        canary = r"\\anonymous-server\private-share\smoke"
        self._write_json("input-report.json", {"path": canary})

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["no_secret_like_leak"])
        self.assertTrue(result["leaks"]["secret_like_text"])
        self.assertNotIn(canary, json.dumps(result))

    def test_malformed_json_fails_closed_without_scanning_raw_text(self):
        canary = "malformed-json-private-marker"
        (self.root / "input-report.json").write_text(
            '{"path":"' + canary,
            encoding="utf-8",
        )

        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "code_blocked")
        self.assertFalse(result["checks"]["no_secret_like_leak"])
        self.assertFalse(result["checks"]["no_external_link_leak"])
        self.assertTrue(result["leaks"]["secret_like_text"])
        self.assertTrue(result["leaks"]["external_link"])
        self.assertNotIn(canary, json.dumps(result))

    def test_rejects_secret_container_key_after_json_decode(self):
        self._write_json(
            "input-report.json",
            {"authorization": "opaque-short-token"},
        )

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["no_secret_like_leak"])
        self.assertTrue(result["leaks"]["secret_like_text"])

    def test_rejects_forbidden_sensitive_field_without_echoing_its_value(self):
        intent = self._load("llm-intent.json")
        intent["student_id"] = "anonymous-but-forbidden"
        self._write_json("llm-intent.json", intent)

        result = acceptance.validate_output(self.root)

        self.assertFalse(result["checks"]["no_sensitive_field_leak"])
        self.assertTrue(result["leaks"]["forbidden_sensitive_field"])
        self.assertNotIn("anonymous-but-forbidden", json.dumps(result))

    def test_cli_emits_exactly_one_result_event(self):
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = acceptance.main([str(self.root)])

        lines = output.getvalue().splitlines()
        self.assertEqual(exit_code, 0)
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["event"], "live_smoke_acceptance")
        self.assertEqual(event["status"], "success")
        self.assertEqual(event["summary_code"], "smoke_accepted")

    def test_explicit_external_block_uses_only_fixed_secret_free_codes(self):
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = acceptance.main(
                ["--external-blocked", "provider_failure"]
            )

        event = json.loads(output.getvalue())
        self.assertEqual(exit_code, 2)
        self.assertEqual(event["status"], "external_blocked")
        self.assertEqual(event["summary_code"], "provider_failure")
        self.assertEqual(event["failures"], [])
        self.assertNotIn("external_reason", event)

    def test_external_block_normalizes_legacy_provider_reason_aliases(self):
        cases = {
            "rate_limited": "provider_rate_limited",
            "server_failure": "provider_server_error",
            "provider_client_error": "provider_failure",
            "provider_error": "provider_failure",
        }
        for legacy, canonical in cases.items():
            with self.subTest(legacy=legacy):
                event = acceptance.external_blocked_result(legacy)
                self.assertEqual(event["status"], "external_blocked")
                self.assertEqual(event["summary_code"], canonical)

    def test_contract_rejection_is_not_classified_as_external_block(self):
        event = acceptance.external_blocked_result("contract_rejected")

        self.assertEqual(event["status"], "code_blocked")
        self.assertEqual(event["summary_code"], "invalid_invocation")

    def test_model_output_and_local_outcomes_are_never_external_blocks(self):
        for reason in (
            "schema_rejected",
            "invalid_json",
            "evidence_rejected",
            "unsafe_output",
            "no_match",
            "insufficient_evidence",
        ):
            with self.subTest(reason=reason):
                event = acceptance.external_blocked_result(reason)
                self.assertEqual(event["status"], "code_blocked")
                self.assertEqual(event["summary_code"], "invalid_invocation")

    def test_invalid_external_reason_is_code_blocked_without_echo(self):
        canary = "provider failed with sk-1234567890abcdef"
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = acceptance.main(["--external-blocked", canary])

        event = json.loads(output.getvalue())
        self.assertEqual(exit_code, 1)
        self.assertEqual(event["status"], "code_blocked")
        self.assertEqual(event["summary_code"], "invalid_invocation")
        self.assertNotIn(canary, output.getvalue())

    def test_missing_local_artifacts_never_infer_external_block(self):
        (self.root / "recommendations.json").unlink()

        result = acceptance.validate_output(self.root)

        self.assertEqual(result["status"], "code_blocked")
        self.assertNotEqual(result["status"], "external_blocked")

    def _write_valid_output(self):
        catalog = {
            "schema_version": "1.0",
            "catalog_ref_policy": "synthetic-test-policy",
            "course_count": 2,
            "section_count": 3,
            "courses": [
                {
                    "catalog_ref": CAT_A,
                    "group_kind": "section_group",
                    "group_key": "SYN1001",
                    "normalized_course_name": "anonymous course syn1001",
                    "course_code": "SYN1001",
                    "course_name": "Anonymous Course SYN1001",
                    "credits": 2,
                    "course_type": "interest",
                    "teachers": ["Anonymous Instructor"],
                    "campuses": ["west"],
                    "semantic_tags": ["anonymous"],
                    "section_ids": ["SYN1001-01", "SYN1001-02"],
                },
                {
                    "catalog_ref": CAT_B,
                    "group_kind": "section_group",
                    "group_key": "SYN2001",
                    "normalized_course_name": "anonymous course syn2001",
                    "course_code": "SYN2001",
                    "course_name": "Anonymous Course SYN2001",
                    "credits": 2,
                    "course_type": "interest",
                    "teachers": ["Anonymous Instructor"],
                    "campuses": ["west"],
                    "semantic_tags": ["anonymous"],
                    "section_ids": ["SYN2001-01"],
                },
            ],
        }
        intent = {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Prefer the bounded anonymous match.",
            "course_intents": [
                {
                    "intent_id": "INT-001",
                    "priority": "high",
                    "goal": "Study anonymous systems.",
                    "match_terms": ["SYN1001"],
                    "rationale": "The anonymous request supports it.",
                    "evidence_refs": ["request:preferences"],
                }
            ],
        }
        match_report = {
            "schema_version": "1.0",
            "status": "matched",
            "limits": {
                "max_candidates_per_intent": 8,
                "max_unique_candidates": 40,
            },
            "candidate_catalog_refs": [CAT_A],
            "intents": [
                {
                    "intent_id": "INT-001",
                    "status": "matched",
                    "diagnostic": "exact_course_code",
                    "best_match_category": "exact_course_code",
                    "match_terms": ["SYN1001"],
                    "candidates": [
                        {
                            "catalog_ref": CAT_A,
                            "match_category": "exact_course_code",
                            "coverage": 1.0,
                            "matched_terms": ["SYN1001"],
                        }
                    ],
                }
            ],
        }
        advice = {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Prefer the supported anonymous course.",
            "course_preferences": [preference()],
        }
        run_report = {
            "schema_version": "1.0",
            "status": "completed",
            "mode": "deepseek",
            "provider": "deepseek",
            "model": "deepseek-v4-flash",
            "applied": True,
            "reason_code": "completed",
            "reason_codes": ["completed"],
            "call_count": 2,
            "retry_count": 0,
            "token_bucket": "251-750",
            "latency_bucket": "5-30s",
            "failure_stage": None,
            "failure_detail_code": None,
            "failure_path": None,
            "ranking_policy": "llm_advisory_v1",
        }
        normalized = {
            "schema_version": "2.0",
            "student_profile": {
                "planning_term": "2099-fall",
                "primary_plan": {
                    "year": 2099,
                    "department": "Anonymous Department",
                    "major": "Anonymous Systems",
                },
                "additional_plans": [
                    {"name": "Anonymous Cross-Discipline Plan"}
                ],
            },
            "existing_courses": [],
            "candidate_courses": [
                course("SYN1001-01", weekday=1),
                course("SYN1001-02", weekday=2),
                course("SYN2001-01", weekday=3),
            ],
            "training_requirements": [],
            "substitution_relations": [],
            "transcript": {"completed_courses": []},
            "preferences": {
                "directions": ["anonymous systems"],
                "knowledge_points": [],
                "target_courses": [],
                "preferred_teachers": [],
                "avoid": [],
            },
            "settings": {
                "target_credits": {"min": 2, "preferred": 2, "max": 2},
                "allow_conflicts": False,
                "solver_candidate_limit": 64,
                "solver_beam_width": 64,
            },
            "constraints": {
                "must_include": [],
                "must_exclude": [],
                "allowed_campuses": ["west"],
                "max_conflict_units": 0,
                "max_simultaneous_overlaps": 0,
                "avoid_time_windows": [],
                "desired_free_days": [],
            },
            "course_quality_signals": [],
        }
        mapped = {
            "SYN1001-01": preference(),
            "SYN1001-02": preference(),
        }
        recommendations = {
            "versions": [
                self._version(1, "SYN1001-01", weekday=1),
                self._version(2, "SYN2001-01", weekday=3),
            ],
            "search_summary": {
                "algorithm": "deterministic_beam_search",
                "ranking_policy": "llm_advisory_v1",
            },
            "constraints_summary": {},
            "feasibility": {"status": "feasible", "reason_codes": []},
            "llm_advisory": {
                "attempted": True,
                "applied": True,
                "status": "completed",
                "provider": "deepseek",
                "model": "deepseek-v4-flash",
                "reason_code": "completed",
                "reason_codes": ["completed"],
                "ranking_policy": "llm_advisory_v1",
                "advice_by_course_id": mapped,
            },
        }
        for filename, payload in {
            "catalog-digest.json": catalog,
            "llm-intent.json": intent,
            "llm-match-report.json": match_report,
            "llm-advice.json": advice,
            "llm-run-report.json": run_report,
            "normalized_with_paike.json": normalized,
            "recommendations.json": recommendations,
            "degree_audit.json": {
                "schema_version": "1.0",
                "status": "anonymous_fixture",
                "requirements": [],
            },
        }.items():
            self._write_json(filename, payload)
        version_filenames = ("version-001.html", "version-002.html")
        (self.root / acceptance.SUMMARY_HTML).write_text(
            llm_html(
                ["completed"],
                version_links=version_filenames,
                course_advice=mapped,
            ),
            encoding="utf-8",
        )
        (self.root / version_filenames[0]).write_text(
            llm_html(
                ["completed"],
                course_advice={"SYN1001-01": mapped["SYN1001-01"]},
            ),
            encoding="utf-8",
        )
        (self.root / version_filenames[1]).write_text(
            llm_html(["completed"]),
            encoding="utf-8",
        )

    @staticmethod
    def _version(index, course_id, *, weekday):
        return {
            "id": f"version-{index:03}",
            "score": 100,
            "solver_objective_score": 100,
            "target_credit_deviation": 0,
            "total_credits": 2,
            "selected_course_ids": [course_id],
            "courses": [course(course_id, weekday=weekday)],
            "explanations": [],
            "conflicts": [],
            "conflict_units": 0,
            "max_simultaneous_overlaps": 0,
            "campus_warnings": [],
            "campus_hard_violations": [],
            "workload_warning": None,
            "constraints_summary": {
                "satisfied": {
                    "target_credits": True,
                    "must_include": True,
                    "must_exclude": True,
                    "allowed_campuses": True,
                    "conflict_units": 0,
                    "simultaneous_overlaps": 0,
                    "desired_free_days": [],
                }
            },
            "search_boundary": {},
            "ranking_policy": "llm_advisory_v1",
            "ranking_breakdown": {
                "must_consider_count": 0,
                "prefer_count": 1 if course_id.startswith("SYN1001") else 0,
                "utility_sum": 90 if course_id.startswith("SYN1001") else 0,
                "preferred_credit_distance": 0,
                "selected_advised_course_ids": (
                    [course_id] if course_id.startswith("SYN1001") else []
                ),
            },
        }

    def _load(self, filename):
        return json.loads((self.root / filename).read_text(encoding="utf-8"))

    def _write_json(self, filename, payload):
        (self.root / filename).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    unittest.main()

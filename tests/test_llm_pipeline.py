import copy
import io
import json
import sys
import unittest
from pathlib import Path
from urllib import error as urllib_error
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import catalog_advice
import llm_pipeline


class _FakeProviderResponse(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)
        self.status = 200


class _RecordingRequester:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, *, timeout):
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _provider_response(payload, *, completion_tokens=1, marker=None):
    envelope = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": json.dumps(payload)},
            }
        ],
        "usage": {"completion_tokens": completion_tokens},
    }
    if marker is not None:
        envelope["raw_provider_marker"] = marker
    return _FakeProviderResponse(json.dumps(envelope).encode("utf-8"))


def _provider_http_error(status, marker):
    return urllib_error.HTTPError(
        "https://api.deepseek.com/chat/completions",
        status,
        marker,
        {"X-Sensitive": "header-marker"},
        io.BytesIO(marker.encode("utf-8")),
    )


def _synthetic_provider_env():
    return {
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
        "DEEPSEEK_API_KEY": "pipeline-secret-key-marker",
    }


def section(
    section_id,
    code,
    name,
    *,
    section_group=None,
    tags=None,
):
    return {
        "id": section_id,
        "course_code": code,
        "base_course_code": code,
        "section_group": section_group or code,
        "course_name": name,
        "credits": 2,
        "semantic_tags": list(tags or []),
        "teacher": "Anonymous Instructor",
        "campus": "west",
    }


def planner_input(courses=None):
    return {
        "schema_version": "2.0",
        "student_profile": {
            "planning_term": "2099-fall",
            "name": "must-not-cross-boundary",
            "student_id": "must-not-cross-boundary",
            "primary_plan": {
                "year": 2099,
                "department": "Anonymous Engineering",
                "major": "Synthetic Systems",
            },
            "additional_plans": [{"name": "Data Science"}],
        },
        "existing_courses": [{"id": "private-existing-course"}],
        "candidate_courses": list(
            courses
            or [
                section(
                    "ML-01",
                    "ML1001",
                    "Reliable Machine Learning",
                    section_group="ML1001",
                    tags=["reliability"],
                ),
                section(
                    "ML-02",
                    "ML1001",
                    "Reliable Machine Learning",
                    section_group="ML1001",
                    tags=["reliability"],
                ),
                section("OPT-01", "OPT2001", "Applied Optimization"),
            ]
        ),
        "training_requirements": [
            {
                "id": "TR-SYN-GROUP",
                "requirement_type": "group",
                "course_codes": ["ML1001", "OPT2001"],
            }
        ],
        "transcript": {"completed_courses": [{"course_code": "PRIVATE"}]},
        "preferences": {
            "directions": ["reliable machine learning", "optimization"],
            "knowledge_points": ["robust evaluation"],
            "target_courses": [],
            "preferred_teachers": [],
            "avoid": [],
        },
        "settings": {
            "target_credits": {"min": 4, "preferred": 6, "max": 8},
            "allow_conflicts": False,
            "solver_candidate_limit": 64,
        },
        "constraints": {
            "must_include": [],
            "must_exclude": [],
            "allowed_campuses": ["west"],
            "avoid_time_windows": [],
        },
        "raw_provenance": {"must": "not cross"},
    }


def audit():
    return {
        "assessment": {
            "status": "provisional",
            "training_requirements_present": True,
            "transcript_provided": False,
            "needs_confirmation_count": 0,
            "claim_ceiling": "planning_aid_not_official_graduation_audit",
        },
        "remaining_credits": 2,
        "unmet": [
            {
                "requirement_id": "TR-SYN-GROUP",
                "status": "unmet",
                "remaining_credits": 2,
                "evidence": [{"raw": "must-not-cross"}],
            }
        ],
        "evidence": [{"private": "must-not-cross"}],
    }


def advised_intent():
    return {
        "schema_version": "1.0",
        "status": "advised",
        "strategy_summary": "Prioritize supported methods.",
        "course_intents": [
            {
                "intent_id": "INT-ML",
                "priority": "high",
                "goal": "Build reliable learning methods.",
                "match_terms": ["reliable machine learning"],
                "rationale": "Matches the declared direction.",
                "evidence_refs": [
                    "request:preferences",
                    "audit:TR-SYN-GROUP",
                ],
            },
            {
                "intent_id": "INT-OPT",
                "priority": "medium",
                "goal": "Add optimization.",
                "match_terms": ["optimization"],
                "rationale": "Matches the secondary direction.",
                "evidence_refs": ["request:preferences"],
            },
        ],
    }


def advice_for(refs):
    priorities = ("must_consider", "prefer", "neutral")
    return {
        "schema_version": "1.0",
        "status": "advised",
        "strategy_summary": "Use supported catalog groups.",
        "course_preferences": [
            {
                "catalog_ref": catalog_ref,
                "priority": priorities[index % len(priorities)],
                "utility_score": 90 - index,
                "confidence": "high",
                "reasons": [
                    {
                        "type": "intent_alignment",
                        "message": "Matches a validated intent.",
                        "evidence_refs": [f"catalog:{catalog_ref}"],
                    }
                ],
            }
            for index, catalog_ref in enumerate(refs)
        ],
    }


def bundle_for(data, intent=None, advice=None):
    digest = catalog_advice.build_catalog_digest(data["candidate_courses"])
    intent = copy.deepcopy(intent or advised_intent())
    report = catalog_advice.recall_catalog_candidates(digest, intent)
    advice = copy.deepcopy(
        advice or advice_for(report["candidate_catalog_refs"])
    )
    return {
        "schema_version": "1.0",
        "intent": intent,
        "advice": advice,
    }


class OfflinePipelineTests(unittest.TestCase):
    def test_offline_bundle_is_exact_no_call_and_maps_grouped_sections(self):
        data = planner_input()
        original = copy.deepcopy(data)
        bundle = bundle_for(data)
        intent_runner = mock.Mock(side_effect=AssertionError("must not run"))
        advice_runner = mock.Mock(side_effect=AssertionError("must not run"))

        result = llm_pipeline.run_advisory_pipeline(
            data,
            audit(),
            mode="offline",
            offline_bundle=bundle,
            intent_runner=intent_runner,
            advice_runner=advice_runner,
            evidence_refs=["audit:TR-SYN-GROUP"],
        )

        self.assertEqual(data, original)
        intent_runner.assert_not_called()
        advice_runner.assert_not_called()
        self.assertTrue(result["applied"])
        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["run_report"]["reason_codes"], ["completed"])
        self.assertEqual(result["section_mapping"]["status"], "applied")
        self.assertEqual(
            set(result["advice_by_course_id"]),
            {"ML-01", "ML-02", "OPT-01"},
        )

    def test_offline_bundle_rejects_unknown_fields_version_and_missing_bundle(self):
        data = planner_input()
        valid = bundle_for(data)
        cases = [
            {**valid, "unexpected": True},
            {**valid, "schema_version": "2.0"},
            None,
        ]
        for bundle in cases:
            with self.subTest(bundle=bundle is None):
                result = llm_pipeline.run_advisory_pipeline(
                    data,
                    audit(),
                    mode="offline",
                    offline_bundle=bundle,
                )
                self.assertFalse(result["applied"])
                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "v0_4_fallback",
                )
                self.assertEqual(result["advice_by_course_id"], {})
        self.assertEqual(
            llm_pipeline.run_advisory_pipeline(
                data, audit(), mode="offline", offline_bundle=None
            )["run_report"]["reason_codes"],
            ["missing_configuration", "v0_4_fallback"],
        )

    def test_offline_unknown_evidence_link_and_mixed_unknown_catalog_are_atomic(self):
        data = planner_input()
        base = bundle_for(data)
        bad_evidence = copy.deepcopy(base)
        bad_evidence["advice"]["course_preferences"][0]["reasons"][0][
            "evidence_refs"
        ] = ["audit:not-known"]
        bad_link = copy.deepcopy(base)
        bad_link["advice"]["strategy_summary"] = "See https://outside.invalid"
        mixed_catalog = copy.deepcopy(base)
        mixed_catalog["advice"]["course_preferences"].append(
            {
                "catalog_ref": "CAT-000000000000",
                "priority": "must_consider",
                "utility_score": 100,
                "confidence": "high",
                "reasons": [],
            }
        )

        for bundle, expected_reason in (
            (bad_evidence, "evidence_rejected"),
            (bad_link, "unsafe_output"),
            (mixed_catalog, "schema_rejected"),
        ):
            with self.subTest(case=len(json.dumps(bundle))):
                result = llm_pipeline.run_advisory_pipeline(
                    data,
                    audit(),
                    mode="offline",
                    offline_bundle=bundle,
                )
                self.assertFalse(result["applied"])
                self.assertEqual(
                    result["run_report"]["reason_codes"],
                    [expected_reason, "v0_4_fallback"],
                )
                self.assertEqual(result["advice_by_course_id"], {})
                self.assertEqual(
                    result["section_mapping"]["preferences_by_section_id"],
                    {},
                )

    def test_offline_no_match_skips_advice_application(self):
        data = planner_input()
        intent = advised_intent()
        intent["course_intents"] = [
            {
                "intent_id": "INT-NONE",
                "priority": "high",
                "goal": "Study exoplanet pottery.",
                "match_terms": ["exoplanet pottery"],
                "rationale": "Requested topic.",
                "evidence_refs": ["request:preferences"],
            }
        ]
        bundle = {
            "schema_version": "1.0",
            "intent": intent,
            "advice": {
                "schema_version": "1.0",
                "status": "insufficient_evidence",
                "strategy_summary": "No match.",
                "course_preferences": [],
            },
        }

        result = llm_pipeline.run_advisory_pipeline(
            data,
            audit(),
            mode="offline",
            offline_bundle=bundle,
        )

        self.assertFalse(result["applied"])
        self.assertEqual(result["match_report"]["status"], "no_match")
        self.assertEqual(result["run_report"]["reason_code"], "no_match")
        self.assertEqual(result["run_report"]["reason_codes"], ["no_match"])


class StageOrchestrationTests(unittest.TestCase):
    def test_default_adapter_intent_failure_preserves_safe_cause_and_stage(self):
        requester = _RecordingRequester(
            [_provider_http_error(401, "authentication-exception-marker")]
        )

        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="deepseek",
            adapter_options={
                "env": _synthetic_provider_env(),
                "request_fn": requester,
                "sleeper": mock.Mock(
                    side_effect=AssertionError("authentication must not retry")
                ),
                "clock": lambda: 0.0,
            },
        )

        self.assertEqual(len(requester.requests), 1)
        self.assertEqual(
            result["run_report"]["reason_codes"],
            ["authentication_failed", "v0_4_fallback"],
        )
        self.assertEqual(result["run_report"]["failure_stage"], "intent")
        self.assertEqual(result["run_report"]["completed_stages"], [])
        self.assertEqual(result["run_report"]["call_count"], 1)
        self.assertEqual(result["run_report"]["retry_count"], 0)
        self.assert_safe_adapter_pipeline_report(result)

    def test_default_adapter_advice_retry_failure_aggregates_completed_intent(self):
        requester = _RecordingRequester(
            [
                _provider_response(
                    advised_intent(),
                    completion_tokens=17,
                    marker="raw-response-envelope-marker",
                ),
                _provider_http_error(429, "rate-limit-exception-marker"),
                _provider_http_error(429, "rate-limit-response-marker"),
            ]
        )
        sleeper = mock.Mock()

        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="deepseek",
            adapter_options={
                "env": _synthetic_provider_env(),
                "request_fn": requester,
                "sleeper": sleeper,
                "clock": lambda: 0.0,
            },
        )

        self.assertEqual(len(requester.requests), 3)
        sleeper.assert_called_once_with(2)
        self.assertEqual(
            result["run_report"]["reason_codes"],
            ["provider_rate_limited", "v0_4_fallback"],
        )
        self.assertEqual(result["run_report"]["failure_stage"], "advice")
        self.assertEqual(result["run_report"]["completed_stages"], ["intent"])
        self.assertEqual(result["run_report"]["call_count"], 3)
        self.assertEqual(result["run_report"]["retry_count"], 1)
        self.assertEqual(result["run_report"]["token_bucket"], "1-250")
        self.assert_safe_adapter_pipeline_report(result)

    def assert_safe_adapter_pipeline_report(self, result):
        serialized = json.dumps(result, ensure_ascii=False)
        for marker in (
            "authentication-exception-marker",
            "rate-limit-exception-marker",
            "rate-limit-response-marker",
            "raw-response-envelope-marker",
            "https://api.deepseek.com",
            "Authorization",
            "X-Sensitive",
            "header-marker",
            "pipeline-secret-key-marker",
        ):
            self.assertNotIn(marker, serialized)

    def test_default_stages_receive_explicit_safe_transport_injection(self):
        data = planner_input()
        supplied_env = {"DEEPSEEK_API_KEY": "synthetic"}
        supplied_request = object()
        intent = advised_intent()
        captured = []

        def intent_stage(*args, **kwargs):
            captured.append(("intent", kwargs["env"], kwargs["request_fn"]))
            return {
                "intent": copy.deepcopy(intent),
                "run_report": {
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                },
            }

        def advice_stage(
            mode,
            planning_slice,
            validated_intent,
            candidate_groups,
            **kwargs,
        ):
            captured.append(("advice", kwargs["env"], kwargs["request_fn"]))
            refs = sorted(
                {
                    candidate["catalog_ref"]
                    for group in candidate_groups.values()
                    for candidate in group
                }
            )
            return {
                "advice": advice_for(refs),
                "run_report": {
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "251-750",
                    "latency_bucket": "1-5s",
                },
            }

        with mock.patch.object(
            llm_pipeline.deepseek_adapter,
            "run_intent_stage",
            side_effect=intent_stage,
        ), mock.patch.object(
            llm_pipeline.deepseek_adapter,
            "run_advice_stage",
            side_effect=advice_stage,
        ):
            result = llm_pipeline.run_advisory_pipeline(
                data,
                audit(),
                mode="deepseek",
                env=supplied_env,
                request_fn=supplied_request,
            )

        self.assertTrue(result["applied"])
        self.assertEqual(
            captured,
            [
                ("intent", supplied_env, supplied_request),
                ("advice", supplied_env, supplied_request),
            ],
        )
        self.assertEqual(result["run_report"]["call_count"], 2)
        self.assertEqual(result["run_report"]["retry_count"], 0)
        self.assertEqual(result["run_report"]["token_bucket"], "251-750")
        self.assertEqual(result["run_report"]["latency_bucket"], "1-5s")
        self.assertEqual(
            result["run_report"]["completed_stages"],
            ["intent", "advice"],
        )
        self.assertIsNone(result["run_report"]["failure_stage"])

    def test_duplicate_explicit_and_adapter_transport_is_rejected(self):
        for explicit, options in (
            ({"env": {}}, {"env": {}}),
            ({"request_fn": object()}, {"request_fn": object()}),
        ):
            with self.subTest(field=next(iter(explicit))):
                result = llm_pipeline.run_advisory_pipeline(
                    planner_input(),
                    audit(),
                    mode="mock",
                    adapter_options=options,
                    **explicit,
                )
                self.assertFalse(result["applied"])
                self.assertEqual(
                    result["run_report"]["reason_codes"],
                    ["contract_rejected", "v0_4_fallback"],
                )

    def test_stage_reports_cannot_exceed_the_fixed_transport_budget(self):
        for call_count, retry_count in ((3, 1), (2, 2), (2, 0), (1, 1)):
            with self.subTest(
                call_count=call_count,
                retry_count=retry_count,
            ):
                result = llm_pipeline.run_advisory_pipeline(
                    planner_input(),
                    audit(),
                    mode="provider",
                    intent_runner=lambda *args, **kwargs: {
                        "intent": advised_intent(),
                        "run_report": {
                            "reason_code": "completed",
                            "call_count": call_count,
                            "retry_count": retry_count,
                            "token_bucket": "unknown",
                            "latency_bucket": "under-1s",
                        },
                    },
                )

                self.assertFalse(result["applied"])
                self.assertEqual(
                    result["run_report"]["reason_codes"],
                    ["contract_rejected", "v0_4_fallback"],
                )
                self.assertEqual(result["run_report"]["call_count"], 0)
                self.assertEqual(result["run_report"]["retry_count"], 0)
                self.assertEqual(
                    result["run_report"]["failure_stage"],
                    "intent",
                )

    def test_provider_compatibility_mode_reports_deepseek_identity(self):
        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: {
                "intent": {
                    "schema_version": "1.0",
                    "status": "insufficient_evidence",
                    "strategy_summary": "Synthetic bounded fallback.",
                    "course_intents": [],
                },
                "run_report": {
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                },
            },
        )

        self.assertFalse(result["applied"])
        self.assertEqual(result["run_report"]["mode"], "deepseek")
        self.assertEqual(result["run_report"]["provider"], "deepseek")
        self.assertEqual(result["run_report"]["call_count"], 1)
        self.assertEqual(
            result["run_report"]["completed_stages"],
            ["intent"],
        )

    def test_injected_stages_run_once_in_order_with_redaction_and_catalog_refs(self):
        data = planner_input()
        calls = []
        captured = {}
        intent = advised_intent()

        def intent_runner(mode, planning_slice, evidence_refs=(), **kwargs):
            calls.append("intent")
            captured["planning_slice"] = copy.deepcopy(planning_slice)
            captured["intent_evidence"] = list(evidence_refs)
            return {
                "intent": copy.deepcopy(intent),
                "run_report": {"reason_code": "completed"},
            }

        def advice_runner(
            mode,
            planning_slice,
            validated_intent,
            candidate_groups,
            evidence_refs=(),
            **kwargs,
        ):
            calls.append("advice")
            captured["candidate_groups"] = copy.deepcopy(candidate_groups)
            captured["advice_evidence"] = list(evidence_refs)
            candidates = {
                candidate["catalog_ref"]: candidate
                for group in candidate_groups.values()
                for candidate in group
            }
            return {
                "advice": advice_for(
                    sorted(candidates)
                ),
                "run_report": {"reason_code": "completed"},
            }

        result = llm_pipeline.run_advisory_pipeline(
            data,
            audit(),
            mode="mock",
            intent_runner=intent_runner,
            advice_runner=advice_runner,
        )

        self.assertEqual(calls, ["intent", "advice"])
        self.assertTrue(result["applied"])
        self.assertEqual(
            set(captured["planning_slice"]),
            set(llm_pipeline.PLANNING_SLICE_FIELDS),
        )
        serialized_slice = json.dumps(captured["planning_slice"])
        for prohibited in (
            "student_id",
            "transcript",
            "candidate_courses",
            "raw_provenance",
            "private-existing-course",
        ):
            self.assertNotIn(prohibited, serialized_slice)
        self.assertIn("request:preferences", captured["intent_evidence"])
        self.assertIn("audit:TR-SYN-GROUP", captured["intent_evidence"])
        self.assertTrue(
            all(
                f"catalog:{candidate['catalog_ref']}"
                in captured["advice_evidence"]
                for group in captured["candidate_groups"].values()
                for candidate in group
            )
        )

    def test_disabled_does_not_call_stages_and_is_explicit_v04_fallback(self):
        stage = mock.Mock(side_effect=AssertionError("stage must not run"))
        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="disabled",
            intent_runner=stage,
            advice_runner=stage,
            adapter_options={"env": object(), "request_fn": object()},
        )

        stage.assert_not_called()
        self.assertFalse(result["applied"])
        self.assertEqual(result["run_report"]["status"], "disabled")
        self.assertEqual(result["run_report"]["reason_codes"], ["disabled"])
        self.assertEqual(
            result["run_report"]["ranking_policy"], "v0.4_deterministic"
        )

    def test_timeout_and_rejected_stage_report_fall_back_without_leaking(self):
        def timeout_runner(*args, **kwargs):
            raise TimeoutError("sensitive provider body")

        timeout = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=timeout_runner,
        )
        rejected = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: {
                "intent": advised_intent(),
                "run_report": {"reason_code": "unsafe_response"},
            },
        )

        self.assertEqual(
            timeout["run_report"]["reason_codes"],
            ["timeout", "v0_4_fallback"],
        )
        self.assertEqual(timeout["run_report"]["completed_stages"], [])
        self.assertEqual(timeout["run_report"]["failure_stage"], "intent")
        self.assertEqual(
            rejected["run_report"]["reason_codes"],
            ["contract_rejected", "v0_4_fallback"],
        )
        self.assertEqual(rejected["run_report"]["completed_stages"], [])
        self.assertEqual(rejected["run_report"]["failure_stage"], "intent")
        text = json.dumps([timeout, rejected])
        self.assertNotIn("sensitive provider body", text)
        self.assertNotIn("unsafe_response", text)

    def test_advice_failure_preserves_safe_metrics_from_both_stages(self):
        def intent_runner(*args, **kwargs):
            return {
                "intent": advised_intent(),
                "run_report": {
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                },
            }

        def advice_runner(*args, **kwargs):
            return {
                "advice": advice_for([]),
                "run_report": {
                    "reason_code": "provider_failure",
                    "call_count": 2,
                    "retry_count": 1,
                    "token_bucket": "unknown",
                    "latency_bucket": "5-30s",
                    "raw_response": "must-not-survive",
                },
            }

        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=intent_runner,
            advice_runner=advice_runner,
        )

        self.assertEqual(
            result["run_report"]["reason_codes"],
            ["provider_failure", "v0_4_fallback"],
        )
        self.assertEqual(result["run_report"]["call_count"], 3)
        self.assertEqual(result["run_report"]["retry_count"], 1)
        self.assertEqual(result["run_report"]["token_bucket"], "unknown")
        self.assertEqual(result["run_report"]["latency_bucket"], "5-30s")
        self.assertEqual(result["run_report"]["completed_stages"], ["intent"])
        self.assertEqual(result["run_report"]["failure_stage"], "advice")
        self.assertNotIn("must-not-survive", json.dumps(result))

    def test_safe_causal_class_and_stage_survive_without_raw_material(self):
        secret_markers = {
            "raw_request": "request-secret",
            "raw_response": "response-secret",
            "exception": "exception-secret",
            "url": "https://sensitive.invalid",
            "headers": {"Authorization": "Bearer secret-key"},
            "api_key": "secret-key",
        }

        def failed_report(reason_code, stage):
            return {
                stage: None,
                "run_report": {
                    "stage": stage,
                    "reason_code": reason_code,
                    "call_count": 2,
                    "retry_count": 1,
                    "token_bucket": "unknown",
                    "latency_bucket": "5-30s",
                    **secret_markers,
                },
            }

        intent_failure = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: failed_report(
                "authentication_failed",
                "intent",
            ),
        )

        advice_failure = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: {
                "intent": advised_intent(),
                "run_report": {
                    "stage": "intent",
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                },
            },
            advice_runner=lambda *args, **kwargs: failed_report(
                "provider_rate_limited",
                "advice",
            ),
        )

        self.assertEqual(
            intent_failure["run_report"]["reason_codes"],
            ["authentication_failed", "v0_4_fallback"],
        )
        self.assertEqual(intent_failure["run_report"]["failure_stage"], "intent")
        self.assertEqual(intent_failure["run_report"]["completed_stages"], [])
        self.assertEqual(intent_failure["run_report"]["call_count"], 2)
        self.assertEqual(intent_failure["run_report"]["retry_count"], 1)

        self.assertEqual(
            advice_failure["run_report"]["reason_codes"],
            ["provider_rate_limited", "v0_4_fallback"],
        )
        self.assertEqual(advice_failure["run_report"]["failure_stage"], "advice")
        self.assertEqual(
            advice_failure["run_report"]["completed_stages"],
            ["intent"],
        )
        self.assertEqual(advice_failure["run_report"]["call_count"], 3)
        self.assertEqual(advice_failure["run_report"]["retry_count"], 1)

        serialized = json.dumps(
            [intent_failure, advice_failure],
            ensure_ascii=False,
        )
        for marker in (
            "request-secret",
            "response-secret",
            "exception-secret",
            "https://sensitive.invalid",
            "Authorization",
            "secret-key",
        ):
            self.assertNotIn(marker, serialized)

    def test_failure_diagnostics_are_stage_bound_and_allowlisted(self):
        safe_detail = "enum_mismatch"
        safe_path = "/course_preferences/*/priority"

        def intent_runner(*args, **kwargs):
            return {
                "intent": advised_intent(),
                "run_report": {
                    "stage": "intent",
                    "reason_code": "completed",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                },
            }

        def failed_report(stage, *, detail=safe_detail, path=safe_path):
            return {
                stage: None,
                "run_report": {
                    "stage": stage,
                    "reason_code": "schema_rejected",
                    "call_count": 1,
                    "retry_count": 0,
                    "token_bucket": "1-250",
                    "latency_bucket": "under-1s",
                    "failure_detail_code": detail,
                    "failure_path": path,
                    "raw_response": "must-not-survive",
                },
            }

        intent_failure = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: failed_report(
                "intent",
                path="/course_intents/*/priority",
            ),
        )
        advice_failure = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=intent_runner,
            advice_runner=lambda *args, **kwargs: failed_report("advice"),
        )
        unsafe_failure = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: failed_report(
                "intent",
                detail="provider-secret",
                path="/course_intents/actual-secret/priority",
            ),
        )

        self.assertEqual(intent_failure["run_report"]["failure_stage"], "intent")
        self.assertEqual(
            intent_failure["run_report"]["failure_detail_code"],
            safe_detail,
        )
        self.assertEqual(
            intent_failure["run_report"]["failure_path"],
            "/course_intents/*/priority",
        )
        self.assertEqual(advice_failure["run_report"]["failure_stage"], "advice")
        self.assertEqual(
            advice_failure["run_report"]["failure_detail_code"],
            safe_detail,
        )
        self.assertEqual(advice_failure["run_report"]["failure_path"], safe_path)
        self.assertIsNone(unsafe_failure["run_report"]["failure_detail_code"])
        self.assertIsNone(unsafe_failure["run_report"]["failure_path"])
        serialized = json.dumps(
            [intent_failure, advice_failure, unsafe_failure],
            ensure_ascii=False,
        )
        self.assertNotIn("must-not-survive", serialized)
        self.assertNotIn("provider-secret", serialized)
        self.assertNotIn("actual-secret", serialized)

    def test_mismatched_reported_stage_is_contract_rejected_at_called_stage(self):
        result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="provider",
            intent_runner=lambda *args, **kwargs: {
                "intent": advised_intent(),
                "run_report": {
                    "stage": "advice",
                    "reason_code": "completed",
                },
            },
        )

        self.assertEqual(
            result["run_report"]["reason_codes"],
            ["contract_rejected", "v0_4_fallback"],
        )
        self.assertEqual(result["run_report"]["failure_stage"], "intent")
        self.assertEqual(result["run_report"]["completed_stages"], [])

    def test_allowlisted_stage_failures_keep_exact_causal_code(self):
        reason_codes = (
            "authentication_failed",
            "payment_or_quota_exceeded",
            "provider_rate_limited",
            "timeout",
            "provider_server_error",
            "invalid_json",
            "schema_rejected",
            "unsafe_output",
            "evidence_rejected",
        )
        for reason_code in reason_codes:
            with self.subTest(reason_code=reason_code):
                result = llm_pipeline.run_advisory_pipeline(
                    planner_input(),
                    audit(),
                    mode="provider",
                    intent_runner=lambda *args, **kwargs: {
                        "intent": None,
                        "run_report": {
                            "stage": "intent",
                            "reason_code": reason_code,
                            "call_count": 1,
                            "retry_count": 0,
                            "token_bucket": "unknown",
                            "latency_bucket": "under-1s",
                        },
                    },
                )

                self.assertEqual(
                    result["run_report"]["reason_codes"],
                    [reason_code, "v0_4_fallback"],
                )
                self.assertEqual(
                    result["run_report"]["failure_stage"],
                    "intent",
                )
                self.assertEqual(
                    result["run_report"]["completed_stages"],
                    [],
                )

    def test_legacy_stage_reason_aliases_are_input_only(self):
        aliases = {
            "rate_limited": "provider_rate_limited",
            "server_failure": "provider_server_error",
            "provider_client_error": "provider_failure",
            "provider_error": "provider_failure",
        }
        for legacy, canonical in aliases.items():
            with self.subTest(legacy=legacy):
                result = llm_pipeline.run_advisory_pipeline(
                    planner_input(),
                    audit(),
                    mode="provider",
                    intent_runner=lambda *args, **kwargs: {
                        "intent": None,
                        "run_report": {
                            "stage": "intent",
                            "reason_code": legacy,
                            "call_count": 1,
                            "retry_count": 0,
                            "token_bucket": "unknown",
                            "latency_bucket": "under-1s",
                        },
                    },
                )

                self.assertEqual(
                    result["run_report"]["reason_codes"],
                    [canonical, "v0_4_fallback"],
                )
                self.assertNotIn(legacy, result["run_report"]["reason_codes"])

    def test_malformed_intent_and_insufficient_advice_are_all_or_nothing(self):
        malformed = advised_intent()
        malformed["unexpected"] = "reject"
        malformed_result = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="mock",
            intent_runner=lambda *args, **kwargs: malformed,
        )

        def valid_intent(*args, **kwargs):
            return advised_intent()

        def empty_advice(*args, **kwargs):
            return {
                "schema_version": "1.0",
                "status": "insufficient_evidence",
                "strategy_summary": "",
                "course_preferences": [],
            }

        insufficient = llm_pipeline.run_advisory_pipeline(
            planner_input(),
            audit(),
            mode="mock",
            intent_runner=valid_intent,
            advice_runner=empty_advice,
        )

        self.assertEqual(
            malformed_result["run_report"]["reason_codes"],
            ["schema_rejected", "v0_4_fallback"],
        )
        self.assertEqual(
            insufficient["run_report"]["reason_codes"],
            ["insufficient_evidence", "v0_4_fallback"],
        )
        self.assertEqual(malformed_result["advice_by_course_id"], {})
        self.assertEqual(insufficient["advice_by_course_id"], {})


class BoundAndReportTests(unittest.TestCase):
    def test_recall_keeps_eight_per_intent_and_forty_unique(self):
        courses = [
            section(
                f"SEC-{index:02d}",
                f"C{index:04d}",
                f"Synthetic Topic {index:02d}",
                tags=["shared"],
            )
            for index in range(50)
        ]
        data = planner_input(courses)
        intents = []
        for index in range(50):
            intents.append(
                {
                    "intent_id": f"INT-{index:02d}",
                    "priority": "medium",
                    "goal": f"Study C{index:04d}.",
                    "match_terms": [f"C{index:04d}"],
                    "rationale": "Exact catalog-code request.",
                    "evidence_refs": ["request:preferences"],
                }
            )
        intent_payload = {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Bounded review.",
            "course_intents": intents[:12],
        }
        captured = {}

        def advice_runner(mode, planning_slice, intent, candidate_groups, **kwargs):
            captured["candidate_groups"] = copy.deepcopy(candidate_groups)
            candidates = {
                candidate["catalog_ref"]: candidate
                for group in candidate_groups.values()
                for candidate in group
            }
            return advice_for(
                sorted(candidates)
            )

        result = llm_pipeline.run_advisory_pipeline(
            data,
            audit(),
            mode="mock",
            intent_runner=lambda *args, **kwargs: intent_payload,
            advice_runner=advice_runner,
        )

        self.assertTrue(result["applied"])
        unique_refs = {
            candidate["catalog_ref"]
            for group in captured["candidate_groups"].values()
            for candidate in group
        }
        self.assertLessEqual(len(unique_refs), 40)
        self.assertTrue(
            all(
                len(group) <= 8
                for group in captured["candidate_groups"].values()
            )
        )
        self.assertTrue(
            all(
                len(report["candidates"]) <= 8
                for report in result["match_report"]["intents"]
            )
        )

    def test_result_and_run_report_keys_are_fixed_and_json_safe(self):
        data = planner_input()
        result = llm_pipeline.run_advisory_pipeline(
            data,
            audit(),
            mode="offline",
            offline_bundle=bundle_for(data),
        )

        self.assertEqual(
            set(result),
            {
                "applied",
                "catalog_digest",
                "intent",
                "match_report",
                "advice",
                "section_mapping",
                "advice_by_course_id",
                "run_report",
            },
        )
        self.assertEqual(
            set(result["run_report"]),
            {
                "schema_version",
                "status",
                "mode",
                "provider",
                "model",
                "applied",
                "reason_code",
                "reason_codes",
                "call_count",
                "retry_count",
                "token_bucket",
                "latency_bucket",
                "completed_stages",
                "failure_stage",
                "failure_detail_code",
                "failure_path",
                "ranking_policy",
            },
        )
        self.assertEqual(result["run_report"]["mode"], "offline")
        self.assertEqual(result["run_report"]["provider"], "offline")
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        self.assertNotIn("prompt", encoded.casefold())
        self.assertNotIn("header", encoded.casefold())
        self.assertNotIn("endpoint", encoded.casefold())
        self.assertNotIn("exception", encoded.casefold())

    def test_public_report_mode_and_provider_are_always_canonical(self):
        data = planner_input()
        offline_bundle = bundle_for(data)
        cases = (
            ("disabled", None, "disabled", "none"),
            ("offline", offline_bundle, "offline", "offline"),
            ("offline_advice", offline_bundle, "offline", "offline"),
            ("mock", None, "offline", "offline"),
            ("provider", None, "deepseek", "deepseek"),
            ("not-a-mode", None, "disabled", "none"),
        )
        for mode, bundle, expected_mode, expected_provider in cases:
            with self.subTest(mode=mode):
                kwargs = {}
                if mode in {"provider"}:
                    kwargs["intent_runner"] = lambda *args, **kwargs: {
                        "intent": {
                            "schema_version": "1.0",
                            "status": "insufficient_evidence",
                            "strategy_summary": "Synthetic bounded fallback.",
                            "course_intents": [],
                        },
                        "run_report": {"reason_code": "completed"},
                    }
                result = llm_pipeline.run_advisory_pipeline(
                    data,
                    audit(),
                    mode=mode,
                    offline_bundle=bundle,
                    **kwargs,
                )
                self.assertEqual(result["run_report"]["mode"], expected_mode)
                self.assertEqual(
                    result["run_report"]["provider"],
                    expected_provider,
                )
                self.assertIn(
                    result["run_report"]["status"],
                    {"completed", "fallback", "disabled", "no_match"},
                )


if __name__ == "__main__":
    unittest.main()

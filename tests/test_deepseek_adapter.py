import io
import json
import sys
import unittest
from pathlib import Path
from urllib import error as urllib_error
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import deepseek_adapter


class ExplodingEnvironment(dict):
    def get(self, key, default=None):
        raise AssertionError(f"environment must not be read: {key}")


class FakeResponse(io.BytesIO):
    def __init__(self, payload, status=200):
        super().__init__(payload)
        self.status = status


class URLResponse(FakeResponse):
    def __init__(self, payload, *, status=200, final_url):
        super().__init__(payload, status=status)
        self.final_url = final_url

    def geturl(self):
        return self.final_url


class RecordingRequester:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, *, timeout):
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class DeepSeekAdapterTests(unittest.TestCase):
    def test_disabled_does_not_read_environment_or_create_request(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))

        result = deepseek_adapter.run_llm_advice(
            "disabled",
            {"name": "prohibited even if inspected"},
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertIsNone(result["intent"])
        self.assertIsNone(result["advice"])
        self.assertEqual(result["run_report"]["reason_code"], "disabled")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_mock_is_deterministic_validates_both_stages_and_stays_offline(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        kwargs = {
            "mode": "mock",
            "planner_input": planning_input(),
            "candidates": [],
            "evidence_refs": ["request:planning_term"],
            "env": ExplodingEnvironment(),
            "request_fn": requester,
        }

        first = deepseek_adapter.run_llm_advice(**kwargs)
        second = deepseek_adapter.run_llm_advice(**kwargs)

        self.assertEqual(first, second)
        self.assertEqual(first["intent"]["status"], "insufficient_evidence")
        self.assertEqual(first["advice"]["status"], "insufficient_evidence")
        self.assertEqual(first["run_report"]["reason_code"], "completed")
        self.assertEqual(first["run_report"]["call_count"], 2)
        requester.assert_not_called()

    def test_offline_advice_is_deterministic_insufficient_evidence(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))

        result = deepseek_adapter.run_llm_advice(
            "offline_advice",
            planning_input(),
            [],
            ["request:planning_term"],
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertEqual(result["intent"]["status"], "insufficient_evidence")
        self.assertEqual(result["advice"]["status"], "insufficient_evidence")
        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_offline_advice_validates_caller_supplied_local_json(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        local_advice = {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Use the validated local preference.",
            "course_preferences": [
                {
                    "catalog_ref": "CAT-0123456789ab",
                    "priority": "prefer",
                    "utility_score": 80,
                    "confidence": "medium",
                    "reasons": [
                        {
                            "type": "local_evidence",
                            "message": "Matches the bounded planning evidence.",
                            "evidence_refs": ["request:planning_term"],
                        }
                    ],
                }
            ],
        }

        result = deepseek_adapter.run_llm_advice(
            "offline",
            planning_input(),
            [{"catalog_ref": "CAT-0123456789ab"}],
            ["request:planning_term"],
            offline_advice=json.dumps(local_advice),
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertEqual(result["advice"], local_advice)
        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_prohibited_input_is_rejected_before_env_or_transport(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        unsafe = planning_input()
        unsafe["raw_transcript"] = [{"course": "sensitive"}]

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            unsafe,
            [],
            [],
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertEqual(result["run_report"]["reason_code"], "contract_rejected")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_prohibited_candidate_is_rejected_before_env_or_transport(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        candidate = {
            "catalog_ref": "CAT-0123456789ab",
            "raw_transcript": "sensitive",
        }

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [candidate],
            [],
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertEqual(result["run_report"]["reason_code"], "contract_rejected")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_real_mode_sends_two_bounded_non_stream_json_requests(self):
        intent = insufficient_intent("provider intent")
        advice = insufficient_advice("provider advice")
        requester = RecordingRequester(
            [
                provider_response(intent, completion_tokens=23),
                provider_response(advice, completion_tokens=17),
            ]
        )
        clock = iter([10.0, 11.0, 11.0, 12.0]).__next__

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            ["request:planning_term"],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=mock.Mock(side_effect=AssertionError("no retry expected")),
            clock=clock,
        )

        self.assertEqual(result["intent"], intent)
        self.assertEqual(result["advice"], advice)
        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["run_report"]["call_count"], 2)
        self.assertEqual(result["run_report"]["retry_count"], 0)
        self.assertEqual(result["run_report"]["token_bucket"], "1-250")
        self.assertEqual(result["run_report"]["latency_bucket"], "1-5s")
        self.assertEqual(len(requester.requests), 2)
        for request, timeout in requester.requests:
            self.assertEqual(timeout, 90)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
            payload = json.loads(request.data)
            self.assertEqual(payload["model"], "deepseek-v4-flash")
            self.assertFalse(payload["stream"])
            self.assertEqual(payload["temperature"], 0)
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            self.assertEqual(payload["max_tokens"], 3000)
            self.assertIsInstance(payload["messages"], list)

    def test_public_stage_apis_issue_one_request_each_and_accept_groups(self):
        intent = advised_intent()
        intent_requester = RecordingRequester(
            [provider_response(intent, completion_tokens=13)]
        )

        intent_result = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            ["request:planning_term"],
            env=synthetic_env(),
            request_fn=intent_requester,
            sleeper=mock.Mock(),
        )

        self.assertEqual(intent_result["intent"], intent)
        self.assertEqual(intent_result["run_report"]["reason_code"], "completed")
        self.assertEqual(intent_result["run_report"]["call_count"], 1)
        self.assertEqual(len(intent_requester.requests), 1)

        groups = candidate_groups()
        advice = advised_advice()
        advice_requester = RecordingRequester(
            [provider_response(advice, completion_tokens=19)]
        )
        advice_result = deepseek_adapter.run_advice_stage(
            "provider",
            planning_input(),
            intent,
            groups,
            ["request:planning_term"],
            env=synthetic_env(),
            request_fn=advice_requester,
            sleeper=mock.Mock(),
        )

        self.assertEqual(advice_result["advice"], advice)
        self.assertEqual(advice_result["run_report"]["reason_code"], "completed")
        self.assertEqual(advice_result["run_report"]["call_count"], 1)
        self.assertEqual(len(advice_requester.requests), 1)
        payload = json.loads(advice_requester.requests[0][0].data)
        prompt = payload["messages"][1]["content"]
        self.assertIn('"candidate_groups"', prompt)
        self.assertIn("CAT-0123456789ab", prompt)
        self.assertIn("CAT-abcdef012345", prompt)

    def test_each_stage_has_its_own_single_retry_budget(self):
        requester = RecordingRequester([http_error(503), http_error(503)])
        sleeper = mock.Mock()

        result = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        self.assertEqual(
            result["run_report"]["reason_code"],
            "provider_server_error",
        )
        self.assertEqual(result["run_report"]["call_count"], 2)
        self.assertEqual(result["run_report"]["retry_count"], 1)
        sleeper.assert_called_once_with(2)

    def test_retry_accounting_counts_only_requests_after_completed_backoff(self):
        successful_retry = RecordingRequester(
            [
                http_error(503),
                provider_response(insufficient_intent("retry succeeded")),
            ]
        )
        sleeper = mock.Mock()

        completed = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=successful_retry,
            sleeper=sleeper,
        )

        self.assertEqual(completed["run_report"]["reason_code"], "completed")
        self.assertEqual(completed["run_report"]["call_count"], 2)
        self.assertEqual(completed["run_report"]["retry_count"], 1)
        sleeper.assert_called_once_with(2)

        interrupted_backoff = RecordingRequester([http_error(503)])
        failed_sleep = mock.Mock(side_effect=RuntimeError("sensitive scheduler state"))
        degraded = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=interrupted_backoff,
            sleeper=failed_sleep,
        )

        self.assertEqual(degraded["run_report"]["reason_code"], "provider_failure")
        self.assertEqual(degraded["run_report"]["call_count"], 1)
        self.assertEqual(degraded["run_report"]["retry_count"], 0)
        self.assertNotIn("sensitive scheduler state", repr(degraded))

    def test_only_the_exact_official_origin_is_accepted(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        invalid_origins = (
            "https://api.deepseek.com/",
            "https://api.deepseek.com/v1",
            "https://api.deepseek.com?x=1",
            "https://API.DEEPSEEK.COM",
            "http://api.deepseek.com",
            " https://api.deepseek.com",
        )

        for origin in invalid_origins:
            with self.subTest(origin=origin):
                result = deepseek_adapter.run_intent_stage(
                    "provider",
                    planning_input(),
                    [],
                    env={
                        "DEEPSEEK_BASE_URL": origin,
                        "DEEPSEEK_API_KEY": "synthetic-test-key",
                    },
                    request_fn=requester,
                )
                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "missing_configuration",
                )
                self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

    def test_default_requester_disables_proxies_and_rejects_redirects(self):
        opener = mock.Mock()
        opener.open.return_value = provider_response(
            insufficient_intent("default opener response")
        )

        with mock.patch.object(
            deepseek_adapter.urllib_request,
            "build_opener",
            return_value=opener,
        ) as build_opener:
            result = deepseek_adapter.run_intent_stage(
                "deepseek",
                planning_input(),
                [],
                env=synthetic_env(),
                sleeper=mock.Mock(),
            )

        self.assertEqual(result["run_report"]["reason_code"], "completed")
        opener.open.assert_called_once()
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, deepseek_adapter.OFFICIAL_ENDPOINT)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 90)
        handlers = build_opener.call_args.args
        proxy_handlers = [
            handler
            for handler in handlers
            if isinstance(handler, deepseek_adapter.urllib_request.ProxyHandler)
        ]
        self.assertEqual(len(proxy_handlers), 1)
        self.assertEqual(proxy_handlers[0].proxies, {})
        self.assertTrue(
            any(
                isinstance(handler, deepseek_adapter._RejectRedirectHandler)
                for handler in handlers
            )
        )

    def test_redirect_status_and_mismatched_final_url_never_retry(self):
        envelope = provider_response(
            insufficient_intent("must not be accepted")
        ).getvalue()
        cases = (
            URLResponse(
                envelope,
                status=302,
                final_url=deepseek_adapter.OFFICIAL_ENDPOINT,
            ),
            URLResponse(
                envelope,
                final_url="https://redirect.invalid/chat/completions",
            ),
        )

        for response in cases:
            with self.subTest(status=response.status, url=response.final_url):
                requester = RecordingRequester([response])
                sleeper = mock.Mock()
                result = deepseek_adapter.run_intent_stage(
                    "deepseek",
                    planning_input(),
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                )

                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "provider_failure",
                )
                self.assertEqual(result["run_report"]["call_count"], 1)
                self.assertEqual(result["run_report"]["retry_count"], 0)
                sleeper.assert_not_called()
                self.assert_safe_report(result, response.final_url)

    def test_offline_bundle_is_all_or_nothing_without_env_or_request(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))
        bundle = {
            "schema_version": "1.0",
            "intent": advised_intent(),
            "advice": advised_advice(),
        }

        result = deepseek_adapter.run_llm_advice(
            "offline",
            planning_input(),
            candidate_groups(),
            ["request:planning_term"],
            offline_bundle=bundle,
            env=ExplodingEnvironment(),
            request_fn=requester,
        )

        self.assertEqual(result["intent"], bundle["intent"])
        self.assertEqual(result["advice"], bundle["advice"])
        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["run_report"]["call_count"], 0)
        requester.assert_not_called()

        invalid = dict(bundle)
        invalid["unexpected"] = True
        rejected = deepseek_adapter.run_llm_advice(
            "offline",
            planning_input(),
            candidate_groups(),
            ["request:planning_term"],
            offline_bundle=invalid,
            env=ExplodingEnvironment(),
            request_fn=requester,
        )
        self.assertEqual(
            rejected["run_report"]["reason_code"],
            "contract_rejected",
        )
        self.assertEqual(rejected["intent"]["course_intents"], [])
        self.assertEqual(rejected["advice"]["course_preferences"], [])
        requester.assert_not_called()

    def test_retryable_status_retries_once_with_fixed_backoff_and_safe_report(self):
        for status in (500, 503):
            with self.subTest(status=status):
                requester = RecordingRequester(
                    [
                        urllib_error.HTTPError(
                            "https://api.deepseek.com/chat/completions",
                            status,
                            "provider-body-must-not-leak",
                            {},
                            io.BytesIO(b"provider-body-must-not-leak"),
                        ),
                        urllib_error.HTTPError(
                            "https://api.deepseek.com/chat/completions",
                            status,
                            "provider-body-must-not-leak",
                            {},
                            io.BytesIO(b"provider-body-must-not-leak"),
                        ),
                    ]
                )
                sleeper = mock.Mock()

                result = deepseek_adapter.run_llm_advice(
                    "deepseek",
                    planning_input(),
                    [],
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                    clock=iter([0.0, 2.0]).__next__,
                )

                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "provider_server_error",
                )
                self.assertEqual(result["run_report"]["call_count"], 2)
                self.assertEqual(result["run_report"]["retry_count"], 1)
                sleeper.assert_called_once_with(2)
                self.assertNotIn("provider-body-must-not-leak", repr(result))
                self.assertNotIn("api.deepseek.com", repr(result))

    def test_429_retries_once_then_degrades_to_fixed_rate_limit_code(self):
        requester = RecordingRequester(
            [http_error(429), http_error(429)]
        )
        sleeper = mock.Mock()

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        self.assertEqual(
            result["run_report"]["reason_code"],
            "provider_rate_limited",
        )
        self.assertEqual(len(requester.requests), 2)
        sleeper.assert_called_once_with(2)

    def test_authentication_and_payment_or_quota_failures_are_safe_and_not_retried(self):
        for status, expected, marker in (
            (
                401,
                "authentication_failed",
                "sensitive-authentication-detail",
            ),
            (
                402,
                "payment_or_quota_exceeded",
                "sensitive-payment-or-quota-detail",
            ),
        ):
            with self.subTest(status=status):
                requester = RecordingRequester([http_error(status, marker)])
                sleeper = mock.Mock()

                result = deepseek_adapter.run_intent_stage(
                    "provider",
                    planning_input(),
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                )

                self.assertEqual(
                    result["run_report"]["reason_code"],
                    expected,
                )
                self.assertEqual(result["run_report"]["call_count"], 1)
                self.assertEqual(result["run_report"]["retry_count"], 0)
                sleeper.assert_not_called()
                self.assert_safe_report(result, marker)

    def test_non_retryable_client_statuses_never_retry(self):
        for status in (400, 422):
            with self.subTest(status=status):
                requester = RecordingRequester([http_error(status)])
                sleeper = mock.Mock()

                result = deepseek_adapter.run_llm_advice(
                    "deepseek",
                    planning_input(),
                    [],
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                )

                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "provider_failure",
                )
                self.assertEqual(len(requester.requests), 1)
                sleeper.assert_not_called()

    def test_timeout_never_retries_and_does_not_expose_exception_text(self):
        requester = RecordingRequester(
            [TimeoutError("sensitive endpoint and request details")]
        )
        sleeper = mock.Mock()

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        self.assertEqual(result["run_report"]["reason_code"], "timeout")
        self.assertEqual(result["run_report"]["call_count"], 1)
        sleeper.assert_not_called()
        self.assertNotIn("sensitive endpoint", repr(result))

        wrapped_timeout = RecordingRequester(
            [
                urllib_error.URLError(
                    TimeoutError("sensitive wrapped timeout detail")
                )
            ]
        )
        wrapped = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=wrapped_timeout,
            sleeper=sleeper,
        )
        self.assertEqual(wrapped["run_report"]["reason_code"], "timeout")
        self.assertEqual(wrapped["run_report"]["call_count"], 1)
        self.assertEqual(wrapped["run_report"]["retry_count"], 0)
        self.assert_safe_report(wrapped, "sensitive wrapped timeout detail")

    def test_malformed_provider_json_never_retries(self):
        requester = RecordingRequester([FakeResponse(b"{not-json")])
        sleeper = mock.Mock()

        result = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        self.assertEqual(result["run_report"]["reason_code"], "invalid_json")
        self.assertEqual(result["run_report"]["call_count"], 1)
        sleeper.assert_not_called()

        invalid_model_json = RecordingRequester(
            [
                FakeResponse(
                    json.dumps(
                        {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {"content": "{not-json"},
                                }
                            ],
                            "usage": {"completion_tokens": 1},
                        }
                    ).encode("utf-8")
                )
            ]
        )
        rejected = deepseek_adapter.run_intent_stage(
            "provider",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=invalid_model_json,
            sleeper=sleeper,
        )
        self.assertEqual(rejected["run_report"]["reason_code"], "invalid_json")
        self.assertEqual(rejected["run_report"]["call_count"], 1)
        self.assertEqual(rejected["run_report"]["retry_count"], 0)

    def test_empty_provider_or_model_json_is_invalid_json(self):
        for response in (
            FakeResponse(b""),
            FakeResponse(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"content": ""},
                            }
                        ],
                        "usage": {"completion_tokens": 0},
                    }
                ).encode("utf-8")
            ),
        ):
            with self.subTest(response=response):
                requester = RecordingRequester([response])
                result = deepseek_adapter.run_intent_stage(
                    "provider",
                    planning_input(),
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=mock.Mock(),
                )

                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "invalid_json",
                )
                self.assertEqual(result["run_report"]["call_count"], 1)
                self.assertEqual(result["run_report"]["retry_count"], 0)

    def test_official_envelope_allows_metadata_and_reasoning_content(self):
        envelope = {
            "id": "synthetic-response",
            "object": "chat.completion",
            "created": 1,
            "model": "deepseek-v4-flash",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            insufficient_intent("official envelope")
                        ),
                        "reasoning_content": "must not be inspected or reported",
                    },
                }
            ],
            "usage": {
                "completion_tokens": 5,
                "prompt_tokens": 10,
                "total_tokens": 15,
            },
            "system_fingerprint": "synthetic",
        }
        requester = RecordingRequester(
            [FakeResponse(json.dumps(envelope).encode("utf-8"))]
        )

        result = deepseek_adapter.run_intent_stage(
            "deepseek",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=mock.Mock(),
        )

        self.assertEqual(result["run_report"]["reason_code"], "completed")
        self.assertEqual(result["intent"]["strategy_summary"], "official envelope")
        self.assertNotIn("must not be inspected", repr(result))

    def test_finish_reason_length_is_safe_schema_rejection_without_retry(self):
        requester = RecordingRequester(
            [
                provider_response(
                    "{sensitive truncated output",
                    finish_reason="length",
                    encode_payload=False,
                )
            ]
        )
        sleeper = mock.Mock()

        result = deepseek_adapter.run_intent_stage(
            "deepseek",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        report = result["run_report"]
        self.assertEqual(report["reason_code"], "schema_rejected")
        self.assertEqual(report["failure_detail_code"], "truncated_output")
        self.assertIsNone(report["failure_path"])
        self.assertEqual(report["call_count"], 1)
        self.assertEqual(report["retry_count"], 0)
        sleeper.assert_not_called()
        self.assertNotIn("sensitive truncated output", repr(result))

    def test_unexpected_finish_reasons_are_fixed_provider_failures(self):
        for finish_reason in (
            "content_filter",
            "tool_calls",
            "insufficient_system_resource",
            "future_provider_reason",
            None,
        ):
            with self.subTest(finish_reason=finish_reason):
                requester = RecordingRequester(
                    [
                        provider_response(
                            "{sensitive partial output",
                            finish_reason=finish_reason,
                            encode_payload=False,
                        )
                    ]
                )
                sleeper = mock.Mock()

                result = deepseek_adapter.run_intent_stage(
                    "deepseek",
                    planning_input(),
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                )

                report = result["run_report"]
                self.assertEqual(report["reason_code"], "provider_failure")
                self.assertEqual(
                    report["failure_detail_code"],
                    "unexpected_finish_reason",
                )
                self.assertIsNone(report["failure_path"])
                self.assertEqual(report["call_count"], 1)
                self.assertEqual(report["retry_count"], 0)
                sleeper.assert_not_called()
                self.assertNotIn("sensitive partial output", repr(result))

    def test_multiple_choices_are_rejected_without_retry(self):
        envelope = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            insufficient_intent("first choice")
                        )
                    },
                },
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": json.dumps(
                            insufficient_intent("second choice")
                        )
                    },
                },
            ]
        }
        requester = RecordingRequester(
            [FakeResponse(json.dumps(envelope).encode("utf-8"))]
        )
        sleeper = mock.Mock()

        result = deepseek_adapter.run_intent_stage(
            "deepseek",
            planning_input(),
            [],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=sleeper,
        )

        self.assertEqual(result["run_report"]["reason_code"], "invalid_json")
        self.assertEqual(result["run_report"]["call_count"], 1)
        self.assertEqual(result["run_report"]["retry_count"], 0)
        sleeper.assert_not_called()

    def test_contract_diagnostics_are_safely_propagated_by_wrapper(self):
        contract_error = deepseek_adapter.LLMContractError("schema_invalid")
        contract_error.detail_code = "enum_mismatch"
        contract_error.failure_path = "/course_intents/*/priority"
        requester = RecordingRequester(
            [provider_response(insufficient_intent("will be replaced"))]
        )

        with mock.patch.object(
            deepseek_adapter,
            "parse_and_validate_intent_response",
            side_effect=contract_error,
        ):
            result = deepseek_adapter.run_llm_advice(
                "deepseek",
                planning_input(),
                [],
                [],
                env=synthetic_env(),
                request_fn=requester,
                sleeper=mock.Mock(),
            )

        report = result["run_report"]
        self.assertEqual(report["reason_code"], "schema_rejected")
        self.assertEqual(report["failure_detail_code"], "enum_mismatch")
        self.assertEqual(
            report["failure_path"],
            "/course_intents/*/priority",
        )

        unsafe_error = deepseek_adapter.LLMContractError("schema_invalid")
        unsafe_error.detail_code = "provider-secret"
        unsafe_error.failure_path = "/course_intents/actual-secret/priority"
        unsafe_requester = RecordingRequester(
            [provider_response(insufficient_intent("will be replaced"))]
        )
        with mock.patch.object(
            deepseek_adapter,
            "parse_and_validate_intent_response",
            side_effect=unsafe_error,
        ):
            unsafe = deepseek_adapter.run_intent_stage(
                "deepseek",
                planning_input(),
                [],
                env=synthetic_env(),
                request_fn=unsafe_requester,
                sleeper=mock.Mock(),
            )
        self.assertIsNone(unsafe["run_report"]["failure_detail_code"])
        self.assertIsNone(unsafe["run_report"]["failure_path"])
        self.assertNotIn("actual-secret", repr(unsafe))

    def test_wrapper_preserves_exact_advice_failure_and_completed_intent_metrics(self):
        requester = RecordingRequester(
            [
                provider_response(advised_intent(), completion_tokens=7),
                http_error(402, "sensitive-advice-payment-detail"),
            ]
        )

        result = deepseek_adapter.run_llm_advice(
            "provider",
            planning_input(),
            candidate_groups(),
            ["request:planning_term"],
            env=synthetic_env(),
            request_fn=requester,
            sleeper=mock.Mock(),
        )

        self.assertEqual(
            result["run_report"]["reason_code"],
            "payment_or_quota_exceeded",
        )
        self.assertEqual(result["run_report"]["call_count"], 2)
        self.assertEqual(result["run_report"]["retry_count"], 0)
        self.assertEqual(result["run_report"]["token_bucket"], "1-250")
        self.assert_safe_report(result, "sensitive-advice-payment-detail")

    def test_unknown_field_oversized_string_and_bad_evidence_do_not_retry(self):
        cases = []
        unknown = insufficient_intent("provider intent")
        unknown["unexpected"] = "reject"
        cases.append((unknown, "schema_rejected"))
        oversized = insufficient_intent("x" * 801)
        cases.append((oversized, "schema_rejected"))
        bad_evidence = {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "provider intent",
            "course_intents": [
                {
                    "intent_id": "i-1",
                    "priority": "high",
                    "goal": "goal",
                    "match_terms": ["term"],
                    "rationale": "rationale",
                    "evidence_refs": ["request:not-allowed"],
                }
            ],
        }
        cases.append((bad_evidence, "evidence_rejected"))

        for payload, expected in cases:
            with self.subTest(payload=payload.get("unexpected", "bounded")):
                requester = RecordingRequester([provider_response(payload)])
                sleeper = mock.Mock()
                result = deepseek_adapter.run_llm_advice(
                    "deepseek",
                    planning_input(),
                    [],
                    ["request:planning_term"],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=sleeper,
                )
                self.assertEqual(
                    result["run_report"]["reason_code"],
                    expected,
                )
                self.assertEqual(len(requester.requests), 1)
                sleeper.assert_not_called()

    def test_link_control_and_secret_like_output_are_rejected_without_leakage(self):
        unsafe_summaries = (
            "https://example.invalid/private",
            "line\u0001control",
            "sk-" + ("a" * 48),
        )
        for summary in unsafe_summaries:
            with self.subTest(kind=summary[:4]):
                requester = RecordingRequester(
                    [provider_response(insufficient_intent(summary))]
                )
                result = deepseek_adapter.run_llm_advice(
                    "deepseek",
                    planning_input(),
                    [],
                    [],
                    env=synthetic_env(),
                    request_fn=requester,
                    sleeper=mock.Mock(),
                )
                self.assertEqual(
                    result["run_report"]["reason_code"],
                    "unsafe_output",
                )
                self.assertEqual(result["run_report"]["call_count"], 1)
                self.assertNotIn(summary, repr(result))

    def test_disallowed_model_and_bad_configuration_never_call_transport(self):
        requester = mock.Mock(side_effect=AssertionError("request must not run"))

        disallowed = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            [],
            model="unapproved-model",
            env=ExplodingEnvironment(),
            request_fn=requester,
        )
        missing_config = deepseek_adapter.run_llm_advice(
            "deepseek",
            planning_input(),
            [],
            [],
            env={},
            request_fn=requester,
        )

        self.assertEqual(disallowed["run_report"]["reason_code"], "contract_rejected")
        self.assertEqual(disallowed["run_report"]["model_alias"], "unavailable")
        self.assertEqual(
            missing_config["run_report"]["reason_code"],
            "missing_configuration",
        )
        requester.assert_not_called()

    def test_run_report_has_only_the_frozen_safe_fields(self):
        result = deepseek_adapter.run_llm_advice("disabled")

        self.assertEqual(result["run_report"]["provider_alias"], "deepseek")
        self.assertEqual(
            set(result["run_report"]),
            {
                "reason_code",
                "provider_alias",
                "model_alias",
                "call_count",
                "retry_count",
                "token_bucket",
                "latency_bucket",
                "failure_detail_code",
                "failure_path",
            },
        )
        self.assertIsNone(result["run_report"]["failure_detail_code"])
        self.assertIsNone(result["run_report"]["failure_path"])

    def test_legacy_reason_aliases_are_normalized_before_reporting(self):
        aliases = {
            "rate_limited": "provider_rate_limited",
            "server_failure": "provider_server_error",
            "provider_client_error": "provider_failure",
            "provider_error": "provider_failure",
        }
        for legacy, canonical in aliases.items():
            with self.subTest(legacy=legacy):
                report = deepseek_adapter._run_report(
                    legacy,
                    deepseek_adapter.DEFAULT_MODEL,
                )
                self.assertEqual(report["reason_code"], canonical)

    def assert_safe_report(self, result, *sensitive_markers):
        serialized = repr(result)
        for marker in (
            *sensitive_markers,
            "https://api.deepseek.com",
            "Authorization",
            "Bearer",
            "synthetic-test-key",
        ):
            self.assertNotIn(marker, serialized)


def planning_input():
    return {
        "planning_term": "2026-fall",
        "primary_plan_year": 2025,
        "department": "test-department",
        "major": "test-major",
        "additional_plan_names": [],
        "preferences": {},
        "target_credits": {"min": 12, "preferred": 16, "max": 20},
        "constraints_summary": {},
        "degree_audit_summary": {},
    }


def insufficient_intent(summary):
    return {
        "schema_version": "1.0",
        "status": "insufficient_evidence",
        "strategy_summary": summary,
        "course_intents": [],
    }


def insufficient_advice(summary):
    return {
        "schema_version": "1.0",
        "status": "insufficient_evidence",
        "strategy_summary": summary,
        "course_preferences": [],
    }


def advised_intent():
    return {
        "schema_version": "1.0",
        "status": "advised",
        "strategy_summary": "Review both bounded intents.",
        "course_intents": [
            {
                "intent_id": "intent-1",
                "priority": "high",
                "goal": "Review foundations",
                "match_terms": ["foundation"],
                "rationale": "Matches the planning term.",
                "evidence_refs": ["request:planning_term"],
            },
            {
                "intent_id": "intent-2",
                "priority": "medium",
                "goal": "Review applications",
                "match_terms": ["application"],
                "rationale": "Matches the planning term.",
                "evidence_refs": ["request:planning_term"],
            },
        ],
    }


def candidate_groups():
    return [
        {
            "intent_id": "intent-2",
            "status": "matched",
            "diagnostic": "exact_course_name",
            "candidates": [
                {
                    "catalog_ref": "CAT-abcdef012345",
                    "match_category": "exact_course_name",
                    "coverage": 1.0,
                    "matched_terms": ["application"],
                }
            ],
        },
        {
            "intent_id": "intent-1",
            "status": "matched",
            "diagnostic": "exact_course_code",
            "candidates": [
                {
                    "catalog_ref": "CAT-0123456789ab",
                    "match_category": "exact_course_code",
                    "coverage": 1.0,
                    "matched_terms": ["foundation"],
                }
            ],
        },
    ]


def advised_advice():
    return {
        "schema_version": "1.0",
        "status": "advised",
        "strategy_summary": "Use both supported preferences.",
        "course_preferences": [
            {
                "catalog_ref": "CAT-0123456789ab",
                "priority": "prefer",
                "utility_score": 80,
                "confidence": "medium",
                "reasons": [],
            },
            {
                "catalog_ref": "CAT-abcdef012345",
                "priority": "neutral",
                "utility_score": 60,
                "confidence": "low",
                "reasons": [],
            },
        ],
    }


def provider_response(
    payload,
    completion_tokens=1,
    *,
    finish_reason="stop",
    encode_payload=True,
):
    envelope = {
        "choices": [
            {
                "finish_reason": finish_reason,
                "message": {
                    "content": json.dumps(payload) if encode_payload else payload
                },
            }
        ],
        "usage": {"completion_tokens": completion_tokens},
    }
    return FakeResponse(json.dumps(envelope).encode("utf-8"))


def synthetic_env():
    return {
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
        "DEEPSEEK_API_KEY": "synthetic-test-key",
    }


def http_error(status, detail="synthetic"):
    return urllib_error.HTTPError(
        "https://api.deepseek.com/chat/completions",
        status,
        detail,
        {},
        io.BytesIO(detail.encode("utf-8")),
    )


if __name__ == "__main__":
    unittest.main()

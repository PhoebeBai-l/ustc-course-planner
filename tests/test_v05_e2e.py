import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
PIPELINE = SKILL_ROOT / "scripts" / "run_pipeline.py"

import run_pipeline


LLM_ARTIFACTS = {
    "catalog-digest.json": "catalog_digest",
    "llm-intent.json": "intent",
    "llm-match-report.json": "match_report",
    "llm-advice.json": "advice",
    "llm-run-report.json": "run_report",
}
SENSITIVE_FAILURE_TEXT = (
    "RAW_PROVIDER_RESPONSE "
    "https://api.deepseek.com/v1/chat/completions "
    "Authorization: Bearer synthetic-secret-value "
    "X-API-Key: synthetic-key-value "
    r"C:\Users\Anonymous\Desktop\provider-key.txt"
)
SENSITIVE_FAILURE_FRAGMENTS = (
    "raw_provider_response",
    "api.deepseek.com",
    "authorization",
    "synthetic-secret-value",
    "x-api-key",
    "synthetic-key-value",
    r"c:\users\anonymous\desktop",
)


def course(
    sequence,
    *,
    credits=2,
    campus="west",
    weekday=None,
    periods=None,
):
    weekday = weekday or (sequence % 7) + 1
    periods = periods or [((sequence // 7) % 13) + 1]
    course_code = f"ANON{sequence:04d}"
    section_id = f"{course_code}-01"
    location = f"Anonymous {campus.title()} Room {sequence:04d}"
    return {
        "id": section_id,
        "course_code": course_code,
        "base_course_code": course_code,
        "class_code": "01",
        "section_group": course_code,
        "course_name": f"Anonymous Course {sequence:04d}",
        "teacher": f"Anonymous Instructor {sequence:04d}",
        "credits": credits,
        "hours": credits * 16,
        "course_type": "interest",
        "campus": campus,
        "location": location,
        "meetings": [
            {
                "weekday": weekday,
                "periods": list(periods),
                "weeks": [1, 2, 3, 4],
                "campus": campus,
                "location": location,
            }
        ],
        "locked": False,
        "replaceable": False,
        "source": "anonymous-synthetic-e2e",
        "confidence": "high",
    }


def request_fixture(*, minimum=2, preferred=2, maximum=2):
    return {
        "student_profile": {
            "planning_term": "2099-fall",
            "primary_plan": {
                "year": 2099,
                "department": "Anonymous Department",
                "major": "Anonymous Systems",
            },
            "additional_plans": [],
        },
        "preferences": {
            "directions": ["anonymous systems"],
            "knowledge_points": [],
            "target_courses": [],
            "preferred_teachers": [],
            "avoid": [],
        },
        "settings": {
            "target_credits": {
                "min": minimum,
                "preferred": preferred,
                "max": maximum,
            },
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
    }


def normalized_fixture(*, include_east=False):
    request = request_fixture()
    candidates = [
        course(1, weekday=1, periods=[1, 2]),
        course(2, weekday=2, periods=[1, 2]),
        course(3, weekday=3, periods=[1, 2]),
    ]
    if include_east:
        candidates.append(
            course(
                9001,
                campus="east",
                weekday=4,
                periods=[1, 2],
            )
        )
    return {
        "schema_version": "2.0",
        "student_profile": request["student_profile"],
        "existing_courses": [],
        "candidate_courses": candidates,
        "training_requirements": [],
        "substitution_relations": [],
        "transcript": {"completed_courses": []},
        "preferences": request["preferences"],
        "settings": request["settings"],
        "constraints": request["constraints"],
        "course_quality_signals": [],
    }


def offline_bundle_fixture():
    return {
        "schema_version": "1.0",
        "intent": {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Use anonymous catalog evidence only.",
            "course_intents": [
                {
                    "intent_id": "INT-ANON-001",
                    "priority": "high",
                    "goal": "Study anonymous systems.",
                    "match_terms": ["anonymous systems"],
                    "rationale": "The anonymous request names this direction.",
                    "evidence_refs": ["request:preferences"],
                }
            ],
        },
        "advice": {
            "schema_version": "1.0",
            "status": "advised",
            "strategy_summary": "Prefer the supported anonymous group.",
            "course_preferences": [],
        },
    }


class FakeAdvisoryRunner:
    """Exact injected runner boundary; it never reads environment or transport."""

    def __init__(
        self,
        *,
        applied=True,
        reason_code="completed",
        preferred_course_id=None,
    ):
        self.applied = applied
        self.reason_code = reason_code
        self.preferred_course_id = preferred_course_id
        self.calls = []
        self.last_result = None

    def __call__(
        self,
        planner_input,
        degree_audit,
        *,
        mode,
        model,
        offline_bundle=None,
        env=None,
        request_fn=None,
    ):
        self.calls.append(
            {
                "planner_input": copy.deepcopy(planner_input),
                "degree_audit": copy.deepcopy(degree_audit),
                "mode": mode,
                "model": model,
                "offline_bundle": copy.deepcopy(offline_bundle),
                "env": env,
                "request_fn": request_fn,
            }
        )
        candidate_ids = [
            str(candidate["id"])
            for candidate in planner_input.get("candidate_courses", [])
        ]
        preferred_id = self.preferred_course_id
        if preferred_id not in candidate_ids:
            preferred_id = candidate_ids[-1] if candidate_ids else None
        catalog_ref = "CAT-000000000001"
        preference = {
            "catalog_ref": catalog_ref,
            "priority": "must_consider",
            "utility_score": 97,
            "confidence": "high",
            "reasons": [
                {
                    "type": "intent_alignment",
                    "message": "Supported by the anonymous request.",
                    "evidence_refs": [
                        "request:preferences",
                        f"catalog:{catalog_ref}",
                    ],
                }
            ],
        }
        if self.applied and preferred_id is not None:
            advice = {
                "schema_version": "1.0",
                "status": "advised",
                "strategy_summary": "Prefer one supported anonymous group.",
                "course_preferences": [preference],
            }
            advice_by_course_id = {preferred_id: copy.deepcopy(preference)}
            intent_status = "advised"
        else:
            advice = {
                "schema_version": "1.0",
                "status": "insufficient_evidence",
                "strategy_summary": "Use deterministic fallback.",
                "course_preferences": [],
            }
            advice_by_course_id = {}
            intent_status = "insufficient_evidence"
        result = {
            "applied": self.applied,
            "catalog_digest": {
                "schema_version": "1.0",
                "course_count": len(candidate_ids),
                "section_count": len(candidate_ids),
                "courses": [],
            },
            "intent": {
                "schema_version": "1.0",
                "status": intent_status,
                "strategy_summary": "Use bounded anonymous evidence.",
                "course_intents": [],
            },
            "match_report": {
                "schema_version": "1.0",
                "candidate_catalog_refs": [catalog_ref]
                if self.applied and preferred_id is not None
                else [],
                "intents": [],
            },
            "advice": advice,
            "advice_by_course_id": advice_by_course_id,
            "run_report": {
                "schema_version": "1.0",
                "status": "completed" if self.applied else "fallback",
                "mode": mode,
                "provider": "deepseek"
                if mode == "deepseek"
                else "offline",
                "model": model,
                "applied": self.applied,
                "reason_code": "completed"
                if self.applied
                else "v0_4_fallback",
                "reason_codes": [self.reason_code]
                if self.applied
                else [self.reason_code, "v0_4_fallback"],
                "ranking_policy": "llm_advisory_v1"
                if self.applied
                else "v0.4_deterministic",
            },
        }
        self.last_result = copy.deepcopy(result)
        return copy.deepcopy(result)


class V05PipelineEndToEndTests(unittest.TestCase):
    def test_disabled_normalized_mode_is_unchanged_and_writes_no_llm_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(root / "normalized.json", normalized_fixture())
            runner = FakeAdvisoryRunner()

            out_dir, exit_code, _, _ = self._run(
                root,
                "disabled",
                [normalized],
                runner,
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(runner.calls, [])
            self.assertFalse(LLM_ARTIFACTS.keys() & self._output_names(out_dir))
            recommendations = self._load_json(out_dir / "recommendations.json")
            report = self._load_json(out_dir / "input-report.json")
            self.assertEqual(report["run_mode"], "normalized")
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertNotIn("llm_advisory", recommendations)
            self.assertNotIn("ranking_policy", recommendations["search_summary"])

    def test_fake_provider_applies_advice_after_audit_without_bypassing_campus(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(
                root / "normalized.json",
                normalized_fixture(include_east=True),
            )
            runner = FakeAdvisoryRunner(preferred_course_id="ANON9001-01")

            out_dir, exit_code, _, _ = self._run(
                root,
                "provider",
                [normalized, "--llm-provider", "deepseek"],
                runner,
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(len(runner.calls), 1)
            call = runner.calls[0]
            self.assertEqual(call["mode"], "deepseek")
            self.assertEqual(call["model"], "deepseek-v4-flash")
            self.assertIsNone(call["offline_bundle"])
            self.assertIsNone(call["env"])
            self.assertIsNone(call["request_fn"])
            self.assertEqual(
                call["planner_input"]["settings"]["target_credits"],
                {"min": 2, "preferred": 2, "max": 2},
            )
            self.assertIn("assessment", call["degree_audit"])
            self._assert_llm_artifacts(out_dir, runner.last_result)

            recommendations = self._load_json(out_dir / "recommendations.json")
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertTrue(recommendations["llm_advisory"]["applied"])
            self.assertEqual(
                recommendations["search_summary"]["ranking_policy"],
                "llm_advisory_v1",
            )
            self.assertIn(
                "llm_advisory_v1",
                json.dumps(recommendations["llm_advisory"]),
            )
            for version in recommendations["versions"]:
                self.assertNotIn("ANON9001-01", version["selected_course_ids"])
                self.assertEqual(version["campus_hard_violations"], [])
                self.assertIn("ranking_breakdown", version)
            detail_pages = sorted(out_dir.glob("version-*.html"))
            self.assertGreater(len(detail_pages), 0)
            for detail_page in detail_pages:
                self.assertIn(
                    'data-llm-advisory-state="applied"',
                    detail_page.read_text(encoding="utf-8"),
                )

    def test_provider_accepts_the_pro_model_and_forwards_it_exactly(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(root / "normalized.json", normalized_fixture())
            runner = FakeAdvisoryRunner()

            out_dir, exit_code, _, _ = self._run(
                root,
                "provider-pro",
                [
                    normalized,
                    "--llm-provider",
                    "deepseek",
                    "--llm-model",
                    "deepseek-v4-pro",
                ],
                runner,
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(runner.calls[0]["model"], "deepseek-v4-pro")
            self.assertTrue((out_dir / "llm-run-report.json").is_file())

    def test_offline_source_request_is_auditable_but_cannot_make_target_feasible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            catalog = self._write_json(
                root / "catalog.json",
                {"candidate_courses": [course(1), course(2), course(3)]},
            )
            request = self._write_json(
                root / "request.json",
                request_fixture(minimum=20, preferred=20, maximum=20),
            )
            bundle_payload = offline_bundle_fixture()
            bundle = self._write_json(root / "offline-bundle.json", bundle_payload)
            runner = FakeAdvisoryRunner()

            out_dir, exit_code, _, _ = self._run(
                root,
                "offline-infeasible",
                [
                    "--catalog",
                    catalog,
                    "--request",
                    request,
                    "--llm-advice",
                    bundle,
                    "--require-llm",
                ],
                runner,
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(len(runner.calls), 1)
            call = runner.calls[0]
            self.assertEqual(call["mode"], "offline")
            self.assertEqual(call["model"], "deepseek-v4-flash")
            self.assertEqual(call["offline_bundle"], bundle_payload)
            self._assert_llm_artifacts(out_dir, runner.last_result)

            report = self._load_json(out_dir / "input-report.json")
            recommendations = self._load_json(out_dir / "recommendations.json")
            self.assertEqual(report["run_mode"], "sources")
            self.assertEqual(recommendations["feasibility"]["status"], "infeasible")
            self.assertEqual(recommendations["versions"], [])
            self.assertTrue(recommendations["llm_advisory"]["applied"])
            self.assertEqual(list(out_dir.glob("version-*.html")), [])

    def test_non_strict_provider_failure_falls_back_in_cli_only_truncated_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            catalog = self._write_json(
                root / "large-catalog.json",
                {
                    "candidate_courses": [
                        course(index, credits=1)
                        for index in range(1, 71)
                    ]
                },
            )
            runner = FakeAdvisoryRunner(
                applied=False,
                reason_code="provider_failure",
            )

            out_dir, exit_code, _, _ = self._run(
                root,
                "fallback-truncated",
                [
                    "--catalog",
                    catalog,
                    "--target-credits",
                    "2",
                    "--campus",
                    "west",
                    "--conflict-policy",
                    "none",
                    "--llm-provider",
                    "deepseek",
                ],
                runner,
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(len(runner.calls), 1)
            self._assert_llm_artifacts(out_dir, runner.last_result)
            report = self._load_json(out_dir / "input-report.json")
            recommendations = self._load_json(out_dir / "recommendations.json")
            self.assertEqual(report["run_mode"], "sources")
            self.assertEqual(report["sources"]["request"]["format"], "cli")
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")
            self.assertTrue(recommendations["search_summary"]["candidate_truncated"])
            self.assertFalse(recommendations["llm_advisory"]["applied"])
            self.assertIn(
                "v0.4_deterministic",
                json.dumps(recommendations["llm_advisory"]),
            )
            self.assertNotIn("ranking_policy", recommendations["search_summary"])

    def test_require_llm_non_applied_result_creates_no_partial_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(root / "normalized.json", normalized_fixture())
            runner = FakeAdvisoryRunner(
                applied=False,
                reason_code="provider_failure",
            )

            out_dir, exit_code, stdout, stderr = self._run(
                root,
                "strict-failure",
                [
                    normalized,
                    "--llm-provider",
                    "deepseek",
                    "--require-llm",
                ],
                runner,
            )

            self.assertNotEqual(exit_code, 0)
            self.assertEqual(len(runner.calls), 1)
            self.assertFalse(out_dir.exists())
            self.assertEqual(stdout, "")
            self.assertIn(
                "reason=provider_failure; stage=none; "
                "detail=none; path=none",
                stderr,
            )

    def test_invalid_llm_cli_combinations_fail_before_runner_or_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(root / "normalized.json", normalized_fixture())
            bundle = self._write_json(
                root / "offline-bundle.json",
                offline_bundle_fixture(),
            )
            cases = {
                "provider-and-advice": [
                    normalized,
                    "--llm-provider",
                    "deepseek",
                    "--llm-advice",
                    bundle,
                ],
                "model-without-provider": [
                    normalized,
                    "--llm-model",
                    "deepseek-v4-pro",
                ],
                "model-with-offline": [
                    normalized,
                    "--llm-advice",
                    bundle,
                    "--llm-model",
                    "deepseek-v4-pro",
                ],
                "require-without-mode": [
                    normalized,
                    "--require-llm",
                ],
                "unknown-provider": [
                    normalized,
                    "--llm-provider",
                    "unapproved",
                ],
                "legacy-provider": [
                    normalized,
                    "--llm-provider",
                    "deepseek_official",
                ],
                "unknown-model": [
                    normalized,
                    "--llm-provider",
                    "deepseek",
                    "--llm-model",
                    "unapproved",
                ],
            }

            for name, arguments in cases.items():
                with self.subTest(case=name):
                    runner = FakeAdvisoryRunner()
                    out_dir, exit_code, _, _ = self._run(
                        root,
                        name,
                        arguments,
                        runner,
                    )
                    self.assertNotEqual(exit_code, 0)
                    self.assertEqual(runner.calls, [])
                    self.assertFalse(out_dir.exists())

    def test_public_process_advertises_only_deepseek_provider_value(self):
        help_result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                str(PIPELINE),
                "--help",
            ],
            cwd=SKILL_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--llm-provider {deepseek}", help_result.stdout)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(
                root / "normalized.json",
                normalized_fixture(),
            )
            out_dir, result = self._run_public(
                root,
                "legacy-provider",
                [
                    normalized,
                    "--llm-provider",
                    "deepseek_official",
                ],
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(out_dir.exists())
            self.assertIn("invalid choice", result.stderr)

    def test_public_process_disabled_and_fallback_outputs_are_compatible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(
                root / "normalized.json",
                normalized_fixture(),
            )
            malformed_bundle = root / "malformed-offline.json"
            malformed_bundle.write_text(
                SENSITIVE_FAILURE_TEXT,
                encoding="utf-8",
            )

            disabled_dir, disabled = self._run_public(
                root,
                "disabled-public",
                [normalized],
            )
            fallback_dir, fallback = self._run_public(
                root,
                "fallback-public",
                [
                    normalized,
                    "--llm-advice",
                    malformed_bundle,
                ],
            )

            self.assertEqual(disabled.returncode, 0, disabled.stderr)
            self.assertEqual(fallback.returncode, 0, fallback.stderr)
            self.assertFalse(
                set(LLM_ARTIFACTS) & self._output_names(disabled_dir)
            )
            self.assertTrue(
                set(LLM_ARTIFACTS).issubset(
                    self._output_names(fallback_dir)
                )
            )
            disabled_recommendations = self._load_json(
                disabled_dir / "recommendations.json"
            )
            fallback_recommendations = self._load_json(
                fallback_dir / "recommendations.json"
            )
            fallback_summary = fallback_recommendations.pop("llm_advisory")
            self.assertFalse(fallback_summary["applied"])
            self.assertEqual(
                fallback_summary["reason_codes"],
                ["contract_rejected", "v0_4_fallback"],
            )
            self.assertEqual(
                fallback_recommendations,
                disabled_recommendations,
            )
            run_report = self._load_json(
                fallback_dir / "llm-run-report.json"
            )
            self.assertEqual(run_report["reason_code"], "v0_4_fallback")
            self.assertEqual(
                run_report["reason_codes"],
                ["contract_rejected", "v0_4_fallback"],
            )
            public_text = (
                disabled.stdout
                + disabled.stderr
                + fallback.stdout
                + fallback.stderr
                + self._text_outputs(fallback_dir)
            ).casefold()
            for fragment in SENSITIVE_FAILURE_FRAGMENTS:
                self.assertNotIn(fragment, public_text)

    def test_public_process_strict_offline_failure_is_atomic_and_redacted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(
                root / "normalized.json",
                normalized_fixture(),
            )
            malformed_bundle = root / "malformed-offline.json"
            malformed_bundle.write_text(
                SENSITIVE_FAILURE_TEXT,
                encoding="utf-8",
            )

            out_dir, result = self._run_public(
                root,
                "strict-offline-public",
                [
                    normalized,
                    "--llm-advice",
                    malformed_bundle,
                    "--require-llm",
                ],
            )

            self.assertEqual(result.returncode, 1)
            self.assertFalse(out_dir.exists())
            self.assertEqual(result.stdout, "")
            self.assertEqual(
                result.stderr,
                "ERROR: required LLM advisory was not applied "
                "(reason=contract_rejected; stage=none; "
                "detail=none; path=none)\n",
            )
            combined = (result.stdout + result.stderr).casefold()
            self.assertEqual(
                sum(
                    combined.count(f"reason={code}")
                    for code in run_pipeline.LLM_ERROR_REASON_CODES
                ),
                1,
            )
            for fragment in SENSITIVE_FAILURE_FRAGMENTS:
                self.assertNotIn(fragment, combined)

    def _run(self, root, name, arguments, runner):
        out_dir = root / name
        stdout = io.StringIO()
        stderr = io.StringIO()
        argv = [
            *(str(argument) for argument in arguments),
            "--skip-paike",
            "--out-dir",
            str(out_dir),
        ]
        with redirect_stdout(stdout), redirect_stderr(stderr):
            exit_code = run_pipeline.main(
                argv,
                advisory_runner=runner,
            )
        return out_dir, exit_code, stdout.getvalue(), stderr.getvalue()

    def _run_public(self, root, name, arguments):
        out_dir = root / name
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                str(PIPELINE),
                *(str(argument) for argument in arguments),
                "--skip-paike",
                "--out-dir",
                str(out_dir),
            ],
            cwd=SKILL_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        return out_dir, result

    def _assert_llm_artifacts(self, out_dir, advisory_result):
        self.assertTrue(set(LLM_ARTIFACTS).issubset(self._output_names(out_dir)))
        for filename, result_key in LLM_ARTIFACTS.items():
            with self.subTest(artifact=filename):
                self.assertEqual(
                    self._load_json(out_dir / filename),
                    advisory_result[result_key],
                )

    @staticmethod
    def _write_json(path, payload):
        Path(path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return Path(path)

    @staticmethod
    def _load_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    @staticmethod
    def _output_names(out_dir):
        return {path.name for path in Path(out_dir).iterdir()}

    @staticmethod
    def _text_outputs(out_dir):
        return "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(Path(out_dir).iterdir())
            if path.is_file() and path.suffix in {".html", ".json"}
        )


if __name__ == "__main__":
    unittest.main()

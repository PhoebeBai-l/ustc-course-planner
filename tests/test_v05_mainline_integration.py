import copy
import html
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = SKILL_ROOT / "tests"
PIPELINE = SKILL_ROOT / "scripts" / "run_pipeline.py"
sys.path.insert(0, str(TESTS_ROOT))

import v05_llm_fixture_factory as fixture_factory
from test_v05_e2e import (
    LLM_ARTIFACTS,
    SENSITIVE_FAILURE_FRAGMENTS,
    SENSITIVE_FAILURE_TEXT,
    normalized_fixture,
)


BASE_OUTPUTS = {
    "degree_audit.json",
    "input-report.json",
    "normalized_with_paike.json",
    "recommendation-summary.html",
    "recommendations.json",
}
ESCAPING_MARKER = 'Compare <anonymous> & "bounded" catalog evidence.'


class V05PublicMainlineIntegrationTests(unittest.TestCase):
    def test_legacy_positional_disabled_public_cli_keeps_v04_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = self._write_json(
                root / "normalized.json",
                normalized_fixture(),
            )

            out_dir, result = self._run_public(
                root,
                "legacy-positional-disabled",
                [normalized],
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            report = self._load_json(out_dir / "input-report.json")
            recommendations = self._load_json(
                out_dir / "recommendations.json"
            )
            self.assertEqual(report["run_mode"], "normalized")
            self.assertNotIn("llm_advisory", recommendations)
            self.assertNotIn(
                "ranking_policy",
                recommendations["search_summary"],
            )
            self._assert_output_collection(
                out_dir,
                recommendations,
                llm_attempted=False,
                resolved_request=False,
            )
            summary = (out_dir / "recommendation-summary.html").read_text(
                encoding="utf-8"
            )
            self.assertNotIn("data-llm-advisory-state=", summary)
            for page in sorted(out_dir.glob("version-*.html")):
                self.assertNotIn(
                    "data-llm-advisory-state=",
                    page.read_text(encoding="utf-8"),
                )

    def test_sources_request_offline_applied_public_cli_is_consistent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture_dir = root / "fixtures"
            fixture_dir.mkdir()
            fixture_factory.write_fixture_set(fixture_dir)
            offline_bundle = fixture_factory.offline_bundle_normal()
            for preference in offline_bundle["advice"]["course_preferences"]:
                preference["reasons"][0]["message"] = ESCAPING_MARKER
            bundle_path = self._write_json(
                fixture_dir / "offline-bundle-mainline.json",
                offline_bundle,
            )

            out_dir, result = self._run_public(
                root,
                "sources-request-offline",
                [
                    "--catalog",
                    fixture_dir / "catalog.xlsx",
                    "--request",
                    fixture_dir / "request-normal.json",
                    "--training-plan",
                    fixture_dir / "training-plan.json",
                    "--llm-advice",
                    bundle_path,
                    "--require-llm",
                ],
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            report = self._load_json(out_dir / "input-report.json")
            resolved_request = self._load_json(
                out_dir / "resolved-request.json"
            )
            recommendations = self._load_json(
                out_dir / "recommendations.json"
            )
            self.assertEqual(report["run_mode"], "sources")
            self.assertEqual(
                report["sources"]["request"]["format"],
                "json",
            )
            self.assertEqual(
                resolved_request["student_profile"]["planning_term"],
                "2099-fall",
            )
            self.assertEqual(
                self._load_json(out_dir / "llm-intent.json"),
                offline_bundle["intent"],
            )
            self.assertEqual(
                self._load_json(out_dir / "llm-advice.json"),
                offline_bundle["advice"],
            )
            self.assertEqual(
                self._load_json(out_dir / "catalog-digest.json")[
                    "section_count"
                ],
                len(fixture_factory.CATALOG_ROWS) - 1,
            )
            match_report = self._load_json(
                out_dir / "llm-match-report.json"
            )
            self.assertTrue(
                {
                    fixture_factory.CATALOG_REFS["SYN2001"],
                    fixture_factory.CATALOG_REFS["SYN3001"],
                }.issubset(set(match_report["candidate_catalog_refs"]))
            )
            self._assert_output_collection(
                out_dir,
                recommendations,
                llm_attempted=True,
                resolved_request=True,
            )
            self._assert_advisory_consistency(
                out_dir,
                recommendations,
                applied=True,
                status="completed",
                reason_codes=["completed"],
                provider="offline",
                model="deepseek-v4-flash",
            )

            advisory = recommendations["llm_advisory"]
            self.assertTrue(advisory["advice_by_course_id"])
            summary_html = (
                out_dir / "recommendation-summary.html"
            ).read_text(encoding="utf-8")
            escaped_marker = html.escape(ESCAPING_MARKER)
            self.assertIn(escaped_marker, summary_html)
            self.assertNotIn(ESCAPING_MARKER, summary_html)
            for course_id, advice in advisory[
                "advice_by_course_id"
            ].items():
                self.assertIn(
                    f'data-course-id="{html.escape(course_id)}"',
                    summary_html,
                )
                for reason in advice["reasons"]:
                    for evidence_ref in reason["evidence_refs"]:
                        self.assertIn(
                            f"<code>{html.escape(evidence_ref)}</code>",
                            summary_html,
                        )

            advised_version_count = 0
            for index, version in enumerate(
                recommendations["versions"],
                start=1,
            ):
                page_html = (
                    out_dir / f"version-{index:03d}.html"
                ).read_text(encoding="utf-8")
                selected_ids = {
                    str(course.get("id") or "")
                    for course in version.get("courses", [])
                    if isinstance(course, dict)
                }
                selected_advice = selected_ids & set(
                    advisory["advice_by_course_id"]
                )
                if selected_advice:
                    advised_version_count += 1
                    self.assertIn(escaped_marker, page_html)
                    self.assertNotIn(ESCAPING_MARKER, page_html)
                    for course_id in selected_advice:
                        self.assertIn(
                            f'data-course-id="{html.escape(course_id)}"',
                            page_html,
                        )
            self.assertGreater(advised_version_count, 0)

    def test_cli_only_public_fallback_matches_disabled_and_strict_is_atomic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture_dir = root / "fixtures"
            fixture_dir.mkdir()
            fixture_factory.write_fixture_set(fixture_dir)
            malformed_bundle = root / "malformed-offline.json"
            malformed_bundle.write_text(
                SENSITIVE_FAILURE_TEXT,
                encoding="utf-8",
            )
            cli_only_arguments = [
                "--catalog",
                fixture_dir / "catalog.xlsx",
                "--target-credits",
                "4",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
            ]

            disabled_dir, disabled = self._run_public(
                root,
                "cli-only-disabled",
                cli_only_arguments,
            )
            fallback_dir, fallback = self._run_public(
                root,
                "cli-only-fallback",
                [
                    *cli_only_arguments,
                    "--llm-advice",
                    malformed_bundle,
                ],
            )
            strict_dir, strict = self._run_public(
                root,
                "cli-only-strict",
                [
                    *cli_only_arguments,
                    "--llm-advice",
                    malformed_bundle,
                    "--require-llm",
                ],
            )

            self.assertEqual(disabled.returncode, 0, disabled.stderr)
            self.assertEqual(fallback.returncode, 0, fallback.stderr)
            self.assertEqual(disabled.stderr, "")
            self.assertEqual(fallback.stderr, "")
            disabled_report = self._load_json(
                disabled_dir / "input-report.json"
            )
            fallback_report = self._load_json(
                fallback_dir / "input-report.json"
            )
            for report in (disabled_report, fallback_report):
                self.assertEqual(report["run_mode"], "sources")
                self.assertEqual(
                    report["sources"]["request"]["format"],
                    "cli",
                )

            disabled_recommendations = self._load_json(
                disabled_dir / "recommendations.json"
            )
            fallback_recommendations = self._load_json(
                fallback_dir / "recommendations.json"
            )
            deterministic_fallback = copy.deepcopy(
                fallback_recommendations
            )
            fallback_advisory = deterministic_fallback.pop("llm_advisory")
            self.assertEqual(
                deterministic_fallback,
                disabled_recommendations,
            )
            self.assertFalse(fallback_advisory["applied"])
            self._assert_output_collection(
                disabled_dir,
                disabled_recommendations,
                llm_attempted=False,
                resolved_request=True,
            )
            self._assert_output_collection(
                fallback_dir,
                fallback_recommendations,
                llm_attempted=True,
                resolved_request=True,
            )
            self._assert_advisory_consistency(
                fallback_dir,
                fallback_recommendations,
                applied=False,
                status="fallback",
                reason_codes=[
                    "contract_rejected",
                    "v0_4_fallback",
                ],
                provider="offline",
                model="deepseek-v4-flash",
            )

            run_report = self._load_json(
                fallback_dir / "llm-run-report.json"
            )
            self.assertEqual(
                run_report["reason_code"],
                "v0_4_fallback",
            )
            self.assertEqual(
                self._load_json(fallback_dir / "catalog-digest.json"),
                {},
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

            self.assertEqual(strict.returncode, 1)
            self.assertFalse(strict_dir.exists())
            self.assertEqual(strict.stdout, "")
            self.assertEqual(
                strict.stderr,
                "ERROR: required LLM advisory was not applied "
                "(reason=contract_rejected; stage=none; "
                "detail=none; path=none)\n",
            )
            strict_text = (strict.stdout + strict.stderr).casefold()
            for fragment in SENSITIVE_FAILURE_FRAGMENTS:
                self.assertNotIn(fragment, strict_text)

    def _assert_output_collection(
        self,
        out_dir,
        recommendations,
        *,
        llm_attempted,
        resolved_request,
    ):
        expected = set(BASE_OUTPUTS)
        if resolved_request:
            expected.add("resolved-request.json")
        if llm_attempted:
            expected.update(LLM_ARTIFACTS)
        expected.update(
            f"version-{index:03d}.html"
            for index in range(1, len(recommendations["versions"]) + 1)
        )
        self.assertEqual(
            {path.name for path in Path(out_dir).iterdir()},
            expected,
        )

    def _assert_advisory_consistency(
        self,
        out_dir,
        recommendations,
        *,
        applied,
        status,
        reason_codes,
        provider,
        model,
    ):
        run_report = self._load_json(
            Path(out_dir) / "llm-run-report.json"
        )
        advisory = recommendations["llm_advisory"]
        self.assertEqual(advisory["applied"], applied)
        self.assertEqual(advisory["status"], status)
        self.assertEqual(advisory["reason_codes"], reason_codes)
        self.assertEqual(advisory["provider"], provider)
        self.assertEqual(advisory["model"], model)
        self.assertEqual(
            advisory["ranking_policy"],
            run_report["ranking_policy"],
        )
        self.assertEqual(
            advisory["reason_codes"],
            run_report["reason_codes"],
        )
        self.assertEqual(
            advisory["provider"],
            run_report.get("provider")
            or run_report.get("provider_alias"),
        )
        self.assertEqual(
            advisory["model"],
            run_report.get("model") or run_report.get("model_alias"),
        )
        if applied:
            self.assertEqual(
                recommendations["search_summary"]["ranking_policy"],
                advisory["ranking_policy"],
            )
        else:
            self.assertNotIn(
                "ranking_policy",
                recommendations["search_summary"],
            )

        application_state = "applied" if applied else "degraded"
        page_paths = [
            Path(out_dir) / "recommendation-summary.html",
            *sorted(Path(out_dir).glob("version-*.html")),
        ]
        self.assertEqual(
            len(page_paths) - 1,
            len(recommendations["versions"]),
        )
        for page_path in page_paths:
            with self.subTest(page=page_path.name):
                page_html = page_path.read_text(encoding="utf-8")
                self.assertIn(
                    f'data-llm-advisory-state="{application_state}"',
                    page_html,
                )
                self.assertIn(
                    f"<code>{html.escape(status)}</code>",
                    page_html,
                )
                self.assertIn(
                    f"<code>{html.escape(provider)}</code>",
                    page_html,
                )
                self.assertIn(
                    f"<code>{html.escape(model)}</code>",
                    page_html,
                )
                self.assertIn(
                    f"<code>{html.escape(advisory['ranking_policy'])}</code>",
                    page_html,
                )
                for reason_code in reason_codes:
                    self.assertIn(
                        f"<code>{html.escape(reason_code)}</code>",
                        page_html,
                    )

    def _run_public(self, root, name, arguments):
        out_dir = Path(root) / name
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
            env=self._subprocess_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        return out_dir, result

    @staticmethod
    def _subprocess_env():
        environment = {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
        for name in (
            "COMSPEC",
            "SYSTEMDRIVE",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
        ):
            value = os.environ.get(name)
            if value:
                environment[name] = value
        return environment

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
    def _text_outputs(out_dir):
        return "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(Path(out_dir).iterdir())
            if path.is_file() and path.suffix in {".html", ".json"}
        )


if __name__ == "__main__":
    unittest.main()

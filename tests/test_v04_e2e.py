import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v04-e2e"
PIPELINE = SKILL_ROOT / "scripts" / "run_pipeline.py"

sys.path.insert(0, str(SKILL_ROOT / "tests"))

import v04_fixture_factory


class V04FixtureAcceptanceTests(unittest.TestCase):
    def test_fixture_set_is_exact_deterministic_anonymous_and_self_contained(self):
        expected = set(v04_fixture_factory.FIXTURE_BUILDERS)
        self.assertEqual({path.name for path in FIXTURES.iterdir()}, expected)
        rendered = v04_fixture_factory.fixture_bytes()

        for name in sorted(expected):
            with self.subTest(fixture=name):
                raw = (FIXTURES / name).read_bytes()
                self.assertEqual(raw, rendered[name])
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertNotIn(b"\r\n", raw)
                text = raw.decode("utf-8")
                self.assertIn("anonymous", text.casefold())
                for forbidden in (
                    "student_id",
                    "student_number",
                    "identity_number",
                    "gpa",
                    "phone",
                    "email",
                ):
                    self.assertNotIn(forbidden, text.casefold())

        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / "first"
            second = Path(temporary) / "second"
            first.mkdir()
            second.mkdir()
            v04_fixture_factory.write_fixture_set(first)
            v04_fixture_factory.write_fixture_set(second)
            self.assertEqual(
                {path.name: path.read_bytes() for path in first.iterdir()},
                {path.name: path.read_bytes() for path in second.iterdir()},
            )


class V04BlackBoxEndToEndTests(unittest.TestCase):
    def test_cli_only_exact_target_west_no_conflicts_is_feasible(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "exact",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-credits",
                "4",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
            )

            self._assert_success(result)
            recommendations = self._assert_feasible_output(out_dir)
            resolved = self._load_json(out_dir / "resolved-request.json")
            report = self._load_json(out_dir / "input-report.json")
            normalized = self._load_json(out_dir / "normalized_with_paike.json")

            self.assertEqual(
                resolved["settings"]["target_credits"],
                {"min": 4, "preferred": 4, "max": 4},
            )
            self.assertFalse(resolved["settings"]["allow_conflicts"])
            self.assertEqual(resolved["constraints"]["allowed_campuses"], ["west"])
            self.assertIsNone(report["sources"]["request"]["path"])
            self.assertEqual(report["sources"]["request"]["format"], "cli")
            self.assertEqual(normalized["constraints"]["allowed_campuses"], ["west"])
            self.assertTrue(recommendations["versions"])
            for version in recommendations["versions"]:
                self.assertEqual(version["total_credits"], 4)
                self.assertEqual(version["conflicts"], [])
                selected = set(version["selected_course_ids"])
                for course in normalized["candidate_courses"]:
                    if course["id"] in selected:
                        self.assertEqual(course["campus"], "west")

    def test_cli_only_target_range_uses_min_preferred_and_max(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "range",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-min",
                "2",
                "--target-preferred",
                "4",
                "--target-max",
                "6",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
            )

            self._assert_success(result)
            recommendations = self._assert_feasible_output(out_dir)
            resolved = self._load_json(out_dir / "resolved-request.json")
            self.assertEqual(
                resolved["settings"]["target_credits"],
                {"min": 2, "preferred": 4, "max": 6},
            )
            self.assertEqual(recommendations["versions"][0]["total_credits"], 4)
            for version in recommendations["versions"]:
                self.assertGreaterEqual(version["total_credits"], 2)
                self.assertLessEqual(version["total_credits"], 6)

    def test_request_file_direct_overrides_are_resolved_and_reported_in_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "overrides",
                "--catalog",
                FIXTURES / "catalog.json",
                "--request",
                FIXTURES / "request-overrides.json",
                "--target-credits",
                "4",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
            )

            self._assert_success(result)
            self._assert_feasible_output(out_dir)
            resolved = self._load_json(out_dir / "resolved-request.json")
            report = self._load_json(out_dir / "input-report.json")
            request_source = report["sources"]["request"]

            self.assertEqual(
                resolved["settings"]["target_credits"],
                {"min": 4, "preferred": 4, "max": 4},
            )
            self.assertFalse(resolved["settings"]["allow_conflicts"])
            self.assertEqual(resolved["constraints"]["allowed_campuses"], ["west"])
            self.assertEqual(
                request_source["path"],
                str((FIXTURES / "request-overrides.json").resolve()),
            )
            self.assertEqual(request_source["format"], "json")
            self.assertEqual(
                request_source["overrides"],
                [
                    "settings.target_credits",
                    "constraints.allowed_campuses",
                    "settings.allow_conflicts",
                    "constraints.max_conflict_units",
                    "constraints.max_simultaneous_overlaps",
                ],
            )

    def test_pure_v03_request_file_source_mode_remains_successful(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "legacy-request",
                "--catalog",
                FIXTURES / "catalog.json",
                "--request",
                FIXTURES / "request-legacy.json",
            )

            self._assert_success(result)
            self._assert_feasible_output(out_dir)
            resolved = self._load_json(out_dir / "resolved-request.json")
            report = self._load_json(out_dir / "input-report.json")
            expected = self._load_json(FIXTURES / "request-legacy.json")
            self.assertEqual(resolved, expected)
            self.assertEqual(report["run_mode"], "sources")
            self.assertEqual(
                report["sources"]["request"].get("overrides", []),
                [],
            )

    def test_old_positional_normalized_mode_remains_successful(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "normalized",
                FIXTURES / "normalized.json",
                "--limit",
                "2",
            )

            self._assert_success(result)
            self._assert_feasible_output(out_dir)
            report = self._load_json(out_dir / "input-report.json")
            self.assertEqual(report["run_mode"], "normalized")
            self.assertFalse((out_dir / "resolved-request.json").exists())

    def test_exact_target_and_range_are_mutually_exclusive_without_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "mixed-target",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-credits",
                "4",
                "--target-min",
                "2",
            )

            self._assert_rejected_without_output(out_dir, result)

    def test_missing_target_without_request_is_rejected_without_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "missing-target",
                "--catalog",
                FIXTURES / "catalog.json",
            )

            self._assert_rejected_without_output(out_dir, result)

    def test_negative_and_inverted_targets_are_rejected_without_output(self):
        cases = {
            "negative": ("--target-min", "-1", "--target-max", "4"),
            "inverted": (
                "--target-min",
                "6",
                "--target-preferred",
                "4",
                "--target-max",
                "5",
            ),
        }
        with tempfile.TemporaryDirectory() as temporary:
            for name, arguments in cases.items():
                with self.subTest(case=name):
                    out_dir, result = self._run(
                        temporary,
                        name,
                        "--catalog",
                        FIXTURES / "catalog.json",
                        *arguments,
                    )
                    self._assert_rejected_without_output(out_dir, result)

    def test_include_exclude_intersection_is_rejected_without_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "intersection",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-credits",
                "4",
                "--must-include",
                "ANON0001-01",
                "--must-exclude",
                "ANON0001-01",
            )

            self._assert_rejected_without_output(out_dir, result)

    def test_valid_infeasible_run_keeps_diagnostics_without_version_files_or_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "infeasible",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-credits",
                "20",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
            )

            self._assert_success(result)
            required = {
                "resolved-request.json",
                "input-report.json",
                "normalized_with_paike.json",
                "degree_audit.json",
                "recommendations.json",
                "recommendation-summary.html",
            }
            self.assertTrue(
                required.issubset({path.name for path in out_dir.iterdir()})
            )
            recommendations = self._load_json(out_dir / "recommendations.json")
            summary = (out_dir / "recommendation-summary.html").read_text(
                encoding="utf-8"
            )
            self.assertEqual(recommendations["feasibility"]["status"], "infeasible")
            self.assertEqual(recommendations["versions"], [])
            self.assertEqual(list(out_dir.glob("version-*.html")), [])
            self.assertEqual(list(out_dir.glob("version-*.png")), [])
            self.assertNotRegex(summary, r'href="version-\d{3}\.html"')

    def test_feasible_summary_version_links_resolve_to_actual_html(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir, result = self._run(
                temporary,
                "links",
                "--catalog",
                FIXTURES / "catalog.json",
                "--target-credits",
                "4",
                "--campus",
                "west",
                "--conflict-policy",
                "none",
                "--limit",
                "3",
            )

            self._assert_success(result)
            recommendations = self._load_json(out_dir / "recommendations.json")
            summary = (out_dir / "recommendation-summary.html").read_text(
                encoding="utf-8"
            )
            links = re.findall(r'href="(version-\d{3}\.html)"', summary)
            version_files = sorted(path.name for path in out_dir.glob("version-*.html"))
            self.assertEqual(links, version_files)
            self.assertEqual(len(version_files), len(recommendations["versions"]))
            self.assertTrue(version_files)
            for filename in links:
                self.assertTrue((out_dir / filename).is_file())

    def _run(self, temporary, name, *arguments):
        out_dir = Path(temporary) / name
        environment = os.environ.copy()
        environment.update(
            {
                "PYTHONDONTWRITEBYTECODE": "1",
                "NO_PROXY": "",
                "no_proxy": "",
                "HTTP_PROXY": "http://127.0.0.1:9",
                "HTTPS_PROXY": "http://127.0.0.1:9",
                "ALL_PROXY": "http://127.0.0.1:9",
                "http_proxy": "http://127.0.0.1:9",
                "https_proxy": "http://127.0.0.1:9",
                "all_proxy": "http://127.0.0.1:9",
            }
        )
        command = [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            str(PIPELINE),
            "--skip-paike",
            *(str(argument) for argument in arguments),
            "--out-dir",
            str(out_dir),
        ]
        self.assertIn("-B", command)
        self.assertIn("--skip-paike", command)
        result = subprocess.run(
            command,
            cwd=SKILL_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
        )
        return out_dir, result

    def _assert_success(self, result):
        self.assertEqual(
            result.returncode,
            0,
            msg=(
                f"command failed with {result.returncode}\n"
                f"stdout:\n{result.stdout}\n"
                f"stderr:\n{result.stderr}"
            ),
        )

    def _assert_feasible_output(self, out_dir):
        required = {
            "input-report.json",
            "normalized_with_paike.json",
            "degree_audit.json",
            "recommendations.json",
            "recommendation-summary.html",
        }
        self.assertTrue(required.issubset({path.name for path in out_dir.iterdir()}))
        recommendations = self._load_json(out_dir / "recommendations.json")
        self.assertEqual(recommendations["feasibility"]["status"], "feasible")
        self.assertTrue(recommendations["versions"])
        return recommendations

    def _assert_rejected_without_output(self, out_dir, result):
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"unexpected success\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertFalse(out_dir.exists())

    @staticmethod
    def _load_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

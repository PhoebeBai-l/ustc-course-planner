import argparse
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import request_cli
import run_pipeline


FIXTURES = SKILL_ROOT / "tests" / "fixtures" / "v03-e2e"
CATALOG = FIXTURES / "catalog.json"
REQUEST = FIXTURES / "request-feasible.json"
NORMALIZED = SKILL_ROOT / "tests" / "fixtures" / "sample_input.json"


class RequestCLITests(unittest.TestCase):
    def test_cli_only_exact_target_repeated_flags_and_default_conflicts(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "out"
            exit_code = self._run(
                "--catalog",
                str(CATALOG),
                "--target-credits",
                "6",
                "--campus",
                "west",
                "--campus",
                "remote",
                "--must-include",
                "SYN1001-01",
                "--must-include",
                "SYN1002-01",
                "--must-exclude",
                "SYN1004-01",
                "--out-dir",
                str(out_dir),
            )

            self.assertEqual(exit_code, 0)
            resolved = self._load(out_dir / "resolved-request.json")
            self.assertEqual(
                resolved,
                {
                    "settings": {
                        "target_credits": {
                            "min": 6,
                            "preferred": 6,
                            "max": 6,
                        },
                        "allow_conflicts": False,
                    },
                    "constraints": {
                        "allowed_campuses": ["west", "remote"],
                        "must_include": ["SYN1001-01", "SYN1002-01"],
                        "must_exclude": ["SYN1004-01"],
                        "max_conflict_units": 0,
                        "max_simultaneous_overlaps": 0,
                    },
                },
            )
            report = self._load(out_dir / "input-report.json")
            self.assertEqual(report["schema_version"], "1.0")
            self.assertEqual(
                {
                    key: report["sources"]["request"][key]
                    for key in ("path", "format", "provided")
                },
                {"path": None, "format": "cli", "provided": True},
            )
            self.assertNotIn("overrides", report["sources"]["request"])
            recommendations = self._load(out_dir / "recommendations.json")
            self.assertEqual(recommendations["feasibility"]["status"], "feasible")

    def test_cli_only_range_target_and_explicit_allow_conflicts(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "out"
            exit_code = self._run(
                "--catalog",
                str(CATALOG),
                "--target-min",
                "4",
                "--target-preferred",
                "6",
                "--target-max",
                "8",
                "--conflict-policy",
                "allow",
                "--out-dir",
                str(out_dir),
            )

            self.assertEqual(exit_code, 0)
            resolved = self._load(out_dir / "resolved-request.json")
            self.assertEqual(
                resolved["settings"]["target_credits"],
                {"min": 4, "preferred": 6, "max": 8},
            )
            self.assertTrue(resolved["settings"]["allow_conflicts"])
            self.assertNotIn(
                "max_conflict_units",
                resolved["constraints"],
            )
            self.assertNotIn(
                "max_simultaneous_overlaps",
                resolved["constraints"],
            )

    def test_request_overlay_replaces_groups_preserves_fields_and_orders_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            request_path = temporary_path / "request.json"
            request = self._load(REQUEST)
            request["settings"]["unchanged_setting"] = "kept"
            request["constraints"].update(
                {
                    "must_include": ["OLD-INCLUDE"],
                    "must_exclude": ["OLD-EXCLUDE"],
                    "allowed_campuses": ["east"],
                    "max_conflict_units": 7,
                    "max_simultaneous_overlaps": 2,
                    "desired_free_days": [7],
                }
            )
            request_path.write_text(
                json.dumps(request, ensure_ascii=False),
                encoding="utf-8",
            )
            out_dir = temporary_path / "out"

            exit_code = self._run(
                "--catalog",
                str(CATALOG),
                "--request",
                str(request_path),
                "--must-exclude",
                "SYN1004-01",
                "--target-min",
                "4",
                "--target-max",
                "8",
                "--campus",
                "west",
                "--must-include",
                "SYN1001-01",
                "--conflict-policy",
                "allow",
                "--out-dir",
                str(out_dir),
            )

            self.assertEqual(exit_code, 0)
            resolved = self._load(out_dir / "resolved-request.json")
            self.assertEqual(
                resolved["settings"]["target_credits"],
                {"min": 4, "preferred": None, "max": 8},
            )
            self.assertEqual(
                resolved["settings"]["unchanged_setting"],
                "kept",
            )
            self.assertTrue(resolved["settings"]["allow_conflicts"])
            self.assertEqual(
                resolved["constraints"]["allowed_campuses"],
                ["west"],
            )
            self.assertEqual(
                resolved["constraints"]["must_include"],
                ["SYN1001-01"],
            )
            self.assertEqual(
                resolved["constraints"]["must_exclude"],
                ["SYN1004-01"],
            )
            self.assertEqual(
                resolved["constraints"]["desired_free_days"],
                [7],
            )
            self.assertNotIn(
                "max_conflict_units",
                resolved["constraints"],
            )
            self.assertNotIn(
                "max_simultaneous_overlaps",
                resolved["constraints"],
            )
            source = self._load(out_dir / "input-report.json")["sources"][
                "request"
            ]
            self.assertEqual(source["path"], str(request_path.resolve()))
            self.assertEqual(source["format"], "json")
            self.assertEqual(
                source["overrides"],
                [
                    "constraints.must_exclude",
                    "settings.target_credits",
                    "constraints.allowed_campuses",
                    "constraints.must_include",
                    "settings.allow_conflicts",
                    "constraints.max_conflict_units",
                    "constraints.max_simultaneous_overlaps",
                ],
            )

    def test_omitted_conflict_policy_preserves_request_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            request_path = Path(temporary) / "request.json"
            request = self._load(REQUEST)
            request["settings"]["allow_conflicts"] = True
            request["constraints"]["max_conflict_units"] = 5
            request["constraints"]["max_simultaneous_overlaps"] = 2
            request_path.write_text(json.dumps(request), encoding="utf-8")
            args = self._parse_request_args(
                "--request",
                str(request_path),
                "--campus",
                "west",
            )

            resolution = request_cli.resolve_request(args)

            self.assertTrue(resolution.request["settings"]["allow_conflicts"])
            self.assertEqual(
                resolution.request["constraints"]["max_conflict_units"],
                5,
            )
            self.assertEqual(
                resolution.request["constraints"][
                    "max_simultaneous_overlaps"
                ],
                2,
            )
            self.assertEqual(
                resolution.source_entry["overrides"],
                ["constraints.allowed_campuses"],
            )

    def test_direct_target_replaces_an_invalid_file_target_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            request_path = temporary_path / "request.json"
            request_path.write_text(
                json.dumps(
                    {
                        "student_profile": {"planning_term": "2030秋"},
                        "settings": {"target_credits": {}},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            out_dir = temporary_path / "out"

            exit_code = self._run(
                "--catalog",
                str(CATALOG),
                "--request",
                str(request_path),
                "--target-credits",
                "4",
                "--out-dir",
                str(out_dir),
            )

            self.assertEqual(exit_code, 0)
            self.assertEqual(
                self._load(out_dir / "resolved-request.json")["settings"][
                    "target_credits"
                ],
                {"min": 4, "preferred": 4, "max": 4},
            )

    def test_request_file_only_and_positional_modes_remain_compatible(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            source_out = temporary_path / "source"
            normalized_out = temporary_path / "normalized"

            source_exit = self._run(
                "--catalog",
                str(CATALOG),
                "--request",
                str(REQUEST),
                "--out-dir",
                str(source_out),
            )
            normalized_exit = self._run(
                str(NORMALIZED),
                "--out-dir",
                str(normalized_out),
            )

            self.assertEqual(source_exit, 0)
            self.assertEqual(normalized_exit, 0)
            self.assertEqual(
                self._load(source_out / "resolved-request.json"),
                self._load(REQUEST),
            )
            source_entry = self._load(source_out / "input-report.json")[
                "sources"
            ]["request"]
            self.assertEqual(source_entry["path"], str(REQUEST.resolve()))
            self.assertNotIn("overrides", source_entry)
            self.assertFalse(
                (normalized_out / "resolved-request.json").exists()
            )
            self.assertEqual(
                self._load(normalized_out / "input-report.json")["run_mode"],
                "normalized",
            )

    def test_valid_infeasible_cli_result_exits_zero(self):
        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "out"
            exit_code = self._run(
                "--catalog",
                str(CATALOG),
                "--target-credits",
                "20",
                "--out-dir",
                str(out_dir),
            )

            self.assertEqual(exit_code, 0)
            recommendations = self._load(out_dir / "recommendations.json")
            self.assertEqual(
                recommendations["feasibility"]["status"],
                "infeasible",
            )
            self.assertEqual(recommendations["versions"], [])
            self.assertTrue((out_dir / "resolved-request.json").is_file())

    def test_cli_usage_errors_exit_two_without_output(self):
        cases = {
            "exact-plus-range": (
                "--target-credits",
                "6",
                "--target-min",
                "4",
            ),
            "negative": ("--target-credits", "-1"),
            "nan": ("--target-credits", "nan"),
            "infinite": ("--target-credits", "inf"),
            "inverted-min-preferred": (
                "--target-min",
                "8",
                "--target-preferred",
                "6",
            ),
            "inverted-preferred-max": (
                "--target-preferred",
                "8",
                "--target-max",
                "6",
            ),
            "inverted-min-max": (
                "--target-min",
                "8",
                "--target-max",
                "6",
            ),
            "include-exclude-overlap": (
                "--target-credits",
                "6",
                "--must-include",
                "SYN1001-01",
                "--must-exclude",
                "SYN1001-01",
            ),
        }
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            for name, arguments in cases.items():
                with self.subTest(case=name):
                    out_dir = temporary_path / name
                    exit_code = self._run(
                        "--catalog",
                        str(CATALOG),
                        *arguments,
                        "--out-dir",
                        str(out_dir),
                    )
                    self.assertEqual(exit_code, 2)
                    self.assertFalse(out_dir.exists())

            missing_target_out = temporary_path / "missing-target"
            self.assertEqual(
                self._run(
                    "--catalog",
                    str(CATALOG),
                    "--out-dir",
                    str(missing_target_out),
                ),
                2,
            )
            self.assertFalse(missing_target_out.exists())

            missing_catalog_out = temporary_path / "missing-catalog"
            self.assertEqual(
                self._run(
                    "--target-credits",
                    "6",
                    "--out-dir",
                    str(missing_catalog_out),
                ),
                2,
            )
            self.assertFalse(missing_catalog_out.exists())

            positional_mixed_out = temporary_path / "positional-mixed"
            self.assertEqual(
                self._run(
                    str(NORMALIZED),
                    "--target-credits",
                    "6",
                    "--out-dir",
                    str(positional_mixed_out),
                ),
                2,
            )
            self.assertFalse(positional_mixed_out.exists())

    def test_request_and_io_errors_exit_one_without_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            invalid_request = temporary_path / "invalid-request.json"
            invalid_request.write_text(
                json.dumps(
                    {
                        "settings": {
                            "target_credits": {
                                "min": 4,
                                "preferred": 6,
                                "max": float("inf"),
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            invalid_out = temporary_path / "invalid-out"
            self.assertEqual(
                self._run(
                    "--catalog",
                    str(CATALOG),
                    "--request",
                    str(invalid_request),
                    "--out-dir",
                    str(invalid_out),
                ),
                1,
            )
            self.assertFalse(invalid_out.exists())

            missing_out = temporary_path / "missing-out"
            self.assertEqual(
                self._run(
                    "--catalog",
                    str(CATALOG),
                    "--request",
                    str(temporary_path / "missing-request.json"),
                    "--out-dir",
                    str(missing_out),
                ),
                1,
            )
            self.assertFalse(missing_out.exists())

    @staticmethod
    def _parse_request_args(*arguments):
        parser = argparse.ArgumentParser()
        parser.add_argument("--request")
        request_cli.add_request_arguments(parser)
        return parser.parse_args(arguments)

    @staticmethod
    def _load(path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    @staticmethod
    def _run(*arguments):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return run_pipeline.main(
                [
                    *arguments,
                    "--skip-paike",
                ]
            )


if __name__ == "__main__":
    unittest.main()

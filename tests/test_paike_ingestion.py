import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import ingest_paike


class PaikeIngestionTests(unittest.TestCase):
    def test_match_by_course_code_and_teacher(self):
        candidates = [
            {
                "id": "001046-01",
                "course_code": "001046.01",
                "course_name": "数值分析",
                "teacher": "徐岩,夏银华",
            }
        ]
        paike_records = [
            {
                "course_code": "001046",
                "course_name": "数值分析",
                "teacher": "徐岩 夏银华",
                "rating": 9.5,
                "review_count": 6,
                "url": "https://icourse.club/course/25072/",
            }
        ]

        items = ingest_paike.build_quality_items(candidates, paike_records)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["candidate_id"], "001046-01")
        self.assertEqual(items[0]["course_code"], "001046")
        self.assertEqual(items[0]["course_name"], "数值分析")
        self.assertEqual(items[0]["teachers"], ["徐岩", "夏银华"])
        self.assertEqual(items[0]["rating"], 9.5)
        self.assertEqual(items[0]["review_count"], 6)
        self.assertEqual(items[0]["source_url"], "https://icourse.club/course/25072/")
        self.assertEqual(items[0]["source"], "paike")
        self.assertEqual(items[0]["confidence"], "high")
        self.assertEqual(items[0]["match_method"], "course_code_teacher")

    def test_name_only_ambiguous_match_has_low_confidence(self):
        candidates = [
            {
                "id": "DB-01",
                "course_code": "DB001.01",
                "course_name": "数据库技术及应用",
                "teacher": "陈华平",
            }
        ]
        paike_records = [
            {"course_name": "数据库技术及应用", "teacher": "甲老师", "rating": 8.1},
            {"course_name": "数据库技术及应用", "teacher": "乙老师", "rating": 9.0},
        ]

        items = ingest_paike.build_quality_items(candidates, paike_records)

        self.assertEqual(items[0]["candidate_id"], "DB-01")
        self.assertIsNone(items[0]["rating"])
        self.assertEqual(items[0]["confidence"], "low")
        self.assertEqual(items[0]["match_method"], "ambiguous_name_match")

    def test_cli_accepts_data_js_assignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            candidates_path = tmp_path / "candidates.json"
            paike_path = tmp_path / "data.js"
            out_path = tmp_path / "paike_quality.json"
            candidates_path.write_text(
                json.dumps(
                    {
                        "candidate_courses": [
                            {
                                "id": "001046-01",
                                "course_code": "001046.01",
                                "course_name": "数值分析",
                                "teacher": "徐岩,夏银华",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            paike_path.write_text(
                "window.courseRating = [{course_code:'001046', course_name:'数值分析', teachers:['徐岩','夏银华'], rating:9.5, review_count:6}];",
                encoding="utf-8",
            )

            exit_code = ingest_paike.main(
                [
                    "--candidates",
                    str(candidates_path),
                    "--paike-data",
                    str(paike_path),
                    "--out",
                    str(out_path),
                ]
            )

            self.assertEqual(exit_code, 0)
            output = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(output["source"], "paike")
            self.assertEqual(output["items"][0]["rating"], 9.5)

    def test_cli_accepts_native_paike_all_lesson_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            candidates_path = tmp_path / "candidates.json"
            paike_path = tmp_path / "data.js"
            out_path = tmp_path / "paike_quality.json"
            candidates_path.write_text(
                json.dumps(
                    {
                        "candidate_courses": [
                            {
                                "id": "001046-01",
                                "course_code": "001046.01",
                                "course_name": "数值分析",
                                "teacher": "徐岩,夏银华",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            paike_path.write_text(
                'var version="260115";var semester="2026年春季学期";var allLesson=[{code:"001046.01",courseName:"数值分析",teacher:"徐岩,夏银华",icourseRating:"10.0"}];',
                encoding="utf-8",
            )

            exit_code = ingest_paike.main(
                [
                    "--candidates",
                    str(candidates_path),
                    "--paike-data",
                    str(paike_path),
                    "--out",
                    str(out_path),
                ]
            )

            self.assertEqual(exit_code, 0)
            output = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(output["items"][0]["course_name"], "数值分析")
            self.assertEqual(output["items"][0]["rating"], 10.0)
            self.assertEqual(output["items"][0]["match_method"], "course_code_teacher")

    def test_cli_downloads_paike_data_when_no_local_file_is_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            candidates_path = tmp_path / "candidates.json"
            source_path = tmp_path / "remote_data.js"
            cache_dir = tmp_path / "cache"
            out_path = tmp_path / "paike_quality.json"
            candidates_path.write_text(
                json.dumps(
                    {
                        "candidate_courses": [
                            {
                                "id": "001046-01",
                                "course_code": "001046.01",
                                "course_name": "数值分析",
                                "teacher": "徐岩,夏银华",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            source_path.write_text(
                "window.courseRating = [{course_code:'001046', course_name:'数值分析', teacher:'徐岩 夏银华', rating:9.3, review_count:5}];",
                encoding="utf-8",
            )

            exit_code = ingest_paike.main(
                [
                    "--candidates",
                    str(candidates_path),
                    "--paike-url",
                    source_path.as_uri(),
                    "--cache-dir",
                    str(cache_dir),
                    "--out",
                    str(out_path),
                ]
            )

            self.assertEqual(exit_code, 0)
            self.assertTrue((cache_dir / "paike_data.js").exists())
            output = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(output["source_url"], source_path.as_uri())
            self.assertEqual(output["items"][0]["rating"], 9.3)

    def test_windows_drive_file_uri_is_converted_to_native_path(self):
        converted = ingest_paike.file_url_to_path("file:///E:/anonymous%20data/paike.js")

        self.assertEqual(converted, Path(r"E:\anonymous data\paike.js"))

    def test_https_paike_download_uses_http_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = b"window.courseRating = [];"
            with mock.patch.object(ingest_paike, "urlopen", return_value=io.BytesIO(payload)) as urlopen:
                downloaded = ingest_paike.download_paike_data(
                    "https://example.invalid/data.js",
                    tmp,
                    refresh=True,
                )

            self.assertEqual(downloaded.read_bytes(), payload)
            request = urlopen.call_args.args[0]
            self.assertEqual(request.full_url, "https://example.invalid/data.js")
            self.assertEqual(request.get_header("User-agent"), "ustc-course-planner/1.0")

    def test_unsupported_paike_url_scheme_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "unsupported paike URL scheme"):
                ingest_paike.download_paike_data("ftp://example.invalid/data.js", tmp, refresh=True)


if __name__ == "__main__":
    unittest.main()

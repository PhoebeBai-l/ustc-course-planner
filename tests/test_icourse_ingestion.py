import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import ingest_icourse


class ICourseIngestionTests(unittest.TestCase):
    def test_parse_course_detail_extracts_quality_signals(self):
        html = """
        <html>
          <head><title>数值分析 - 评课社区</title></head>
          <body>
            <h1>数值分析</h1>
            <div>课程号：001046</div>
            <div>教师：徐岩 / 夏银华</div>
            <span>评分：9.5</span>
            <span>6 条点评</span>
            <dl>
              <dt>课程难度</dt><dd>中等</dd>
              <dt>作业多少</dt><dd>较多</dd>
              <dt>给分好坏</dt><dd>一般</dd>
              <dt>收获大小</dt><dd>较大</dd>
            </dl>
            <div class="comment">数值分析内容扎实，作业偏计算，适合数学基础较好的同学。</div>
          </body>
        </html>
        """
        candidate = {
            "course_code": "001046.01",
            "course_name": "数值分析",
            "teacher": "徐岩,夏银华",
        }

        quality = ingest_icourse.parse_course_detail(html, "https://icourse.club/course/25072/", candidate)

        self.assertEqual(quality["course_code"], "001046")
        self.assertEqual(quality["course_name"], "数值分析")
        self.assertEqual(quality["icourse_url"], "https://icourse.club/course/25072/")
        self.assertEqual(quality["rating"], 9.5)
        self.assertEqual(quality["review_count"], 6)
        self.assertEqual(quality["difficulty"], "中等")
        self.assertEqual(quality["workload"], "较多")
        self.assertEqual(quality["grading"], "一般")
        self.assertEqual(quality["learning_value"], "较大")
        self.assertEqual(quality["confidence"], "high")
        self.assertIn("作业偏计算", quality["content_summary"])

    def test_cli_uses_local_detail_map_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            candidates = {
                "candidate_courses": [
                    {
                        "id": "001046-01",
                        "course_code": "001046.01",
                        "course_name": "数值分析",
                        "teacher": "徐岩,夏银华",
                    }
                ]
            }
            detail_html = """
            <h1>数值分析</h1>
            <p>课程号 001046</p>
            <p>授课教师 徐岩 夏银华</p>
            <p>评分 9.5</p>
            <p>6 条点评</p>
            <p>课程难度 中等</p>
            <p>作业多少 较多</p>
            <p>给分好坏 一般</p>
            <p>收获大小 较大</p>
            """
            candidates_path = tmp_path / "candidates.json"
            details_path = tmp_path / "details.json"
            out_path = tmp_path / "quality.json"
            candidates_path.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
            details_path.write_text(
                json.dumps({"001046": {"url": "https://icourse.club/course/25072/", "html": detail_html}}, ensure_ascii=False),
                encoding="utf-8",
            )

            exit_code = ingest_icourse.main(
                [
                    "--candidates",
                    str(candidates_path),
                    "--out",
                    str(out_path),
                    "--detail-map",
                    str(details_path),
                    "--no-network",
                ]
            )

            self.assertEqual(exit_code, 0)
            output = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(output["source"], "icourse.club")
            self.assertEqual(output["items"][0]["candidate_id"], "001046-01")
            self.assertEqual(output["items"][0]["rating"], 9.5)


if __name__ == "__main__":
    unittest.main()

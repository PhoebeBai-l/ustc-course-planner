import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]


class RenderingTests(unittest.TestCase):
    def test_renderer_outputs_interactive_html_by_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            recs = temp_path / "recommendations.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/plan_recommendations.py",
                    "tests/fixtures/sample_input.json",
                    "--output",
                    str(recs),
                    "--limit",
                    "2",
                ],
                cwd=SKILL_ROOT,
                check=True,
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/render_timetable.py",
                    "tests/fixtures/sample_input.json",
                    str(recs),
                    "--out-dir",
                    str(temp_path),
                ],
                cwd=SKILL_ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((temp_path / "version-001.html").exists())
            self.assertFalse((temp_path / "version-001.png").exists())
            html = (temp_path / "version-001.html").read_text(encoding="utf-8")
            self.assertIn("星期一", html)
            self.assertIn("星期日", html)
            self.assertIn("第13节", html)
            self.assertIn("上午", html)
            self.assertIn("下午", html)
            self.assertIn("晚上", html)
            rendered_html = "\n".join(
                path.read_text(encoding="utf-8")
                for path in sorted(temp_path.glob("version-*.html"))
            )
            self.assertIn("course recommended", rendered_html)
            self.assertIn("interest-match", rendered_html)
            self.assertIn("campus-warning", rendered_html)
            self.assertIn("data-course-id=", rendered_html)
            self.assertIn("selected-course-panel", rendered_html)
            self.assertIn("course-detail-table", rendered_html)
            expected_headers = ["序号", "课程名称", "学分", "授课老师", "日期时间地点", "已排学时", "课堂号"]
            previous_position = -1
            for header in expected_headers:
                position = rendered_html.find(f"<th>{header}</th>")
                self.assertGreater(position, previous_position)
                previous_position = position
            for removed_header in [
                "课程范畴",
                "课程范畴分类",
                "教学班名称",
                "课程类型",
                "开课单位",
                "已选学生数",
                "课程介绍",
            ]:
                self.assertNotIn(f"<th>{removed_header}</th>", rendered_html)
            self.assertNotIn("selected-course-selected", rendered_html)
            self.assertIn("selected-course-credits", rendered_html)
            self.assertIn("course-title", rendered_html)
            self.assertIn("course-chip", rendered_html)
            self.assertIn("course-location", rendered_html)
            self.assertIn("西区 1201", rendered_html)
            self.assertIn("西区 3C203", rendered_html)
            self.assertNotIn("<h2>推荐理由</h2>", rendered_html)
            self.assertNotIn("<h2>容量风险</h2>", rendered_html)
            self.assertNotIn("capacity-risk", rendered_html)
            self.assertIn("<h2>叠课情况</h2>", rendered_html)
            self.assertIn("time-conflict-list", rendered_html)
            self.assertIn("数值分析", rendered_html)
            self.assertIn("function selectCourse", rendered_html)

    def test_renderer_can_still_emit_png_when_requested(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            recs = temp_path / "recommendations.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/plan_recommendations.py",
                    "tests/fixtures/sample_input.json",
                    "--output",
                    str(recs),
                    "--limit",
                    "1",
                ],
                cwd=SKILL_ROOT,
                check=True,
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/render_timetable.py",
                    "tests/fixtures/sample_input.json",
                    str(recs),
                    "--out-dir",
                    str(temp_path),
                    "--with-png",
                ],
                cwd=SKILL_ROOT,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((temp_path / "version-001.html").exists())
            self.assertTrue((temp_path / "version-001.png").exists())


if __name__ == "__main__":
    unittest.main()

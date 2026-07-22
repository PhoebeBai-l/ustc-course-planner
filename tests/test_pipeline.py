import json
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import run_pipeline


class PipelineTests(unittest.TestCase):
    def test_pipeline_downloads_paike_merges_quality_and_renders_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            input_path = tmp_path / "input.json"
            paike_source = tmp_path / "remote_paike_data.js"
            out_dir = tmp_path / "out"
            input_path.write_text(json.dumps(sample_input(), ensure_ascii=False), encoding="utf-8")
            paike_source.write_text(
                "window.courseRating = ["
                "{course_code:'TEST101', course_name:'交叉专题甲', teacher:'测试老师', rating:4.8, review_count:8},"
                "{course_code:'TEST102', course_name:'交叉专题乙', teacher:'测试老师', rating:9.4, review_count:10}"
                "];",
                encoding="utf-8",
            )

            exit_code = run_pipeline.main(
                [
                    str(input_path),
                    "--out-dir",
                    str(out_dir),
                    "--paike-url",
                    paike_source.as_uri(),
                    "--limit",
                    "1",
                ]
            )

            self.assertEqual(exit_code, 0)
            self.assertTrue((out_dir / "paike_data.js").exists())
            normalized = json.loads((out_dir / "normalized_with_paike.json").read_text(encoding="utf-8"))
            self.assertEqual(len(normalized["course_quality_signals"]), 2)
            recommendations = json.loads((out_dir / "recommendations.json").read_text(encoding="utf-8"))
            self.assertEqual(recommendations["versions"][0]["courses"][0]["id"], "STRONG-01")
            html = (out_dir / "version-001.html").read_text(encoding="utf-8")
            self.assertIn("推荐课表 Version 1", html)
            self.assertIn("交叉专题乙", html)


def sample_input():
    base_candidate = {
        "class_code": "01",
        "teacher": "测试老师",
        "credits": 2,
        "hours": 40,
        "course_type": "interest",
        "campus": "west",
        "location": "3A101",
        "meetings": [
            {"weekday": 7, "periods": [3, 4], "weeks": [1, 2, 3], "location": "3A101", "campus": "west"}
        ],
        "source": "catalog",
        "confidence": "high",
    }
    return {
        "student_profile": {"primary_plan": {}, "additional_plans": []},
        "existing_courses": [],
        "candidate_courses": [
            {**base_candidate, "id": "WEAK-01", "course_code": "TEST101", "course_name": "交叉专题甲"},
            {**base_candidate, "id": "STRONG-01", "course_code": "TEST102", "course_name": "交叉专题乙"},
        ],
        "training_requirements": [],
        "substitution_relations": [],
        "preferences": {"directions": [], "knowledge_points": [], "target_courses": [], "preferred_teachers": [], "avoid": []},
        "settings": {"allow_conflicts": True, "high_tech_adjacent_transfer": "ban", "heavy_credit_threshold": 24},
    }


if __name__ == "__main__":
    unittest.main()

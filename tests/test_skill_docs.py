from pathlib import Path
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]


class SkillDocumentationTests(unittest.TestCase):
    def test_skill_requires_student_intake_before_planning(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        data_contract = (SKILL_ROOT / "references" / "data-contract.md").read_text(encoding="utf-8")

        for required_phrase in [
            "需求采集",
            "学期",
            "年级",
            "专业",
            "培养方案",
            "已有课表",
            "交叉兴趣",
            "2026 秋",
        ]:
            self.assertIn(required_phrase, skill_text)

        for required_field in ["planning_term", "grade", "department", "major"]:
            self.assertIn(required_field, data_contract)

    def test_skill_requires_source_readiness_and_course_semantics(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        catalog_sources = (SKILL_ROOT / "references" / "ustc-catalog-sources.md").read_text(encoding="utf-8")
        scoring_rules = (SKILL_ROOT / "references" / "scoring-rules.md").read_text(encoding="utf-8")
        quality_sources = (SKILL_ROOT / "references" / "course-quality-sources.md").read_text(encoding="utf-8")

        for required_phrase in [
            "数据准备提示",
            "全校开课 Excel",
            "用户需要自行下载或提供",
            "培养方案审计",
            "评课社区",
            "课程语义",
        ]:
            self.assertIn(required_phrase, skill_text)

        for required_phrase in ["icourse.club", "课程目录", "点评", "教师评价", "作业量", "给分", "收获"]:
            self.assertIn(required_phrase, quality_sources)

        self.assertIn("评课社区", catalog_sources)
        self.assertIn("先做培养方案审计", scoring_rules)

    def test_skill_documents_icourse_ingestion_script(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        data_contract = (SKILL_ROOT / "references" / "data-contract.md").read_text(encoding="utf-8")
        quality_sources = (SKILL_ROOT / "references" / "course-quality-sources.md").read_text(encoding="utf-8")
        ingest_script = SKILL_ROOT / "scripts" / "ingest_icourse.py"

        self.assertTrue(ingest_script.exists())
        self.assertIn("scripts/ingest_icourse.py", skill_text)
        self.assertIn("course_quality_signals", data_contract)
        self.assertIn("local_detail_map", quality_sources)
        self.assertIn("--no-network", quality_sources)

    def test_readme_is_chinese_for_github_release(self):
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")

        for required_phrase in ["它能做什么", "它不会做什么", "数据来源", "快速开始", "安全边界"]:
            self.assertIn(required_phrase, readme)

        for english_heading in ["## What It Does", "## What It Does Not Do", "## Quick Start"]:
            self.assertNotIn(english_heading, readme)

    def test_readme_and_intake_explain_credit_target_and_icourse_saved_pages(self):
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")

        for required_phrase in ["目标学分", "15-20 学分", "总学分"]:
            self.assertIn(required_phrase, readme)
        self.assertIn("目标学分", skill_text)

        for required_phrase in [
            "保存下来的 iCourse 课程详情页",
            "不是让你手写 HTML",
            "打开评课社区课程页面",
            "复制网页源代码",
        ]:
            self.assertIn(required_phrase, readme)

    def test_user_guide_quality_timing_and_location_rules(self):
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        rendering_rules = (SKILL_ROOT / "references" / "timetable-rendering.md").read_text(encoding="utf-8")
        quality_sources = (SKILL_ROOT / "references" / "course-quality-sources.md").read_text(encoding="utf-8")
        scoring_rules = (SKILL_ROOT / "references" / "scoring-rules.md").read_text(encoding="utf-8")

        for required_phrase in [
            "用户使用指南",
            "公共查询",
            "全校开课查询",
            "第一版推荐",
            "是否需要继续用 iCourse",
            "paike.feixu.site",
            "feixukeji/paike",
            "只接受东区/西区",
        ]:
            self.assertIn(required_phrase, readme)
        self.assertNotIn("低摩擦", readme)

        for required_phrase in ["paike", "第一版推荐", "是否需要继续用 iCourse"]:
            self.assertIn(required_phrase, skill_text)
            self.assertIn(required_phrase, quality_sources)

        for required_phrase in ["校区 + 教室", "西区 1201", "东区 教五", "3A", "3B", "3C"]:
            self.assertIn(required_phrase, readme)
            self.assertIn(required_phrase, rendering_rules)

        for required_phrase in ["所有 `G` 开头地点", "GT-B110", "GB-A101", "G3", "国金院", "远端"]:
            self.assertIn(required_phrase, readme)
        for required_phrase in ["starts with `G`", "`GT-*`", "`GB-*`", "`G3`", "`remote`"]:
            self.assertIn(required_phrase, scoring_rules)

    def test_capacity_risk_is_not_user_facing(self):
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [
                SKILL_ROOT / "SKILL.md",
                SKILL_ROOT / "README.md",
                SKILL_ROOT / "references" / "scoring-rules.md",
                SKILL_ROOT / "references" / "timetable-rendering.md",
            ]
        )

        for removed_phrase in ["容量风险", "满员风险", "capacity-risk", "capacity_risk"]:
            self.assertNotIn(removed_phrase, combined)

    def test_skill_documents_paike_ingestion_script(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        quality_sources = (SKILL_ROOT / "references" / "course-quality-sources.md").read_text(encoding="utf-8")
        ingest_script = SKILL_ROOT / "scripts" / "ingest_paike.py"

        self.assertTrue(ingest_script.exists())
        for required_phrase in ["scripts/ingest_paike.py", "paike_quality.json", "course_quality_signals"]:
            self.assertIn(required_phrase, readme)
        self.assertIn("scripts/ingest_paike.py", skill_text)
        self.assertIn("feixukeji/paike", quality_sources)

    def test_skill_documents_one_command_pipeline_and_paike_download(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        quality_sources = (SKILL_ROOT / "references" / "course-quality-sources.md").read_text(encoding="utf-8")
        pipeline_script = SKILL_ROOT / "scripts" / "run_pipeline.py"

        self.assertTrue(pipeline_script.exists())
        for required_phrase in [
            "scripts/run_pipeline.py",
            "自动下载 paike",
            "一键跑通",
            "https://raw.githubusercontent.com/feixukeji/paike/main/data.js",
            "normalized_with_paike.json",
            "recommendations.json",
            "version-001.html",
        ]:
            self.assertIn(required_phrase, readme)
        self.assertIn("scripts/run_pipeline.py", skill_text)
        self.assertIn("自动下载 paike", skill_text)
        self.assertIn("https://raw.githubusercontent.com/feixukeji/paike/main/data.js", quality_sources)

    def test_skill_documents_cached_index_workflow(self):
        skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        build_script = SKILL_ROOT / "scripts" / "build_indexes.py"
        recommend_script = SKILL_ROOT / "scripts" / "recommend_from_indexes.py"

        self.assertTrue(build_script.exists())
        self.assertTrue(recommend_script.exists())
        for required_phrase in [
            "缓存索引工作流",
            "scripts/build_indexes.py",
            "scripts/recommend_from_indexes.py",
            "catalog_index.json",
            "paike_index.json",
            "training_plan_index.json",
            "substitution_index.json",
            "transcript_index.json",
            "existing_schedule.json",
            "manifest.json",
        ]:
            self.assertIn(required_phrase, readme)
        self.assertIn("scripts/build_indexes.py", skill_text)
        self.assertIn("scripts/recommend_from_indexes.py", skill_text)

    def test_readme_explains_what_paike_is_and_how_to_verify_scores(self):
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")

        for required_phrase in [
            "paike 是什么",
            "USTC Course Scheduling Tool",
            "课程时间表静态网页",
            "只读辅助信号",
            "如何验证自动获取的 paike 评分",
            "核对 paike_data.js",
            "核对 paike_quality.json",
            "核对 normalized_with_paike.json",
            "抽样比对",
            "icourseRating",
        ]:
            self.assertIn(required_phrase, readme)


if __name__ == "__main__":
    unittest.main()

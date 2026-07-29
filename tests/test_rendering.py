import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import render_timetable


def comparison_course(
    course_id,
    name,
    teacher,
    credits,
    weekday,
    *,
    campus="west",
    period=1,
):
    return {
        "id": course_id,
        "course_code": course_id,
        "class_code": "01",
        "course_name": name,
        "teacher": teacher,
        "credits": credits,
        "campus": campus,
        "meetings": [
            {
                "weekday": weekday,
                "periods": [period],
                "weeks": [1],
                "campus": campus,
                "location": "测试教室",
            }
        ],
    }


class RenderingTests(unittest.TestCase):
    def test_version_summary_separates_final_total_from_added_credits(self):
        fixed = comparison_course(
            "FIXED",
            "已有课程",
            "教师甲",
            2,
            1,
        )
        added = comparison_course(
            "ADDED",
            "新增课程",
            "教师乙",
            3,
            2,
        )
        version = {
            "courses": [added],
            "score": 17,
            "total_credits": 5,
            "constraints_summary": {
                "target_credits": {"min": 5, "preferred": 5, "max": 5},
                "satisfied": {"target_credits": True},
            },
        }
        schedule = render_timetable.build_schedule(
            {"existing_courses": [fixed]},
            version,
        )

        rendered = render_timetable.render_html(schedule, version, 1)
        summary = render_timetable.render_recommendation_summary_html(
            {"versions": [version]},
            data={"existing_courses": [fixed]},
        )

        self.assertIn("总学分：5", rendered)
        self.assertIn("新增课程学分：3", rendered)
        self.assertIn("目标总学分（含已有课程）：5–5", rendered)
        self.assertIn("确定性基础分（越高越优）：17", rendered)
        self.assertIn("<dt>总学分</dt><dd>5</dd>", summary)
        self.assertIn("<dt>新增课程学分</dt><dd>3</dd>", summary)
        self.assertIn(
            "<dt>确定性基础分（越高越优）</dt><dd>17</dd>",
            summary,
        )
        self.assertNotIn("推荐分", rendered + summary)

    def test_llm_ranking_breakdown_is_visible_and_escaped_in_summary_and_detail(self):
        added = comparison_course(
            "LLM-RANKED",
            "排序课程",
            "教师甲",
            3,
            1,
        )
        version = {
            "courses": [added],
            "score": 12,
            "total_credits": 3,
            "ranking_policy": 'llm_advisory_v1"><script>bad()</script>',
            "ranking_breakdown": {
                "must_consider_count": 1,
                "prefer_count": 2,
                "utility_sum": 91,
                "preferred_credit_distance": 0,
            },
        }
        advisory = {
            "attempted": True,
            "applied": True,
            "status": "completed",
            "ranking_policy": "llm_advisory_v1",
            "reason_codes": ["completed"],
        }
        recommendations = {
            "versions": [version],
            "llm_advisory": advisory,
        }

        summary = render_timetable.render_recommendation_summary_html(
            recommendations
        )
        rendered = render_timetable.render_html(
            render_timetable.build_schedule(
                {"existing_courses": []},
                version,
            ),
            version,
            1,
            llm_advisory=advisory,
        )

        for expected in (
            "LLM must_consider_count",
            "LLM prefer_count",
            "LLM utility_sum",
            "LLM preferred_credit_distance",
            "版本顺序由完整排序元组决定",
            "确定性基础分只是后置指标",
        ):
            self.assertIn(expected, summary)
            self.assertIn(expected, rendered)
        self.assertIn(
            "llm_advisory_v1&quot;&gt;&lt;script&gt;bad()&lt;/script&gt;",
            summary + rendered,
        )
        self.assertNotIn("<script>bad()</script>", summary + rendered)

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
                    "3",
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
            self.assertTrue((temp_path / "recommendation-summary.html").exists())
            self.assertTrue((temp_path / "version-001.html").exists())
            self.assertTrue((temp_path / "version-002.html").exists())
            self.assertTrue((temp_path / "version-003.html").exists())
            self.assertFalse((temp_path / "version-001.png").exists())
            summary = (temp_path / "recommendation-summary.html").read_text(encoding="utf-8")
            self.assertIn('data-feasibility-status="feasible"', summary)
            self.assertIn('data-assessment-status="not_provided"', summary)
            previous_link_position = -1
            for index in range(1, 4):
                link = f'href="version-{index:03d}.html"'
                link_position = summary.find(link)
                self.assertGreater(link_position, previous_link_position)
                previous_link_position = link_position
            html = (temp_path / "version-001.html").read_text(encoding="utf-8")
            self.assertIn("星期一", html)
            self.assertIn("星期日", html)
            self.assertIn("第13节", html)
            self.assertIn("上午", html)
            self.assertIn("下午", html)
            self.assertIn("晚上", html)
            self.assertIn("总学分：", html)
            self.assertIn("兼容推荐模式", html)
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

    def test_summary_compares_three_versions_and_escapes_untrusted_content(self):
        common = comparison_course(
            "COMMON",
            "共同课程",
            "共同教师",
            2,
            1,
        )
        first_only = comparison_course(
            "FIRST",
            "第一版独有",
            "甲老师",
            2,
            2,
        )
        second_only = comparison_course(
            "SECOND",
            "理论 & 实践 <导论>",
            '王"老师',
            3,
            3,
            campus="central",
        )
        third_only = comparison_course(
            "THIRD",
            "<script>alert('课程')</script>",
            "教师 & 助教",
            4,
            4,
            campus="high_tech",
        )
        versions = [
            {
                "score": 91,
                "total_credits": 12,
                "conflict_units": 0,
                "max_simultaneous_overlaps": 0,
                "courses": [common, first_only],
                "workload_warning": {
                    "message": '<img src=x onerror="alert(1)">',
                },
                "campus_warnings": [
                    {"message": "<b>需确认跨校区衔接</b>"},
                ],
                "search_boundary": {"search_truncated": True},
            },
            {
                "score": 88,
                "total_credits": 13,
                "conflict_units": 2,
                "max_simultaneous_overlaps": 1,
                "courses": [common, second_only],
            },
            {
                "score": 85,
                "total_credits": 14,
                "conflict_units": 1,
                "max_simultaneous_overlaps": 1,
                "courses": [common, third_only],
            },
        ]
        recommendations = {
            "versions": versions,
            "search_summary": {"search_truncated": True},
            "feasibility": {
                "status": "feasible",
                "reason_codes": [],
                "relaxation_suggestions": [],
            },
        }
        audit = {
            "assessment": {
                "status": "assessed",
                "needs_confirmation_count": 1,
                "claim_ceiling": "<b>仅供规划</b>",
            }
        }

        summary = render_timetable.render_recommendation_summary_html(
            recommendations,
            audit,
        )

        self.assertIn("所有版本共有课程", summary)
        self.assertIn("共同课程", summary)
        self.assertIn("本版独有课程", summary)
        self.assertIn("相对版本 001 增加", summary)
        self.assertIn("相对版本 001 移除", summary)
        self.assertIn("第一版独有", summary)
        self.assertIn("理论 &amp; 实践 &lt;导论&gt;", summary)
        self.assertIn("王&quot;老师", summary)
        self.assertIn("&lt;script&gt;alert(&#x27;课程&#x27;)&lt;/script&gt;", summary)
        self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;", summary)
        self.assertIn("&lt;b&gt;需确认跨校区衔接&lt;/b&gt;", summary)
        self.assertIn("&lt;b&gt;仅供规划&lt;/b&gt;", summary)
        self.assertNotIn("<img src=x", summary)
        self.assertNotIn("<b>需确认跨校区衔接</b>", summary)
        self.assertNotIn("<b>仅供规划</b>", summary)
        self.assertNotIn("<script>alert('课程')</script>", summary)
        self.assertIn("<dt>总学分</dt><dd>12</dd>", summary)
        self.assertIn("<dt>新增课程数</dt><dd>2 门</dd>", summary)
        self.assertIn("<dt>冲突单元</dt><dd>2</dd>", summary)
        self.assertIn("<dt>最大同时重叠</dt><dd>1</dd>", summary)
        self.assertIn("中区", summary)
        self.assertIn("高新区", summary)
        self.assertIn("上课日", summary)
        self.assertIn("空闲日", summary)
        self.assertIn("搜索已截断，本版不保证全局最优", summary)
        previous_link_position = -1
        for index in range(1, 4):
            link_position = summary.find(f'href="version-{index:03d}.html"')
            self.assertGreater(link_position, previous_link_position)
            previous_link_position = link_position

    def test_summary_falls_back_for_legacy_recommendations(self):
        left = comparison_course(
            "LEGACY-A",
            "旧推荐甲",
            "甲老师",
            2,
            1,
            period=3,
        )
        right = comparison_course(
            "LEGACY-B",
            "旧推荐乙",
            "乙老师",
            3,
            1,
            period=3,
        )
        recommendations = {
            "versions": [
                {
                    "score": 7,
                    "courses": [left, right],
                }
            ],
            "search_summary": {
                "compatibility_mode": True,
                "search_truncated": False,
            },
        }

        summary = render_timetable.render_recommendation_summary_html(
            recommendations
        )

        self.assertIn('data-feasibility-status="feasible"', summary)
        self.assertIn("<dt>总学分</dt><dd>5</dd>", summary)
        self.assertIn("<dt>新增课程学分</dt><dd>5</dd>", summary)
        self.assertIn("<dt>新增课程数</dt><dd>2 门</dd>", summary)
        self.assertIn("确定性基础分（越高越优）", summary)
        self.assertNotIn("LLM must_consider_count", summary)
        self.assertIn("<dt>冲突单元</dt><dd>1</dd>", summary)
        self.assertIn("<dt>最大同时重叠</dt><dd>1</dd>", summary)
        self.assertIn("兼容推荐", summary)
        self.assertIn('href="version-001.html"', summary)

    def test_summary_keeps_infeasible_and_truncated_unknown_diagnostics_link_free(self):
        cases = [
            (
                {
                    "versions": [],
                    "search_summary": {"search_truncated": False},
                    "feasibility": {
                        "status": "infeasible",
                        "reason_codes": ["target_credits_unreachable"],
                        "relaxation_suggestions": [
                            {
                                "constraint": "settings.target_credits",
                                "message": "<em>扩大目标区间</em>",
                            }
                        ],
                    },
                },
                'data-feasibility-status="infeasible"',
                "已有课程与当前候选无法达到最终学期总学分目标",
            ),
            (
                {
                    "versions": [],
                    "search_summary": {"search_truncated": True},
                    "feasibility": {
                        "status": "unknown_due_to_truncation",
                        "reason_codes": [
                            "search_truncated_before_feasibility_proven"
                        ],
                        "relaxation_suggestions": [],
                    },
                },
                'data-feasibility-status="unknown_due_to_truncation"',
                "搜索在证明可行性前已截断",
            ),
        ]
        for recommendations, status_marker, diagnostic in cases:
            with self.subTest(status=status_marker):
                summary = render_timetable.render_recommendation_summary_html(
                    recommendations
                )
                self.assertIn(status_marker, summary)
                self.assertIn(diagnostic, summary)
                self.assertIn("当前没有可链接的课表版本", summary)
                self.assertNotIn('href="version-001.html"', summary)
                self.assertNotIn("<em>扩大目标区间</em>", summary)

    def test_detailed_html_uses_escaped_data_attributes_for_course_selection(self):
        malicious_id = 'unsafe" autofocus onfocus="alert(1)'
        malicious_course = comparison_course(
            malicious_id,
            "<img src=x onerror=alert(1)>",
            "老师 & <script>bad()</script>",
            2,
            1,
        )
        malicious_course["meetings"][0]["location"] = (
            '" onclick="alert(2)'
        )
        version = {
            "courses": [malicious_course],
            "score": 1,
            "conflicts": [
                {
                    "left_course_name": "<b>甲</b>",
                    "right_course_name": "<i>乙</i>",
                    "weekday": "<script>",
                    "weeks": "<img>",
                    "periods": "<svg>",
                }
            ],
        }

        rendered = render_timetable.render_html(
            render_timetable.build_schedule({"existing_courses": []}, version),
            version,
            1,
        )

        self.assertIn('data-course-id="unsafe&quot; autofocus onfocus=&quot;alert(1)"', rendered)
        self.assertIn('onclick="selectCourse(this.dataset.courseId)"', rendered)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered)
        self.assertIn("老师 &amp; &lt;script&gt;bad()&lt;/script&gt;", rendered)
        self.assertIn("&lt;b&gt;甲&lt;/b&gt;", rendered)
        self.assertIn("&lt;i&gt;乙&lt;/i&gt;", rendered)
        self.assertNotIn("<img src=x onerror=alert(1)>", rendered)
        self.assertNotIn("<script>bad()</script>", rendered)
        self.assertNotIn("<b>甲</b>", rendered)
        self.assertNotIn("<i>乙</i>", rendered)

    def test_applied_llm_advisory_renders_escaped_summary_and_course_reasons(self):
        malicious_id = 'LLM" onmouseover="alert(1)'
        selected = comparison_course(
            malicious_id,
            "安全课程 <script>bad()</script>",
            "安全教师",
            2,
            1,
        )
        version = {
            "courses": [selected],
            "score": 1,
            "ranking_policy": 'llm_advisory_v1"><img src=x>',
        }
        advisory = {
            "attempted": True,
            "applied": True,
            "status": 'applied<script>alert("status")</script>',
            "provider": 'deepseek"><svg onload=alert(1)>',
            "model": "deepseek-chat & <model>",
            "provider_alias": "legacy-provider-must-not-render",
            "model_alias": "legacy-model-must-not-render",
            "ranking_policy": 'llm_advisory_v1"><img src=x>',
            "reason_codes": ['advice_applied<script>alert(2)</script>'],
            "advice_by_course_id": {
                malicious_id: {
                    "priority": 'prefer"><iframe>',
                    "utility_score": "91<script>",
                    "confidence": "high & <strong>",
                    "reasons": [
                        {
                            "type": "intent_alignment<script>",
                            "message": "Matches <img src=x onerror=alert(3)> & goals.",
                            "evidence_refs": [
                                'request:preferences"><script>',
                                "catalog:SAFE & <unsafe>",
                            ],
                        }
                    ],
                }
            },
        }
        recommendations = {
            "versions": [version],
            "llm_advisory": advisory,
        }

        summary = render_timetable.render_recommendation_summary_html(
            recommendations
        )
        rendered = render_timetable.render_html(
            render_timetable.build_schedule(
                {"existing_courses": []},
                version,
            ),
            version,
            1,
            llm_advisory=advisory,
        )

        self.assertIn('data-llm-advisory-state="applied"', summary)
        self.assertIn("已应用", summary)
        self.assertIn(
            "deepseek&quot;&gt;&lt;svg onload=alert(1)&gt;",
            summary,
        )
        self.assertIn("deepseek-chat &amp; &lt;model&gt;", summary)
        self.assertNotIn("legacy-provider-must-not-render", summary)
        self.assertNotIn("legacy-model-must-not-render", summary)
        self.assertIn(
            "advice_applied&lt;script&gt;alert(2)&lt;/script&gt;",
            summary,
        )
        self.assertIn(
            'data-course-id="LLM&quot; onmouseover=&quot;alert(1)"',
            summary,
        )
        self.assertIn(
            "Matches &lt;img src=x onerror=alert(3)&gt; &amp; goals.",
            summary,
        )
        self.assertIn(
            "request:preferences&quot;&gt;&lt;script&gt;",
            summary,
        )
        self.assertIn("catalog:SAFE &amp; &lt;unsafe&gt;", summary)
        self.assertNotIn("legacy-provider-must-not-render", summary)
        self.assertNotIn("legacy-model-must-not-render", summary)
        self.assertIn('data-llm-advisory-state="applied"', rendered)
        self.assertIn(
            'data-course-id="LLM&quot; onmouseover=&quot;alert(1)"',
            rendered,
        )
        self.assertIn("prefer&quot;&gt;&lt;iframe&gt;", rendered)
        self.assertIn("91&lt;script&gt;", rendered)
        self.assertIn("high &amp; &lt;strong&gt;", rendered)
        self.assertIn(
            "Matches &lt;img src=x onerror=alert(3)&gt; &amp; goals.",
            rendered,
        )
        self.assertIn(
            "request:preferences&quot;&gt;&lt;script&gt;",
            rendered,
        )
        self.assertIn("catalog:SAFE &amp; &lt;unsafe&gt;", rendered)
        for unsafe_fragment in (
            '<svg onload=alert(1)>',
            "<img src=x>",
            "<iframe>",
            "<script>alert(2)</script>",
            "<img src=x onerror=alert(3)>",
        ):
            self.assertNotIn(unsafe_fragment, summary + rendered)

    def test_renderer_cli_threads_escaped_advisory_to_every_version(self):
        first = comparison_course(
            "LLM-FIRST",
            "第一版课程",
            "教师甲",
            2,
            1,
        )
        second = comparison_course(
            "LLM-SECOND",
            "第二版课程",
            "教师乙",
            3,
            2,
        )
        advisory = {
            "attempted": True,
            "applied": True,
            "status": 'applied<script>alert("status")</script>',
            "provider_alias": "deepseek",
            "model_alias": "deepseek-v4-flash",
            "ranking_policy": "llm_advisory_v1",
            "reason_codes": ['advice_applied<script>alert("reason")</script>'],
            "advice_by_course_id": {
                "LLM-FIRST": {
                    "priority": "prefer",
                    "utility_score": 91,
                    "confidence": "high",
                    "reasons": [
                        {
                            "type": "intent_alignment",
                            "message": "first <img src=x onerror=alert(1)>",
                            "evidence_refs": ['request:first"><script>'],
                        }
                    ],
                },
                "LLM-SECOND": {
                    "priority": "prefer",
                    "utility_score": 89,
                    "confidence": "medium",
                    "reasons": [
                        {
                            "type": "catalog_fit",
                            "message": "second <svg onload=alert(2)>",
                            "evidence_refs": ["catalog:second & <unsafe>"],
                        }
                    ],
                },
            },
        }
        recommendations = {
            "versions": [
                {"courses": [first], "score": 91},
                {"courses": [second], "score": 89},
            ],
            "llm_advisory": advisory,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            recommendations_path = temp_path / "recommendations.json"
            recommendations_path.write_text(
                json.dumps(recommendations, ensure_ascii=False),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "scripts/render_timetable.py",
                    "tests/fixtures/sample_input.json",
                    str(recommendations_path),
                    "--out-dir",
                    str(temp_path / "rendered"),
                ],
                cwd=SKILL_ROOT,
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            summary = (
                temp_path / "rendered" / "recommendation-summary.html"
            ).read_text(encoding="utf-8")
            versions = [
                (temp_path / "rendered" / f"version-{index:03d}.html").read_text(
                    encoding="utf-8"
                )
                for index in (1, 2)
            ]

        all_pages = [summary, *versions]
        for page in all_pages:
            self.assertIn('data-llm-advisory-state="applied"', page)
            self.assertIn(
                "applied&lt;script&gt;alert(&quot;status&quot;)&lt;/script&gt;",
                page,
            )
            self.assertIn(
                "advice_applied&lt;script&gt;alert(&quot;reason&quot;)&lt;/script&gt;",
                page,
            )
            for unsafe_fragment in (
                '<script>alert("status")</script>',
                '<script>alert("reason")</script>',
                "<img src=x onerror=alert(1)>",
                "<svg onload=alert(2)>",
            ):
                self.assertNotIn(unsafe_fragment, page)
        self.assertIn(
            "first &lt;img src=x onerror=alert(1)&gt;",
            summary,
        )
        self.assertIn(
            "second &lt;svg onload=alert(2)&gt;",
            summary,
        )
        self.assertIn(
            "request:first&quot;&gt;&lt;script&gt;",
            versions[0],
        )
        self.assertIn(
            "catalog:second &amp; &lt;unsafe&gt;",
            versions[1],
        )
        self.assertNotIn("second &lt;svg", versions[0])
        self.assertNotIn("first &lt;img", versions[1])

    def test_degraded_llm_advisory_renders_reason_without_course_claims(self):
        course = comparison_course(
            "DEGRADED",
            "降级课程",
            "教师",
            2,
            1,
        )
        version = {"courses": [course], "score": 1}
        advisory = {
            "attempted": True,
            "applied": False,
            "status": "fallback",
            "provider": "offline",
            "model": "deepseek-chat",
            "ranking_policy": "v0.4_deterministic",
            "reason_codes": [
                "provider_failure",
                'v0_4_fallback<script>',
            ],
            "advice_by_course_id": {},
        }

        summary = render_timetable.render_recommendation_summary_html(
            {
                "versions": [version],
                "llm_advisory": advisory,
            }
        )
        rendered = render_timetable.render_html(
            render_timetable.build_schedule(
                {"existing_courses": []},
                version,
            ),
            version,
            1,
            llm_advisory=advisory,
        )

        self.assertIn('data-llm-advisory-state="degraded"', summary)
        self.assertIn('data-llm-advisory-state="degraded"', rendered)
        self.assertIn("已降级", summary)
        self.assertIn("<code>offline</code>", summary)
        self.assertIn("<code>deepseek-chat</code>", summary)
        self.assertIn("provider_failure", summary)
        self.assertIn(
            "v0_4_fallback&lt;script&gt;",
            rendered,
        )
        self.assertNotIn("入选课程建议", rendered)
        self.assertNotIn("v0_4_fallback<script>", summary + rendered)

    def test_absent_llm_advisory_preserves_legacy_detail_output(self):
        course = comparison_course(
            "LEGACY-NO-LLM",
            "旧调用课程",
            "教师",
            2,
            1,
        )
        version = {"courses": [course], "score": 1}
        schedule = render_timetable.build_schedule(
            {"existing_courses": []},
            version,
        )

        legacy = render_timetable.render_html(schedule, version, 1)
        explicit_none = render_timetable.render_html(
            schedule,
            version,
            1,
            llm_advisory=None,
        )
        summary = render_timetable.render_recommendation_summary_html(
            {"versions": [version]}
        )

        self.assertEqual(legacy, explicit_none)
        self.assertNotIn("LLM 建议", legacy)
        self.assertNotIn("LLM 建议", summary)
        self.assertNotIn("data-llm-advisory-state", legacy + summary)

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

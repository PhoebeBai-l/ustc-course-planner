# 贡献指南

感谢你愿意改进 USTC Course Planner。这个项目的目标是做只读的选课规划、课表推理和结果展示，不做自动抢课或真实选课提交。

## 开发原则

- 官方教务数据是课程时间、地点、学分、课堂号和培养方案判断的权威来源。
- paike 和 iCourse 只作为课程体验、教师评价和课程语义的辅助信号。
- 所有推荐都必须可解释：为什么推荐、哪里冲突、是否跨校区、是否满足目标学分。
- 涉及高新区、国金院等远端地点时，要保守处理通勤约束。
- 不提交、不模拟、不绕过任何真实选课动作。

## 本地验证

```bash
python -m unittest discover -s tests -v
```

如果修改了 skill 文档，也建议运行 Codex skill 结构校验：

```bash
python ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py ~/.codex/skills/ustc-course-planner
```

## 数据与隐私

不要提交真实学生成绩单、课表截图、教务导出的个人信息、iCourse 登录态页面或其他私人数据。仓库中的 `data/`、`work/`、`indexes/`、`outputs/` 默认会被 `.gitignore` 忽略。

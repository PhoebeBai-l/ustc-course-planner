# USTC Course Planner

## v0.5.1 可选两阶段 LLM 建议

规划器可以在既有确定性流程前增加两阶段 LLM 建议：第一阶段只读取脱敏规划摘要并生成课程意图；脚本随后从 Excel 中确定性召回带稳定 `catalog_ref` 的真实课程；第二阶段只能在召回候选中给出软偏好和理由。课程事实、培养方案审计、学分、时间、校区、冲突、可行性和最终课表始终由脚本负责。

LLM 必须显式启用。只有用户明确要求 DeepSeek、LLM 或 AI 选课意见时，Skill 才添加 `--llm-provider deepseek`；环境中存在凭据本身不会触发联网。直接运行 CLI 时也默认关闭，未提供 `--llm-provider` 或 `--llm-advice` 就沿用确定性路径。

Provider 与离线 advice 互斥；`--llm-model` 只能随 provider 使用；`--require-llm` 要求已经选择其中一种建议模式。普通建议失败会原子丢弃全部建议并降级到确定性排序；严格模式失败则以非零状态结束且不发布输出目录。完整 CLI、结构化协议、脱敏边界、匹配、排序和机器可读原因码见 [`references/llm-advice.md`](references/llm-advice.md)。

一个面向中国科学技术大学学生的 Codex skill，用来根据官方开课数据、培养方案、已有课表、已学课程和个人选课目标，生成多个可比较的推荐课表版本。

它的定位是“选课建议助手”，不是抢课工具。它会在本地写入规划 JSON、HTML 和可选 PNG，并可在用户显式启用时访问 LLM provider；但它始终不登录教务系统，也不提交选课、退课或补选动作。

## 打包版快速开始

当前打包版本为 `0.5.1`，需要 Python 3.10 或更高版本以及 `PyYAML>=6.0`。解压后在项目根目录运行：

```powershell
python -m pip install "PyYAML>=6.0"
python -B scripts/run_pipeline.py `
  --catalog data\catalog.xlsx `
  --target-credits 6 `
  --campus west `
  --conflict-policy none `
  --out-dir outputs\my-plan
```

`-B` 用于避免在解压目录生成 Python 字节码缓存。运行成功后，从 `outputs\my-plan\recommendation-summary.html` 查看多版本总览；最终请求、输入诊断、培养方案审计和推荐数据分别保存在 `resolved-request.json`、`input-report.json`、`degree_audit.json` 和 `recommendations.json`。具体输入格式和工作表规则见 [`references/source-inputs.md`](references/source-inputs.md)。

## 它能做什么

- 根据学期、年级、院系、专业、培养方案和已学课程判断本学期应该优先补哪些课。
- 接收全校开课 Excel、已有课表、成绩单、培养方案、替代关系、手动候选课和个人偏好。
- 支持交叉方向选课，例如 AI、数学、金融科技、量化、数据库、随机过程、数理统计等。
- 询问并控制目标学分，例如 `15-20 学分`、`18 学分左右` 或 `不超过 20 学分`。
- 生成多个课表版本，并列出冲突、校区转换、替代关系和取舍原因。
- 输出交互式 HTML 课表：点击课程块后突出显示，并在课表下方展示紧凑课程明细。
- 可接入 paike 评分作为第一版推荐的软排序证据，也可在用户确认后继续用 iCourse 做课程细节补充。

## v0.4 免写 request 一键源文件模式

v0.4 可以直接在 CLI 中声明常用选课目标，不再要求先手写 request JSON/YAML。`--catalog` 在源文件模式下仍然必需；已有课表、培养方案、替代关系和成绩单是按实际情况添加的可选源。完整字段组、覆盖顺序、来源报告和错误边界见 [`references/source-inputs.md`](references/source-inputs.md)。

最小 CLI-only PowerShell 示例：

```powershell
python -B scripts/run_pipeline.py `
  --catalog data\2026-fall-catalog.xlsx `
  --target-credits 6 `
  --campus east `
  --campus west `
  --conflict-policy none `
  --existing-schedule data\existing-schedule.csv `
  --training-plan data\training-plan.yaml `
  --substitutions data\substitutions.yaml `
  --transcript data\transcript.json `
  --out-dir outputs\my-plan
```

这个例子中只有 `--catalog`、一种目标学分参数和 `--out-dir` 是 CLI-only 源模式的必需项；四个学生数据源均可省略。`--campus` 可重复，顺序会保留。

直接参数的固定语义：

- `--target-credits 6` 表示精确 6 学分，等价于 `min=preferred=max=6`。
- 区间目标使用 `--target-min`、`--target-preferred`、`--target-max`；至少提供一个，并且不能与 `--target-credits` 混用。
- `--campus`、`--must-include`、`--must-exclude` 都可以重复。
- `--conflict-policy none|allow`：CLI-only 默认 `none`；`none` 和 `allow` 分别把 `settings.allow_conflicts` 设为 `false` 和 `true`。
- 目标值必须非负且满足 `min <= preferred <= max`；同一课程不能同时处于必选和排除集合。

复杂偏好可以继续放在 request 文件中，再用 CLI 整组覆盖常用字段：

```powershell
python -B scripts/run_pipeline.py `
  --catalog data\2026-fall-catalog.xlsx `
  --request requests\my-plan.yaml `
  --target-min 15 `
  --target-preferred 18 `
  --target-max 20 `
  --campus east `
  --campus west `
  --conflict-policy allow `
  --must-include MATH1001 `
  --must-exclude ART1001 `
  --out-dir outputs\my-plan
```

覆盖按字段组完成，不递归混合，也不把重复 CLI 值追加到文件列表：目标参数替换整个 `settings.target_credits`，冲突策略替换 `settings.allow_conflicts`，重复的校区、必选和排除值分别替换完整列表。没有出现的 CLI 组保留 request 文件值。实际采用的对象写入 `resolved-request.json`；`input-report.json` 的 request source 保留文件 `path` 和 `format`，并以固定字段组顺序在 `overrides` 中报告被替换路径。

## v0.3 兼容入口

v0.3 的纯 request 文件源模式保持可用；未提供任何直接请求参数时，文件值原样进入解析流程：

```powershell
python -B scripts/run_pipeline.py `
  --catalog data\2026-fall-catalog.xlsx `
  --catalog-sheet "开课数据" `
  --request requests\my-plan.yaml `
  --existing-schedule data\existing-schedule.xlsx `
  --existing-schedule-sheet "已有课表" `
  --training-plan data\training-plan.xlsx `
  --training-plan-sheet "要求数据" `
  --out-dir outputs\my-plan `
  --limit 3
```

如果已经有人工核对过的 schema v2 planner JSON/YAML，旧 positional normalized 模式也继续可用：

```powershell
python -B scripts/run_pipeline.py work\planner_input.json `
  --out-dir outputs\my-plan `
  --limit 3
```

源文件参数不能与 positional normalized input 混用。纯 request 文件源模式仍需在 `settings.target_credits.min`、`preferred` 或 `max` 中至少给出一个非空值。反复调整偏好或约束、但目录和学业数据变化不大时，使用后文的“缓存索引工作流”。

## v0.2 基础能力

v0.2 把原先偏向“一至两门候选课排序”的流程扩展为可核对的完整课表规划：

- 直接读取 USTC 开课 `.xlsx` 或 `.csv`，保留文件、工作表、行号和原始列映射；XLSX 默认按工作簿顺序选择第一张完整数据表，也可用 `--sheet <名称>` 显式选择。多个有效数据表只告警、不自动合并；时间无法解析时明确失败，不伪造默认上课时间。
- 把兼容输入迁移为 schema v2，显式表达目标学分、必选/排除、校区、避开时段、冲突上限、同课课堂互斥和课程来源。
- 在推荐前生成 `degree_audit.json`，以 `not_assessable`、`provisional` 或 `assessed` 明示审计可信度；缺培养要求时剩余学分为 `null`，不会暗示已经满足毕业要求。低置信度或无来源的替代关系不会自动计入。
- 设置 `settings.target_credits` 后，用确定性的有界搜索生成多套完整课表；顶层 `feasibility` 区分可行、确定不可行和“因截断未知”，并只建议可考虑放宽的已声明约束。目标学分全为 `null` 时保留兼容推荐模式。
- 始终生成 `recommendation-summary.html`；即使合法输入没有可行课表，也会保留原因、约束建议和审计边界，而不是把无解当成输入错误。

## 它不会做什么

- 不提交任何真实选课动作。
- 不保证实时余量或最终可选状态。
- 不绕过学校系统认证、访问频率限制或页面权限。
- 不用评课信息替代官方时间、地点、学分和培养方案要求。
- 不把相似课程名直接当作等价课程；替代关系仍需来自官方查询或用户手动确认。

## 用户使用指南

### 1. 下载全校开课 Excel

1. 打开 `https://catalog.ustc.edu.cn/query/lesson`。
2. 进入“公共查询 -> 全校开课查询”。
3. 选择目标学期，例如 `2026年秋季学期`。
4. 如果想让 planner 从全校范围里搜索，其他筛选项可以先留空；如果已经明确只看某个院系、课程名、老师、地点或时间，也可以先筛选。
5. 等查询结果加载后，点击页面底部的“下载当前结果为 Excel”。
6. 把下载的 Excel 交给 Codex，或放到工作目录中并告诉 Codex 文件路径。

### 2. 准备自己的信息

一次完整请求最好提供：

- 计划学期，例如 `2026 秋`。
- 年级、院系、专业，例如 `2023 级信息与计算科学专业`。
- 目标学分，也就是本学期大概想选多少个学分。
- 必须保留的已有课。
- 可以替换的已有课，建议由用户手动标记。
- 已学课程或成绩单，用来避免重复推荐。
- 主修培养方案，以及需要参考的交叉专业培养方案。
- 校区限制，例如 `只接受东区/西区课程`、`不考虑中区/高新区`。
- 叠课容忍度，例如 `允许少量叠课，但不要出现两门及以上同时重叠`。

### 3. 推荐 Prompt

```text
用 ustc-course-planner，我是 2023 级信息与计算科学专业，计划 2026 秋选课。
请根据 2026 秋全校开课 Excel、我的已有课表、我已经学过的课、信息与计算科学培养方案，
推荐 3 个 AI/数学/金融科技量化交叉选课版本；目标学分是 15-20 学分；
只接受东区/西区课程，不考虑中区/高新区课程；
允许少量叠课，但不要出现两门及以上同时重叠。
```

也可以写得更具体：

```text
用 ustc-course-planner，我必须保留偏微分方程数值解、理论力学A、数据库技术及应用。
总学分控制在 15-20 学分，优先考虑随机过程、数理统计和金融相关课程。
只接受东区/西区课程；如果出现叠课，请给出多个版本，并说明每个版本的叠课情况。
```

## 数据来源

最小可用数据包：

- 目标学期全校开课 Excel。
- 学生已有课表或已选课程。
- 已学课程列表、成绩单或学业进度导出。
- 学生主修培养方案。
- 用户手动标记的替代关系、保留课程和不可替换课程。

推荐补充数据：

- `catalog.ustc.edu.cn/plan` 的培养方案或执行计划。
- `catalog.ustc.edu.cn/query/substitute` 的替代课程查询结果。
- `catalog.ustc.edu.cn/query/lesson` 的全校开课查询结果。
- paike 评分数据。
- 用户保存下来的 iCourse 课程详情页。

## paike 评分接入

### paike 是什么

这里说的 paike 指的是 `paike.feixu.site`，以及它背后的开源项目 [`feixukeji/paike`](https://github.com/feixukeji/paike)。它的英文项目名是 USTC Course Scheduling Tool，本质上是一个面向中国科大学生的课程时间表静态网页：项目仓库里保存了课程数据文件 `data.js`，页面可以用这些数据做课程搜索、排课和评分展示。

在这个 skill 里，paike 只被当作只读辅助信号。它可以帮助比较同一门课或相近课程的评分，但不能替代教务系统里的开课时间、地点、学分、课堂号和培养方案要求。最终选课判断仍然以 USTC 官方教务数据为准。

第一版推荐可以使用 paike 分数。这个 skill 的 paike 接入面向 `paike.feixu.site` 和开源项目 [`feixukeji/paike`](https://github.com/feixukeji/paike)：脚本会自动下载 paike 的 `data.js`，把课程评分、评价数量和匹配置信度转换成 planner 可读的 `course_quality_signals`，作为课程排序的软证据。

请注意：官方开课 Excel 仍然是时间、地点、学分和开课状态的权威来源；paike 只用于辅助比较课程体验。

默认下载源：

```text
https://raw.githubusercontent.com/feixukeji/paike/main/data.js
```

自动下载 paike 并生成质量信号：

```bash
python scripts/ingest_paike.py \
  --candidates work/candidates.json \
  --out work/paike_quality.json
```

如果已经保存了本地 paike 数据，也可以显式传入：

```bash
python scripts/ingest_paike.py \
  --candidates work/candidates.json \
  --paike-data work/paike_data.json \
  --out work/paike_quality.json
```

`scripts/ingest_paike.py` 支持两类输入：

- 普通 JSON，例如课程评分数组或包含 `items`、`ratings`、`courses` 的对象。
- 类似 `data.js` 的 JavaScript 赋值文件，例如 `window.courseRating = [...]`。

生成的 `paike_quality.json` 里会包含 `items`。把这些条目并入 planner 输入的 `course_quality_signals` 后，`scripts/plan_recommendations.py` 就会在第一版推荐里考虑 paike 分数、评价数量和匹配置信度。

### 如何验证自动获取的 paike 评分

自动下载不应该变成黑箱。建议按下面四步验证：

1. 核对 paike_data.js：运行一键流程后打开 `outputs/my-plan/paike_data.js`，确认文件开头有类似 `var version=...; var semester=...; var allLesson=[...]` 的内容，说明确实拿到了 paike 数据源。
2. 抽样比对原始字段：在 `paike_data.js` 里搜索一门你熟悉的课，例如 `数值分析`，确认同一条记录里的 `code`、`courseName`、`teacher` 和 `icourseRating` 与 paike 页面或仓库数据一致。
3. 核对 paike_quality.json：打开 `outputs/my-plan/paike_quality.json`，确认同一门候选课被转换成了 `rating`、`course_name`、`teachers`、`match_method` 和 `confidence`。如果 `match_method` 是 `course_code_teacher`，通常说明课程号和老师都匹配上了；如果是 `ambiguous_name_match` 或 `no_paike_match`，就不要把这个评分当成强证据。
4. 核对 normalized_with_paike.json：打开 `outputs/my-plan/normalized_with_paike.json`，确认 `course_quality_signals` 里已经包含 paike 生成的条目。推荐器只会读取这里的质量信号，所以这个文件是“评分是否进入推荐”的最终检查点。

如果想做一次最小验证，可以运行：

```bash
python scripts/run_pipeline.py tests/fixtures/sample_input.json \
  --out-dir /tmp/ustc-paike-check \
  --limit 1 \
  --refresh-paike
```

然后检查：

```bash
grep -n "数值分析" /tmp/ustc-paike-check/paike_data.js
grep -n "rating" /tmp/ustc-paike-check/paike_quality.json
grep -n "course_quality_signals" /tmp/ustc-paike-check/normalized_with_paike.json
```

## 一键跑通

如果已经有规范化后的 planner 输入 JSON/YAML，可以使用兼容的 positional 入口一键跑通：

```powershell
python scripts/run_pipeline.py work\planner_input.json `
  --out-dir outputs\my-plan `
  --limit 3
```

这条命令会自动下载 paike，从 `feixukeji/paike` 的 raw `data.js` 读取评分，合并到 `course_quality_signals`，然后生成推荐和 HTML 课表。

默认输出：

- `outputs/my-plan/input-report.json`
- `outputs/my-plan/resolved-request.json`（源文件模式）
- `outputs/my-plan/paike_data.js`
- `outputs/my-plan/paike_quality.json`
- `outputs/my-plan/normalized_with_paike.json`
- `outputs/my-plan/degree_audit.json`
- `outputs/my-plan/recommendations.json`
- `outputs/my-plan/recommendation-summary.html`
- `outputs/my-plan/version-001.html`、`version-002.html` 等可行版本

`recommendation-summary.html` 是所有版本的总览，也是无解时的诊断入口。合法输入即使找不到满足目标学分和硬约束的课表，流程仍成功生成 `degree_audit.json`、`recommendations.json` 和 summary；此时可以没有任何 `version-NNN.html`，不能把“合法无解”误报成输入错误。

退出码和原子性也是公开契约：CLI 参数组合错误返回 `2`；源读取、request 合成、schema 或 planner 验证错误返回 `1`；合法运行（包括确定无解）返回 `0`。失败时不会创建 `--out-dir` 或留下部分产物。

如果网络不可用，或想固定某一次 paike 数据：

```bash
python scripts/run_pipeline.py work/planner_input.json \
  --out-dir outputs/my-plan \
  --paike-data work/paike_data.js \
  --limit 3
```

## 缓存索引工作流

如果要反复调整选课诉求，建议先把大体量、变化较慢的数据构建成缓存索引，再基于索引快速生成不同版本的推荐。这样一次摄入全校开课、培养方案、替代关系、成绩单和 paike 数据，后续只需要改一份较小的 request JSON。

第一步，构建索引：

```bash
python scripts/build_indexes.py \
  --catalog data/2026-fall-catalog.json \
  --existing-schedule data/existing-schedule.json \
  --training-plan data/training-plan.json \
  --substitutions data/substitutions.json \
  --transcript data/transcript.json \
  --out-dir indexes/2026-fall
```

如果已经保存了 paike 数据，可以加上 `--paike-data data/paike_data.js`；否则脚本会尝试自动下载 paike 的 `data.js`。如果暂时不想使用 paike，可以加 `--skip-paike`。

索引目录会生成：

```text
indexes/2026-fall/
  catalog_index.json          # 目标学期候选课程索引
  paike_index.json            # paike 评分索引
  training_plan_index.json    # 培养方案要求索引
  substitution_index.json     # 替代关系索引
  transcript_index.json       # 已学课程索引
  existing_schedule.json      # 已有课表索引
  manifest.json               # 索引来源、数量和生成时间
```

第二步，基于索引推荐：

```bash
python scripts/recommend_from_indexes.py \
  --index-dir indexes/2026-fall \
  --request requests/ai-math-fintech.json \
  --out-dir outputs/my-plan \
  --limit 3
```

`requests/ai-math-fintech.json` 只需要描述这一次的学生诉求，例如学生信息、目标学分、交叉方向、校区限制、保留课程、可替换课程和叠课容忍度。推荐脚本会读取缓存索引，生成 `normalized_from_indexes.json`、`degree_audit.json`、`recommendations.json`、`recommendation-summary.html` 和 `version-001.html` 等课表文件。

一个会触发完整课表搜索的最小请求片段：

```json
{
  "settings": {
    "target_credits": {"min": 15, "preferred": 18, "max": 20},
    "allow_conflicts": true,
    "high_tech_adjacent_transfer": "ban"
  },
  "constraints": {
    "must_include": [],
    "must_exclude": [],
    "allowed_campuses": ["east", "west"],
    "avoid_time_windows": [],
    "max_conflict_units": 2,
    "max_simultaneous_overlaps": 1,
    "desired_free_days": []
  }
}
```

## iCourse 深度补充

iCourse 适合在第一版推荐之后再用。第一版推荐先根据官方开课数据、已有课表、培养方案、目标学分、校区限制、叠课规则和 paike 评分生成课表；如果用户还想比较老师风格、作业量、给分、课程内容和学习收获，再继续问：

```text
是否需要继续用 iCourse 来比较老师、作业量、给分和收获？
```

“为候选课补充保存下来的 iCourse 课程详情页”的意思是：先让 planner 筛出候选课，再打开 `https://icourse.club/` 搜索这些课程或老师，打开评课社区课程页面，把课程详情页保存下来，或复制网页源代码给脚本解析。不是让你手写 HTML，也不是要求用户人工整理评分表。

```bash
python scripts/ingest_icourse.py \
  --candidates work/candidates.json \
  --detail-map work/icourse_detail_map.json \
  --no-network \
  --out work/icourse_quality.json
```

`work/icourse_detail_map.json` 示例：

```json
{
  "001046": {
    "url": "https://icourse.club/course/25072/",
    "html": "<保存下来的 iCourse 课程详情页 HTML>"
  }
}
```

## 工作流程

1. 采集学生诉求：学期、年级、专业、目标学分、已有课表、已学课程、保留课程、可替代课程、交叉兴趣和校区限制。
2. 下载或接收目标学期的全校开课 Excel。
3. 读取培养方案、执行计划和替代关系，先做培养方案审计。
4. 规范化输入数据，得到统一的 planner JSON。
5. 单次推荐可以运行 `scripts/run_pipeline.py`，自动下载 paike、合并评分、生成推荐和 HTML 课表。
6. 重复推荐建议先运行 `scripts/build_indexes.py` 构建缓存索引，再用 `scripts/recommend_from_indexes.py` 根据不同 request 生成课表。
7. 如果需要分步调试，可以先运行 `scripts/ingest_paike.py`，再手动把结果并入 `course_quality_signals`。
8. 如果用户需要，再用 iCourse 对少量候选课做深度补充，然后重新排序或解释。

## 输出内容

推荐结果应该包含：

- 按完整排序策略排列的多个课表版本；页面单独显示确定性基础分。
- 每个版本的总学分。
- 培养方案审计结果，以及需要人工确认的替代关系。
- 目标学分和硬约束满足情况。
- 搜索边界、截断事实，以及结果是否在声明范围内保证最优。
- 顶层可行性状态、稳定排序的原因代码，以及不会自动执行的约束放宽建议；没有课表版本时仍提供 `recommendation-summary.html`。
- 每个版本的 `叠课情况`，没有叠课时也要明确说明。
- 每个冲突的课程、星期、重叠周次和重叠节次。
- 校区转换说明；高新区、国金院等远端地点与东区/西区/中区之间相邻节次转换应作为硬性违规处理。
- 交互式 HTML 课表路径。
- 课表下方的课程明细表。

课程明细表从左到右只保留：

```text
序号，课程名称，学分，授课老师，日期时间地点，已排学时，课堂号
```

## 地点与校区

地点展示要尽量明确成“校区 + 教室”。例如：

- `西区 1201`
- `西区 3C203`
- `东区 教五`

对 USTC 常见地点线索，planner 应尽量保留并推断：

- `1`、`2`、`3`、`5`、`教`
- `3A`、`3B`、`3C`
- `东区`、`西区`、`中区`、`高新区`
- 所有 `G` 开头地点都按高新区处理，例如 `GT-B110`、`GB-A101`、`G3`
- `国金院`、`国际金融研究院` 等地点按远端地点处理

如果用户说“只接受东区/西区”，推荐器应过滤中区、高新区和远端地点课程；如果地点无法判断，应标为 `unknown` 并提示人工确认。

## 输入格式

所有来源不一的数据都应先转换成 `references/data-contract.md` 描述的统一格式。顶层字段包括：

- `schema_version`
- `student_profile`
- `existing_courses`
- `candidate_courses`
- `training_requirements`
- `substitution_relations`
- `transcript`
- `preferences`
- `settings`
- `constraints`
- `course_quality_signals`

## 脚本

```text
scripts/
  ingest_catalog_excel.py  # 把 USTC 开课 CSV/XLSX 转为带来源记录的课程 JSON
  normalize_courses.py       # 把 Excel/CSV/JSON 等来源规范成 planner 输入
  validate_inputs.py         # 检查输入结构
  planner_schema.py          # 兼容输入迁移与 schema v2 字段级校验
  degree_audit.py            # 基于成绩、培养要求和替代证据生成进度审计
  schedule_solver.py         # 按目标学分与约束生成完整课表组合
  scrape_catalog.py          # 只读采集 catalog.ustc.edu.cn
  ingest_paike.py            # 接入 paike 评分，输出 paike_quality.json
  ingest_icourse.py          # 接入用户保存下来的 iCourse 课程详情页
  build_indexes.py           # 构建 catalog/paike/培养方案/替代关系/成绩/已有课表索引
  recommend_from_indexes.py  # 从缓存索引和本次 request 生成推荐课表
  plan_recommendations.py    # 生成推荐课表版本
  render_timetable.py        # 渲染交互式 HTML 课表
  run_pipeline.py            # 自动下载 paike 并端到端生成推荐 HTML
```

## 快速开始

```bash
cd ustc-course-planner

python scripts/validate_inputs.py tests/fixtures/sample_input.json

python scripts/plan_recommendations.py \
  tests/fixtures/sample_input.json \
  --output /tmp/ustc-recommendations.json \
  --limit 3

python scripts/render_timetable.py \
  tests/fixtures/sample_input.json \
  /tmp/ustc-recommendations.json \
  --out-dir /tmp/ustc-timetable
```

直接从下载的 USTC 开课 Excel/CSV 开始：

```bash
python scripts/ingest_catalog_excel.py data/2026-fall.xlsx \
  --sheet 开课数据 \
  --output work/catalog-audit.json

python scripts/normalize_courses.py data/2026-fall.xlsx \
  --sheet 开课数据 \
  --output work/catalog-planner.json
```

`--sheet` 可省略；省略时会扫描工作表并选择第一张完整数据表。第一条命令适合核对可用工作表、选中工作表、跳过原因、警告和来源行；第二条命令生成可继续补充学生信息、培养要求、目标学分和约束的 planner 输入。

当前多工作表兼容性由匿名合成 XLSX fixture 验证。尚未提供匿名官方导出样本，因此不能声称已经验证所有真实官方导出变体；不要把未脱敏成绩单、学号或私人课表提交为兼容性样本。

如果要把 paike 评分加入第一版推荐：

```bash
python scripts/ingest_paike.py \
  --candidates work/candidates.json \
  --out work/paike_quality.json
```

然后把 `paike_quality.json` 里的 `items` 合并到 planner 输入的 `course_quality_signals`。

端到端一键跑通：

```bash
python scripts/run_pipeline.py work/planner_input.json \
  --out-dir outputs/my-plan \
  --limit 3
```

反复调整诉求时，优先使用缓存索引：

```bash
python scripts/build_indexes.py \
  --catalog data/2026-fall-catalog.json \
  --existing-schedule data/existing-schedule.json \
  --training-plan data/training-plan.json \
  --substitutions data/substitutions.json \
  --transcript data/transcript.json \
  --out-dir indexes/2026-fall

python scripts/recommend_from_indexes.py \
  --index-dir indexes/2026-fall \
  --request requests/ai-math-fintech.json \
  --out-dir outputs/my-plan \
  --limit 3
```

## 测试

```bash
python -B -m unittest discover -s tests -v
```

校验 skill 元数据和结构：

```bash
python -B ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py .
```

`-B` 会禁止写入 `.pyc`/`__pycache__`；如果调用包装器无法传入 `-B`，可只为验证进程设置 `PYTHONDONTWRITEBYTECODE=1`，两者都不改变 planner 功能。

## 安全边界

这个项目始终保持对学校系统的只读使用。它适合做选课建议、课表推理、培养方案辅助检查和课程比较，不应加入提交选课、自动抢课、绕过认证、绕过访问频率限制、伪造实时状态或替代官方教务判断的功能。

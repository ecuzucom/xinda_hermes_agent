# 06 · 自我进化机制

> 目标：让同一类错误只犯一次，并且让"能力变强"这件事可被复算，而不是可被宣称。
> 代码落点：`extract.py`（采集与蒸馏）→ `lessons.py`（候选与晋升）→ `runs.py`（记账）
> → `report.py`（周报）→ `selfupdate.py`（运行时升级）。

## 1. 每卡四件套（证据的最小单位）

**先把落点说清楚：两套方言各记各的，都没有"每卡一个目录"这件事**
（复算 `grep -n "agent_runs.jsonl" agentops_hub/runs.py agentops/runs.py`）：

- v2 中枢：`state/<项目id>/agent_runs.jsonl`，一轮一条 JSONL（`runs.py::runs_path`）。
- v1 项目内：`data/logs/team/agent_runs.jsonl`（`paths.LOG_DIR/team`）。
- 本节原先写的 `state/runs/<项目id>/<卡ID>/` **两侧都不存在**，2026-11-04 复核更正；
  别按它去建目录。

四件套是**被迭代那个仓**里的证据约定，中枢不生成它，只按接线去采集：那条口是
`projects.yaml` 里每个战线的 `telemetry:`（`extract.py` 逐个源取尾部 8000 字符），
字段口径见 `schemas/projects.json`，可抄的形态见 `templates/projects.example.yaml`
（复算 `grep -n "telemetry" -A2 templates/projects.example.yaml` 与
`grep -n "for src in proj.telemetry" -A4 agentops_hub/extract.py`）。
实测某战线一张 done 卡的目录是 `agentops/runs/<卡ID>/`，文件名是
`task.md` / `commands.log` / `gate-results.md` / `git.diff`
（另有 `review.md`、`rollback.md`、`artifacts/`）。本文旧版写的 `README.txt` 与 `diff.patch`
是**理想命名，没有任何一边在产出它们**。复算（在被迭代仓的根）：`ls agentops/runs/<已完成卡ID>/`。

| 证据 | 内容 | 口径 |
|---|---|---|
| 范围说明（实测叫 `task.md`） | 本次范围与假设 | 写"我以为边界在哪"，评审才能判断越界 |
| 派单原文（实测折在 `commands.log`/`task.md` 里） | 原始派单文本 | 必须是**原文**，事后改写的 prompt 无法复盘 |
| `gate-results.md` | 门禁命令原样输出 | 三态 **PASS / FAIL / NOT_RUN**，禁止"自称通过" |
| diff（实测叫 `git.diff`） | `git diff` 的产物 | **不 commit**；合入由外层做（R6） |

评审结论另写 `review.md`。原始失败输出必须保留——蒸馏教训的启发式兜底就是从门禁 stderr
尾部取根因。

> ⚠ **这条现在是交付纪律，不是门禁**。没有任何代码查四件套齐不齐
> （复算 `grep -rn "gate-results" --include='*.py' --include='*.sh' . | grep -v pytest_cache`
> 无输出）；`03-gate-rules.md` R8 判的是卡面 `evidence` 里的路径能否在主干树里找到，
> 与"这四个文件是否都在"是两件事。要让"缺一不许进 done"真的成立，得先开一张用例卡
> 把它写进 `evals/` 或 `tests/`（`HC-16` 的收编口径一样：散文说了不算，落成用例才算）。

## 2. lessons 双轨

```
运行事实（runs.jsonl 的 failed/rolled_back/denied + 遥测尾部）
   │
   ├─ LLM 蒸馏（prompt 要求输出 JSON 数组，每条 symptom/root_cause/fix/scope）
   └─ 启发式兜底（零推理成本，保证闭环永远有输入；模型不可用时自然降级）
   ▼
候选（state/<pid>/lesson_candidates.jsonl，按 symptom 归一化哈希去重）
   ▼
自动补一张 auto 级"补回归用例"卡（id = T-LC-<key>，allowed_paths = tests/**）
   ▼
用例合并进主干 → lessons.promote() 写进 projects/<pid>/lessons.yaml
   （带 evidence_path / case / commit / expires_at / status）
```

双轨的含义：**候选轨**（自动、可脏、允许重复出现）与**正式轨**（必须有用例钉住、
必须有复核期限）。两条不许合并成一条：

- 没被用例钉住的教训不许进正式库——否则经验库会变成"某次会话的牢骚集合"；
- 候选不许自动晋升为策略、权限或安全阈值——晋升只能由评审 + 人类签字；
- dry-run 记录**不得回流**为候选（演练自喂闭环会让系统越来越自信而事实未变）；
- 教训卡自身的失败**不得回流**（防自激振荡）。

晋升判据（写进卡，不靠临场判断）：

1. 同类错误出现 **≥ 2 次**（同一 symptom 归一化哈希再次命中），或
2. 涉及**不变量**（边界、阈值、权限语义、钱路、安全判定单点），或
3. 该错误的复现成本高于写一条用例的成本（典型：环境类、配置层级类、跨语言复制类）。

正式库条目的 `expires_at` 是复核期限（默认 180 天，复算
`grep -n "review_days" agentops_hub/lessons.py`；晋升条目时由 `lessons.promote()` 按它算出日期）。
过期条目要么更新期限、
要么置 `retired`，`lessons.check()` 会把"过期仍 active"报成 FAIL ——
经验库也会腐坏，不复核就是假资产。

### 2.1 候选轨有两个落点，别当成两份经验库

| 轨 | 位置 | 谁写 | 形态 | 复算/巡检 |
|---|---|---|---|---|
| 候选·机器轨 | `state/<pid>/lesson_candidates.jsonl` | `extract.py` 自动 | 按 symptom 归一化哈希去重，允许脏 | 该目录 gitignore，换机重来 |
| 候选·人读轨 | `docs/03_自我学习日志.md` | 编排者手工登记，编号 `HC-xx` | 症状/根因/修复/是否钉住，供人类复核 | `状态` 列里 `pinned` 必须能查到真实存在**且已被 git 跟踪**的守卫文件或测试（`HC-06`） |
| 正式·v2 | `projects/<pid>/lessons.yaml` | `lessons.promote()` | 带 `evidence_path`/`case`/`commit`/`expires_at` | `python3 -m agentops_hub.loop --check` 的 lessons 段 |
| 正式·v1 | `agentops/memory/lessons.yaml`（**gitignore**，模板 `lessons.example.yaml` 在库） | `memory/check.py` 巡检 | 同 schema 的 v1 形态 | `python3 -m agentops.memory.check`；不铺现场时用 `--file agentops/memory/lessons.example.yaml` 也能复算 → `LESSONS_OK count=5` |

四条口径：

- 人读轨不是第四份库，它是**晋升前的评审队列**：`HC-xx` 一旦钉住用例，就要在 v1/v2
  正式轨里落条目；只写日志不落库 = 该教训事实上没被收编（`docs/README.md` §4 第 1 条）。
- **模板必须自证**：`lessons.example.yaml` 里每条 `case`/`evidence_path` 都要在同一份干净克隆里存在，
  且 `memory.check --file <模板>` 要输出 `LESSONS_OK`。这两条已进门禁
  （`tests/test_doc_facts.py`，钉住教训 `HC-12`——它的原罪是把下游项目的实例当模板拷贝）。
  v1 正式轨文件不入库仍是刻意设计（运行现场），但复算入口已经从 `lessons.yaml` 挪到 `--file <模板>`，
  不再需要"按断口表人肉绕"。
- **复算前提是 `git clone`，不是 tarball**：模板里 `commit: HEAD` 要靠 `git rev-parse HEAD` 解析，
  而 `git archive`/发布快照摊开的目录没有提交历史，`memory.check` 于是整库报
  `commit=HEAD 但仓库没有提交历史` → `LESSONS_FAILED count=5`（教训 `HC-15`，未修）。
  快照分发只作阅读用；写"复算命令"时要连它的前提一起写。
- **本仓的正式轨没有可入库落点**：v1 文件被 gitignore、v2 要先在 `projects.yaml` 里把中枢自己
  登记成战线，而可入库的模板条数被用例钉死为 5（起步夹具不是账本）。因此本仓 `pinned` 只代表
  "用例存在且绿"，正式轨条目待人类裁定落点（逐条现状见 [`03_自我学习日志.md`](03_自我学习日志.md) 末节）。

## 3. KPI 五项与"只降不升"口径

| KPI | 定义 | 方向 | 谁采集 |
|---|---|---|---|
| 边界债务数 | 静态契约用例的违规条数（文件+行号清单长度） | **只降不升** | 工兵营卡的 evidence 输出 |
| 死代码占比 | 不参与编译/未被构建图纳入的主代码比例 | 只降不升 | 模块裁决卡 |
| 纯核覆盖率 | "零框架依赖领域核"的单测覆盖率 | 只升不降 | 门禁覆盖率执行 |
| 门禁基线 | 静态用例通过数（示例：某项目基线 532 passed） | **只升不降**，低于基线即 FAIL | `runs.jsonl` + 周报 |
| 卡返工率 / 评审驳回率 | 同 task 首条记录非 ok 的比例 / review 退回 in_progress 的比例 | 只降不升 | `runs.metrics()` |

三条口径纪律：

- **基线是"地板"不是"目标"**：任何使基线数字下降的卡直接判 FAIL，
  除非那张卡本身写明"为什么这 N 条用例应当退休"并有评审签字。
- **只降不升的量允许持平**，但持平要有原因（阻塞在某张 human 卡上），
  否则说明这一波没在推进。
- **KPI 只能由数据复算，不许手写**。周报（`report.py`）从 `runs.jsonl` 聚合，
  不重新编数字；文档里出现的每个数字旁边都要跟着它的复算命令。

## 4. 工具矩阵季度重排

"哪个档适合干哪类活"是**实测结论**，不是评测分数。每季度按 KPI 重排一次：

```
输入：门禁一次通过率、评审驳回率、每工具每类任务的返工率（全部来自 runs.jsonl）
动作：重写 projects.yaml 的 agent_cmd / complex_agent_cmd 选型 +
      编排文档里的"适合任务"列（季度快照另存，便于回看当时的判断）
约束：变更选型属 human 级签字范围；探针复测（R10）通过后才进执行链
```

配套的两条经验：

- 工具替代顺序要**预先写下**（例：某档 BLOCKED → 换哪一档 → 超时拆小重试 2 次后转哪档），
  否则现场会临时决定，临时决定等于没有决定。
- 通道不再可用时按 R11 从**全部配置面**摘除，不作兜底。

## 5. 跨项目模式库

新卡必须声明 `skill` / `origin` 指向模式库条目，让复用可被检索。
高价值模式（跨项目反复出现，值得单独成条）：

| 模式 | 症状 | 反制 |
|---|---|---|
| 文档宣称 vs 实测漂移 | 文档写的数字/目录态/配置态与实测不一致，两个项目双向复现 | R9 前提复测；文档里每个数字带复算命令 |
| 假绿灯 | 门禁绿是因为断言被删、阈值被降、测试被 skip | `guard.test_weakening()` 三种形态 + must-deny 评测 |
| done-but-not-merged | 卡 done 但产出没进主干 | R8 done 对账 |
| 跨语言逻辑复制 | 同一段安全判定在两种语言各写一份，改一处漏一处 | 单一真源查询 + 静态用例禁止复制常量 |
| 未跟踪目标走隔离 | 目标文件不在 HEAD，worktree 里没有它，改动落到主工作区 | R4 tracked 前置检查 |
| 声明了但没人跑 | 阈值/覆盖率/迁移工具写在配置里，CI 从不执行 | 把执行侧绑进构建生命周期，成为门禁 |

## 6. 自我升级（运行时版本）与它的边界

`selfupdate.yaml` 只登记**可回滚的 CLI 包升级**：先装进隔离前缀 → 冒烟命令绿 →
才升级全局 → 全局冒烟 + 健康检查 → 失败回滚，历史写 `state/selfupdate/history.jsonl`。

明确不在该通道内的东西（永远 human 级）：模型权重、容器镜像、Dockerfile、
网关配置热更、生产配置、真实库数据、实机动作。
"自动升级"的边界就是"失败时能一条命令退回去"，退不回去的不许自动化。

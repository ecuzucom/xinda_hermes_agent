# 01 · 架构与真源优先级

> 本文回答两个问题：**这套东西分几层**，以及**两层文档说法不一致时听谁的**。
> 命令速查见 [`../README.md`](../README.md)，文档索引见 [`README.md`](README.md)，
> 卡字段语义见 [`02-card-schema.md`](02-card-schema.md)。

## 1. 六层结构

```
┌──────────────────────────────────────────────────────────────────┐
│ L1 编排层（orchestration）                                        │
│    谁在什么隔离环境里做哪张卡、失败怎么退、什么时候进下一波        │
│    代码: agentops_hub/{loop,plan,config,executor,release}.py      │
├──────────────────────────────────────────────────────────────────┤
│ L2 方法层（method）                                               │
│    重构怎么做才不返工：ArchUnit-First / characterization /        │
│    纯领域核优先。这一层是文档主张，不是代码（见 05）              │
├──────────────────────────────────────────────────────────────────┤
│ L3 卡库（card library）                                           │
│    projects/<id>/backlog.yaml —— 唯一执行单元，schema 见          │
│    schemas/backlog.json；"聊天记录不算任务"                       │
├──────────────────────────────────────────────────────────────────┤
│ L4 门禁与守卫（gate & guard）                                     │
│    gate/fileops_gate.sh（合入前对账/tracked 前置/YAML 校验）      │
│    agentops_hub/guard.py（路径分级 + 内容红线 + trailer）         │
│    项目自带的 static/CI 命令，由 projects.yaml 的 gates 显式声明  │
├──────────────────────────────────────────────────────────────────┤
│ L5 评测（golden evals）                                           │
│    evals/cases/*.yaml：在临时 git 仓库里重演改动，证明守卫        │
│    "既放行正常、也挡住越权"；must-deny 少于 6 条即整轮不开工      │
├──────────────────────────────────────────────────────────────────┤
│ L6 经验库（lessons）                                              │
│    extract.py 蒸馏候选 → 补用例卡 → 用例合并后 lessons.promote()  │
│    晋升进 projects/<id>/lessons.yaml（带证据路径与复核期限）      │
└──────────────────────────────────────────────────────────────────┘
```

一次完整迭代穿过的路径：

```
卡(backlog.yaml) → 工单(plan.work_order) → 隔离 worktree(executor)
   → agent 执行(agent_cmd / complex_agent_cmd)
   → 门禁(gates) + 守卫(guard.evaluate) → ff-merge → 热重载 → 健康检查
   → 失败即 revert + 配置快照还原 → runs.jsonl 记账 → 候选教训 → 补用例卡
```

## 2. 顶层包地图：四个包 + 两份入库配置

六层是**职责分层**，不是目录分层。仓库里真实的顶层形态如下
（复算：`ls -d */`；模块数 `ls agentops_hub/*.py | grep -v __init__ | wc -l` = 13；
入库的根配置 `git ls-files -- '*.yaml' | grep -v /` = 2 行）：

| 顶层 | 职责 | 许可 | 与六层的关系 |
|---|---|---|---|
| `agentops/` | **v1 框架**：项目内闭环。子包 8 个 `loop`(backlog/plan)/`guard`/`evals`/`memory`/`checks`/`schemas`/`skills`/`upstream`，另有 4 个顶层模块 `inventory.py`/`report.py`/`runs.py`/`paths.py`（复算 `ls -d agentops/*/ \| grep -v __pycache__ \| wc -l` = 8、`ls agentops/*.py \| grep -v __init__ \| wc -l` = 4） | MIT（历史快照，见 `LICENSE-MIT`） | L3/L4/L5/L6 的 v1 实现；`agentops/schemas/backlog.json` 是 v1 卡库的字段真源（§2.1） |
| `agentops_hub/` | **v2 中枢**：workspace 级自迭代（config/plan/executor/guard/release/evals/extract/lessons/runs/report/selfupdate/loop/util，13 模块） | Apache-2.0 | L1~L6 的 v2 实现 |
| `hermes_board/` | **只读观察子系统**：采集各 agent CLI 会话转录/事件流 → 九态收口（状态清单以 `python3 -c "from hermes_board import errors; print(errors.TASK_STATUSES)"` 为准；增删一个状态要同时改 `tests/test_store_schema.py` 的断言和本行措辞，那条用例先红就是提醒，别背数字） → 归因 → KPI → Web 看板（纯标准库，SQLite `mode=ro`、只 GET、不写任何被观察仓） | Apache-2.0 | 不在六层执行链内；为 L6 提供观测输入 |
| `oagent/` | 本地小模型 agent（chat/run/sessions/models/reflect/lessons），`lane: local` 档的被派发方之一；reflect/lessons 只写 SQLite candidate，仅人工 approved 才重建 promoted.md 注入提示词 | Apache-2.0 | 执行链末端的一个 CLI，不是编排层 |
| `gate/` `evals/` `policies/` `schemas/` `templates/` `examples/` `scripts/` `bin/` | 门禁脚本、golden 评测集、路径红线、schema 真源、模板、示例夹具、伴生工具、安装入口 | — | L4/L5 的落点 |
| `registry.legion.yaml` | 战线登记表（divisions：谁执行、拿什么门禁、真源在哪、当前缺口） | — | 用 `scripts/legion_check.py` 对账，`drift=0` 才算数 |
| `selfupdate.yaml` | 运行时自升级登记：npm 全局包（`hermes-agent`）的来源、冒烟判据与隔离前缀 | — | 升级的是 agent 本体，不在六层执行链内；模型权重/镜像按 human 级走，不经这条通道 |

> 根层实有 **3** 个 YAML（复算 `ls *.yaml`），第三个是 `projects.yaml`：它被 `.gitignore`
> 判为本机接线现场，**不算入库配置**（§4 第三条配套规则 + 教训 `HC-16`）。
> 上面那行「两份」只统计入库的，别把 `ls *.yaml` 的 3 当漂移。

### 2.1 v1 与 v2 的关系（读者最容易搞错的一点）

两套框架**同时在册**，不是"旧的已被取代"：

- **v1（`agentops/`）是被三个目标项目实际使用的方言**——三战线台账
  （`AG-15`、`XD-01`、`YY-01.5`、`FC-01`）全部按 `agentops/schemas/backlog.json` 校验，
  由 `scripts/agent_loop_tick.py` + hermes profile 派单。
- **v2（`agentops_hub/`）是中枢化重做**：多项目 workspace 级、worktree 隔离、
  ff-merge + 回滚网、`lane` 分档、golden 评测集在 `evals/cases/`。卡 ID 用 `T-` 前缀。
- **判据**：`plan --check` 该敲哪一条，取决于台账用哪套 schema（见 `02-card-schema.md` §0）。
  两套的字段集、ID 正则、`owner` 是否受枚举约束**都不相同**，混用会写出校验不过的卡。
- 收敛方向（尚未完成，属规范层主张）：v2 吸收 v1 的 `checks/`（暂存压力、阈值单源、
  MCP 面漂移）与 `inventory`，v1 停止新增能力只接受修复。任何一侧的能力迁移都必须
  带来一张卡 + 一次评测复算，不许顺手改。

## 3. 模块地图（v2 中枢的 13 个模块）

| 模块 | 职责 | 关键不变量 |
|---|---|---|
| `config.py` | 读 `projects.yaml`，回答"迭代谁、怎么验、怎么重载" | 未登记项目一律拒迭代；`repo` 必须是独立 git 仓根 |
| `plan.py` | 卡状态机、选卡、工单生成 | 选卡只到 `max_risk=confirm`；`blocked` 必须带 note |
| `executor.py` | worktree 隔离 + 治理文件哈希快照 | 主工作区脏则不开工；越出 `allowed_paths` 即 denied |
| `guard.py` | 路径分级 / 删测试 / 放宽断言 / 内容红线 / trailer | 未登记路径默认 confirm；红线命中不可洗白 |
| `release.py` | 门禁 → `--ff-only` → 快照 → 重载 → 健康 → 回滚 | 只用 `revert`，不用 `reset --hard` |
| `evals.py` | golden 评测集重演 | 每轮开跑前自证，红则整轮 abort |
| `extract.py` | 遥测采集 + 经验蒸馏（LLM 优先，启发式兜底） | dry-run 记录不得回流成候选 |
| `lessons.py` | 候选去重、校验、晋升 | 没被用例钉住的教训不许进正式库 |
| `runs.py` | 每轮一条 JSONL | "一次通过"= 同 task 首条记录即 ok |
| `report.py` | 周报聚合 | 只聚合不重新编数字 |
| `selfupdate.py` | 运行时 CLI 的 staging 升级与回滚 | 权重/镜像不在本通道（human 级） |
| `loop.py` | 把上面这些串起来 + `--check` 体检 | 全局锁 `state/loop.lock`，单写者 |
| `util.py` | 原子写、schema 校验、git 子进程封装 | 纯标准库 + pyyaml + jsonschema，缺依赖硬失败 |

## 4. 真源优先级与冲突裁定

多层文档必然互相矛盾。裁定顺序**固定**，从高到低：

```
1. 安全红线（不可协商，人与 agent 同等生效）
2. policies/<id>.yaml + templates/ + schemas/      ← 机器可判定且入库的那一半
   （projects.yaml 属于本机接线现场，见下方第三条配套规则）
3. 项目自身的 AGENTS.md / doc/                     ← 项目层工程规范
4. 本仓规范层文档（01~07、09-glossary、adr/）       ← 长期口径，含方法层主张（05）
5. 本仓记录层文档（00_~09_）                        ← 时点快照，只追加不改史
6. 波次建议 / 排期（本仓不含真实排期）
7. 任何会话里的口头约定                             ← 最低；不落卡就不算数
```

四条配套规则：

- **能落进 (2) 的绝不留在 (4)**。一条约束若能写成 `tiers`/`redlines`/静态用例，
  就必须写成那样；写在文档里的约束一周后会被绕过（本框架的第一批事故就是这么来的）。
- **上层压制下层，下层不得放宽上层**。项目 AGENTS.md 不能把 `policies` 里的 human 路径
  改成 auto；想改只能改 `policies` 本身，而改 `policies` = human 级 + 人工签字。
- **同一事实只允许一个真源，而且真源必须是入库的那一份**。`repo`/`gates` 的字段契约在
  `schemas/projects.json`、可抄的口径在 `templates/projects.example.yaml`；`projects.yaml`
  只是本机把这两者接到真实路径上的**现场**，含绝对路径所以 `.gitignore` 命中，并且**不参与
  example 回退**（理由见 [`adr/0007-runtime-state-example-fallback.md`](adr/0007-runtime-state-example-fallback.md)）。
  因此文档里复述某个项目的门禁命令时，对账口径写成「本机 `projects.yaml` 里该战线的 `gates`
  （裸克隆上没有这个文件，要自己 `cp templates/projects.example.yaml projects.yaml` 再接线）」，
  不要写成「直接 `cat` 那个现场文件」的形态——新克隆上没有它，那条评论命令必然落空
  （实测 `CHECK_FAILED projects=0`），
  而"声明了却没机器在跑"正是 `06` §5 模式库里那条「声明了但没人跑」。
- **规范层与记录层各管一段**（`NN-kebab.md` vs `NN_中文.md`，见 [`README.md`](README.md) §1）。
  记录层是时点快照，只追加与就地加 ⚠ 更正注记，不改写历史；规范层是长期口径，
  改它等于改以后所有卡的判据。记录层里的实测若推翻规范层数字，**以实测为准并回改规范层**。

## 5. 编排层与方法层的关系

编排层管"派与收"，方法层管"怎么改才不返工"。方法层**不改写**编排层的结构章节
（架构图、SOP、红线），只在其 SOP 之上追加波次与角色编制。落到仓库里就是：

- 改 `loop.py` / `guard.py` / `evals/cases` / `policies` = 改门禁本身，human 级；
- 改文档里的方法论 = 普通 PR，但必须同步改 `docs/` 与模板，不允许只改一处；
- 二者的共同产物永远是一张卡，而不是"某次会话里的口头约定"。

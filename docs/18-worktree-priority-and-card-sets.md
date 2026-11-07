# 18 工作树读数、优先级控制与卡片集（需求）

> 规范层。三组需求：**FR-W** 看板把「这张卡到底跑在哪个工作树」说出来；
> **FR-P/FR-D9** 把优先级从卡面一路管到派单与看板；**FR-S/FR-G** 卡片集
> （卡库层要不要实体，与看板层要不要分组视图，是两件事，分开裁定）。
>
> 真源分工（本文只补这三页没有的面，不另立第二真源）：卡字段语义在
> [`02-card-schema.md`](02-card-schema.md)，门禁规则原文在
> [`03-gate-rules.md`](03-gate-rules.md)，角色枚举在
> [`04-legion-roles.md`](04-legion-roles.md)，下发与查看的既有判据在
> [`14-task-dispatch-and-execution-view.md`](14-task-dispatch-and-execution-view.md)。

## 0. 基线读数（引用前当场复算，`HC-02` 同族）

| 读数 | 复算命令 |
|---|---|
| 看板表里有工作树列，本仓观察面一个都不渲染：命中 0（**立项时读数**，现已渲染，见 §1.1） | `grep -c workspace hermes_board/kanban.py` |
| inspect 板 63 张卡：`dir` 36 / `scratch` 27，`branch_name` 非空 **0**、`worker_pid` 非空 1（2026-11-07 复算） | `sqlite3 <HERMES_HOME>/kanban/boards/inspect-robot-ws/kanban.db "SELECT workspace_kind,COUNT(*) FROM tasks GROUP BY 1"`；同库 `SELECT COUNT(branch_name) , COUNT(worker_pid) FROM tasks` |
| 四列在工作树形态列里都存在（`workspace_kind`/`workspace_path`/`branch_name`/`project_id`），worker 两列也在（`worker_pid`/`worker_started_at`）；`worker_started_at` 实测是 `<启动纪元>\|<起始时刻>` 串，不是纯时刻 | 同库 `PRAGMA table_info(tasks)`；`SELECT worker_pid, worker_started_at FROM tasks WHERE worker_pid IS NOT NULL` |
| 全厂四张板里 `git` 工作树卡为 0：inspect 63（dir 36/scratch 27）、xinda-zy 22、yiye-main 4、hermes-agent 0 | 逐库 `SELECT workspace_kind, COUNT(*) FROM tasks GROUP BY 1`（只读） |
| 看板侧急迫度实测只用 0/1/2 三档（与卡面的百分档不是同一个域） | 同库 `SELECT DISTINCT priority FROM tasks ORDER BY 1` |
| 结构链真实存在：inspect 板 `task_links` 24 条、created 事件带 `creator_task_id` 27 条；xinda 板 6/6；yiye 与本仓板 0/0 | `PYTHONPATH=. python3 -m hermes_board kanban --json`（读 `link_evidence`） |
| 上游建卡面支持四种工作树形态与三个本仓未用的入参（「未用」是立项时读数，现已全部接上） | `hermes kanban create --help`（`--workspace` 文档串写着 `scratch`、`worktree`、`worktree:<path>`、`dir:<path>`，另有 `--branch`、`--priority`、`--parent` 可重复） |
| 本仓派单只放行 `dir:` 一种，且缺省拿看板 `default_workdir` 顶上（**立项时读数**；现四种形态都可显式指定，缺省位仍未动，见 `14` FR-D8 与 §6） | `hermes_dispatch/cli.py` 的 `--workspace` 校验分支与 `board.get("workdir")` 缺省位 |
| 优先级域三处不一致：规范层字段表写 `int 0..9`，v1 方言 schema 放行 `0..100`，v1 现网卡真用 20..100（**立项时读数**；域已由 `02` §4.1 一处写明并对账，schema 的界未收拢——那属人类档） | `grep -n priority docs/02-card-schema.md`；`grep -n maximum agentops/schemas/backlog.json schemas/backlog.json`；`grep -ho "priority: [0-9]*" agentops/loop/legion-backlog.yaml \| sort -u \| tail -3` |

被 `14` §1 那条「状态是声明、run 是事实」管用的同一形状的第二条：**急迫度也是声明**。
卡面写 90 的卡，派到看板上以后 `priority` 归 0/1/2 档，取卡顺序由不得卡面说话。

## 1. FR-W 看板工作树读数（实现面：`hermes_board/kanban.py`、`hermes_board/web.py`）

| 编号 | 需求 | 判据 |
|---|---|---|
| FR-W1 | 观察卡补四读数：`workspace_kind`、`workspace_path`、`branch_name`、`project_id`。老库缺列时留空并报「读不到」，不许判错、不许拖垮整张快照 | 沿用 `_last_runs` 那条同一姿势（列不存在 → 空，不抛） |
| FR-W2 | `scratch`（临时工作树）与 `dir` 分面统计并单列播报：看板文本、Web、`kpi` 三处同一判据出数 | 现网 inspect 板必须报出 27 张 `scratch`，且三处数字当场可对上 |
| FR-W3 | 运行中卡把 `worker_pid`/`worker_started_at` 与两张时钟并排显示；**时钟口径仍归 `kanban`（FC-36），僵死判定不许反过来依赖 pid** | 新字段只进展示面，`stalled`/`overrun`/`unmeasured` 的计算式零改动 |
| FR-W4 | 只读边界不外扩：新读数一律走既有 `mode=ro` 连接，不新建库、不落 `-wal`/`-shm` | 与 FR-V6 同一条用例形状（跑完板目录零新文件） |
| FR-W5 | 工作树路径可能写着本机绝对路径 → 默认渲染只出末段/相对形态，全路径需显式开关；隐私判据引用 `scripts/check_privacy.py` 的既有口径，不在此重述 | 默认输出里不得出现本机 home 前缀 |

### 1.1 落地状态（2026-11-07 复算）

五条都已落。三处需要写清的实现口径：

- **FR-W2 的「三处」是哪三处**：文本 `kanban.render()` 的板头 `工作树={…}`、
  `--json`/`/api/kanban` 的 `workspace_counts` 字段、Web 的板头 pill + 逐板 KPI 行。
  三个入口都调 `hermes_board.kanban.workspace_counts()` 这一个函数，服务端与前端不各自数。
  `hermes_board/kpi.py` **不并入** —— 它算的是会话转录那张中枢库的九态口径，把看板卡
  的分面接进去就是 §6 禁止的那次并档（FC-23）。
- **0 张 worktree 有两种解释**，必须分开报：真的没有工作树卡，还是这个库根本没有
  `branch_name`/`project_id` 列。后者由板级 `workspace_columns_missing` 说清，
  逐张读数留空而不是补 0（FR-W1 的「留空并报读不到」）。
- **FR-W3 的 pid 只进展示面**：`stalled`/`overrun`/`unmeasured` 三条算式一字未改，
  仍只认 attempt 时钟 + 心跳（FC-36）；`worker_started_at` 的串形态读不成时刻时如实留空。
  `worker_pid` **不进** `signature()`——监听指纹加了会漂动的量，就成了刷屏机。
- 顺带补了一条运行中播报栏：原先运行卡只有被统筹链上时才出现在文本里，
  「现在谁在跑」得碰运气；pid 要有可见性（FR-W3），这张栏就得先存在。

## 2. FR-P 优先级控制（卡库 → 派单 → 看板，三段同尺）

| 编号 | 需求 | 判据 |
|---|---|---|
| FR-P1 | 优先级**域**以 `02-card-schema.md` 的字段表为唯一真源：要么一行写明两个方言各自的域，要么两侧 schema 的 `minimum`/`maximum` 收拢成同一档 | 新增用例逐方言比对「字段表声明的域 == 该方言 schema 的界」，不一致即红（今天这条不存在，所以 §0 那处不一致没人拦） |
| FR-P2 | 方向与依赖相容**不重开**：数字越大越急、`priority(dep) > priority(卡)` 沿用 FC-12 裁定与既有用例；本需求不改方向、不改分母 | `tests/test_doc_facts.py::test_priority_direction_docs_templates_and_code_agree` 必须继续绿，且不许被改写来迁就新域 |
| FR-P3 | 派单把卡面急迫度带到看板（hermes 的 tiebreaker 入参）。映射必须写在卡面上并给实测依据（看板现网只用 0/1/2，映射不许凭想象）；带不过去时**不许静默丢**：要么拒绝，要么在回显里明写「未透传」 | `hermes_dispatch` 的用例断言：卡面高档与低档各一张，投到看板上的读数差异可复算；未透传路径必须打话 |
| FR-P4 | 声明与事实并排：同一张卡的「卡库 priority」与「看板 priority」在观察面同时可见，不一致单列漂移 | 判据只做「发现并判红」，**不做自动仲裁改写**（沿用 FC-58 那条同一口径） |

### 2.1 落地状态（2026-11-07 复算）

- **FR-P1 已落**：域写在 `02-card-schema.md` §4.1（两方言各自的界 + 看板 tiebreaker 档），
  对账用例是 `tests/test_doc_facts.py::test_priority_domain_table_matches_both_dialect_schemas`
  ——逐方言比「§4.1 声明的域 == 该方言 schema 的 `minimum`/`maximum`」，另核看板的
  `0/1/2` 三档与 §0 那条实测一致。§0 那处三处不一致从此有人拦。
- **FR-P2 未动**：方向、排序键、依赖相容约束一条都没改，
  `test_priority_direction_docs_templates_and_code_agree` 原样绿。
- **FR-P3 已落**（在派单面的编号是 `14` 的 FR-D9）：卡面 0..100 先归一到 0..9 再压三档
  （`card_priority_tier`，唯一实现位），回显三种话各说一件事——「未指定」「未透传」
  「卡面=N → 看板=T」。映射的实测依据就是 §0 那条 `SELECT DISTINCT priority`。
  **已知的量纲冲突如实留在用例里**：两方言共用一个整数面，v1 的 10..39 压出来比 v2 的
  5..9 还低一档，所以单调性只声明在同方言内（`test_card_priority_tier_is_monotonic_within_each_dialect`）；
  要不要收拢两方言的域属人类的卡库决策，本卡不改 schema。
- **FR-P4 已落，但「声明」那一侧只到派单台账**：`status` 拿 `HERMES_HOME/logs/hermes_dispatch_audit.jsonl`
  里这张卡当初的 `declared_priority` 与看板读数并排，差档即打「漂移」，不改写。
  卡库 `backlog.yaml` 的 priority 没有接进来——那是 v2 中枢的另一个存储面，接进来就要并
  两套口径（§6 禁止，FC-23）。没有派单记录的卡直说「无从对照」，不补一个 0 假装一致。

## 3. FR-S 卡片集实体 与 FR-G 看板分组视图（先裁定，再落码）
| 编号 | 需求 | 判据 |
|---|---|---|
| FR-S0 | 先裁定形状，不许默认落字段：候选 A＝卡库新增 `card_set` 字段＋集内约束；候选 B＝卡库不动，看板用既有父卡链聚合成组。**默认取 B 作只读视图**，A 单独走人类裁定 | 裁定落 `02-card-schema.md` 字段表与本 §，两处同一句话；未裁定前任何实现卡不得把 A 当既成事实 |
| FR-S1 | 取 A 才适用：字段进两个方言 schema、必填位写明、`plan --check` 校验三件事（集 id 合法、同集 objective 不重复、跨集 `depends_on` 必须显式而非隐式默认） | 逐条一个红用例（含「同集两张卡 objective 相同」这一例） |
| FR-S2 | 取 A 才适用：台账镜像行追加式同步（人读视图 `docs/04_军团台账.md` 与各战线 `doc/13` 手册），既有行不回改 | 镜像与卡库的张数当场可复算（`HC-02` 口径） |
| FR-G1 | 看板按父卡聚合出「一批卡」的合计：张数、闭环未跑成数、受阻数、预算带。**归属两条通道，优先结构链**（`task_links` 与 created 事件的父 id），无链时退回时间窗并如实标注 `attribution`（沿用 `14` 的既写口径） | 现网 inspect 板分组数与 `link_evidence` 实测计数当场可对账 |
| FR-G2 | 集的失败率**不许并进单卡分母**（FC-23/FC-31 同一裁定：并档会让分母随排队长度漂移），组内合计只作单独一行读数 | 单卡口径的用例继续绿；组视图另出一条用例 |
| FR-G3 | Web 与文本两处同一出数函数，不许各算一份；无链的板（yiye、本仓板）必须如实显示 0 组，而不是把无链卡错聚成一组 | 两个入口的组数当场相等；0 组形态有专门用例 |

## 4. 接口与退出码

本页**不预先承诺尚未实现的命令形状**：`tests/test_doc_facts.py::test_documented_cli_flags_match_the_parser`
会把规范层写的每条本仓命令与 parser 声明对账，写了 `--priority` 而 parser 还没有就是红。
接口真源仍是
[`14-task-dispatch-and-execution-view.md`](14-task-dispatch-and-execution-view.md)
§3——FR-W/FR-P3 落地时已把 `--workspace`/`--branch`/`--project`/`--priority`/`--parent`、
`control`/`adjust` 两个子命令与 `--full-paths` 补写进那一节；`hermes_dispatch` 也已加进
该用例的本仓入口白名单（`_OWN_ENTRY_ROOTS`），此前它不在名单里，`14` §3 写什么 flag 都不核。
FR-S/FR-G 未落地，本页仍不为它们写命令形状。

## 5. 验收（机判）

- `tests/test_worktree_readings.py`：**已落**——FR-W1（四读数与缺列容错）、FR-W2（分面
  只有一个出数函数、文本/JSON/Web 三处对账）、FR-W3（pid 只进展示面，三条判据算式零改动）、
  FR-W4（跑完板目录零新文件）、FR-W5（默认不出本机绝对前缀，`--full-paths` 才出）。
- `tests/test_board_readonly.py`：FR-V2 的 outcome 标签单一真源（走 `/api/filters`）。
  `workspace_kind` 的标签面另由 `tests/test_worktree_readings.py::test_workspace_kind_labels_have_a_single_source`
  核：映射表与 HTML 各写一遍中文就是 FR-W2 禁止的第二处出数点。
- `tests/test_doc_facts.py`：FR-P1 的域对账用例（`02` §4.1）；FR-P2 的方向用例继续绿；
  `14` §3 每条 flag 与 parser 声明对账。
- `tests/test_hermes_dispatch.py`：FR-W 启动面（四种工作树形态、`--branch`/`--project` 配对、
  缺省位未改）、FR-P3（三档映射 + 三种回显话）、FR-P4（漂移只播报不改写）、
  `control` 的动词白名单与参数形状、`adjust` 的 `edit`+`set-model`。
- `tests/test_card_sets.py`（FR-S0/FR-G1/G3）：**未落**——FR-S0 的 A/B 裁定与 FR-G 的分组视图
  都还没实现，这条仍是待办判据，不代表现状；不许把它当已完成来引用。
- 全部收口判据同一条：`bash scripts/all_gate.sh` → `ALL_GATE_OK`。

## 6. 边界（不做什么）

- **不改 hermes 本体配置、不启停 timer/unit**（人类档，FC-09/FC-11 口径）。
- **不自动仲裁**：`status`、`priority`、集归属三处都只判红不改写。
- **不把 `scratch` 工作树的内容读进看板**：只报类型、路径末段与存在性。
- **不并看板状态机与九态会话口径**（FC-23）。
- 派单缺省工作树位（`scratch` ↔ 看板 `default_workdir`）的改动属**行为变更**，
  与 FC-11 的并发配额（≤3 并行 + 单写者）互相影响，落 `human` 档：先出读数与代价，不直接改默认。

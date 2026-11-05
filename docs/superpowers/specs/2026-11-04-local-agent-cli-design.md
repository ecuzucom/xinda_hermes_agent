# 本地化 Agent CLI 与只读执行看板设计

## 1. 意图与目标

本设计在现有 `oagent + hermes_board` 上补齐一套本地优先、可观测、可回溯、可分析的 Agent 执行系统。`oagent` 负责 Ollama 推理、工具执行和原始事件落盘；`hermes_board` 负责把原始事件派生成任务、指标、异常和经验。两者不合并成新的执行内核，也不把 `agentops_hub` 的编排职责搬进 CLI。

目标是让用户既能进行交互式会话和一次性任务，也能回答“任务为什么失败、时间花在哪里、哪些工具或策略值得复用”。所有分析必须能回到结构化事件证据，不能依赖临时翻聊天记录。

### 交付目标

- 本地或远程 Ollama 推理，交互式 `chat` 与一次性 `run`。
- 文件、搜索和 shell 工具，以及 `ask/auto/plan` 权限控制。
- 会话保存、恢复、历史查看和可恢复的上下文压缩。
- 每回合独立的模型、工具、错误和 token 统计。
- 明确的九态任务收口，以及任务级超时、用户中断和僵死恢复。
- 只读 SQLite/Web 看板，组合筛选、失败证据链和异常检测。
- 规则化与模型辅助经验提炼，人工审批后生成系统提示词候选。
- Markdown、JSON、CSV 报告和完整自动化测试。

### 非目标与反目标

- 不重写 Ollama 客户端，不引入新的 Agent 框架或 Web 框架。
- 不让看板修改原始会话、消息转录或遥测事件。
- 不把模型生成的经验直接注入正式系统提示词。
- 不用“进程仍在运行”掩盖缺失终态，也不把排队任务伪造成失败。
- 不记录完整敏感文件内容、凭据或不必要的工具输出原文。
- 不把本次改造扩展成多租户服务、分布式调度器或云端控制台。

## 2. 方案选择

### Approaches

1. **复用并补齐（已选择）**：保留 `oagent` 执行链和 `hermes_board` 派生链，修复统计、状态与恢复问题，再扩展分析和经验能力。改动集中、兼容现有日志，交付风险最低。
2. **重构统一内核**：重新抽象会话、执行、事件和分析为另一套内核。接口可以更整齐，但会同时重写已经可用的 Ollama、工具和适配器，迁移成本高。
3. **只交付设计**：风险最低，但无法满足用户要求本轮完成全部能力。

选择方案 1。实施顺序先打通 MVP 的“执行 → 事件 → 派生 → 看板”，再完成增强分析；本轮最终交付两者，而不是把增强留成未实施清单。

## 3. 产品边界与数据流

```text
用户指令
  → oagent CLI（chat/run，任务画像、权限模式、总超时）
  → Session + Agent
  → Ollama / Tools
  → 原始会话与 segments JSONL
  → hermes_board sources/adapters（只读）
  → derive + reconcile
  → 派生 SQLite（tasks/tool_calls/model_calls/events/runs/issues/lessons）
  → KPI / 异常检测 / 规则经验 / 模型经验
  → 只读 Web + Markdown/JSON/CSV

派生任务证据
  → oagent reflect 组合根
  → hermes_board.reflection（注入 chat_fn，不反向依赖 oagent）
  → SQLite lessons(status=candidate)
  → 人工 approve/reject
  → promoted.md（仅已批准内容进入后续系统提示词）
```

模块边界：

- `oagent` 是唯一执行写者，只写自己的会话、上下文和遥测文件。
- `hermes_board` 只读原始文件，只写自己的派生数据库和报告。
- Web 服务不执行 ingest/analyze，不获得可写 SQLite 连接，不提供写路由。
- 模型反思只消费派生、脱敏后的证据，不直接读取完整原始转录。
- 经验审批是独立 CLI 管理动作，可写派生 lessons 与 `promoted.md`，不属于 Web 观察接口。

## 4. Agent CLI 与会话合同

### 4.1 命令接口

保留现有命令并补充统一参数：

```text
oagent chat [--resume ID] [--task-type TYPE] [--prompt-profile PROFILE]
            [--timeout-sec N] [--mode ask|auto|plan]
oagent run [TASK|-f FILE] [--session ID] [--cwd DIR] [--json]
           [--non-interactive] [--task-type TYPE] [--prompt-profile PROFILE]
           [--timeout-sec N] [--mode ask|auto|plan]
oagent sessions [ID] [--tail N] [--json]
oagent models
oagent reflect [--session ID|last] [--model MODEL] [--db PATH]
oagent lessons [--db PATH] [--status candidate|approved|rejected]
               [--approve LESSON_ID|--reject LESSON_ID] [--verbose]
```

`task_type` 是规范化短标识，未提供时为 `general`；`prompt_profile` 未提供时为 `default`。它们写入每个 turn，而不是只留在进程参数中。提示词 profile 只选择已配置的命名策略，未知名称硬失败，不允许静默回退到 default。初版配置使用现有 `config.json` 的 `prompt_profiles` 映射，键为 profile 名，值为追加到基础系统提示词的策略文本。

`run --json` stdout 只输出结果 JSON；非 success 返回非零退出码。结果包含 `session_id/turn_id/run_id/status/error_type/error/started_at/ended_at/duration_ms/steps` 以及本回合模型、工具、错误和 token 计数。

每个 turn 的总 deadline 默认 1800 秒，可由 `OAGENT_TASK_TIMEOUT` 和 `--timeout-sec` 覆盖，必须为正数；模型单次请求仍沿用现有 300 秒超时。chat 的每个用户回合与 run 的一次任务都受总 deadline 约束。

### 4.2 每回合统计与状态

一个用户 turn 是看板中的一个 task。每次 `run_turn()` 创建独立 `TurnStats`，返回值与 `turn.finished` 使用同一份快照；Agent 生命周期汇总仅用于 `/status`，不得混入单回合指标。

九态定义：

| 状态 | 是否终态 | 含义 |
|---|---|---|
| `queued` | 否 | 已入队尚未执行，主要由外部 CLI/计划源产生 |
| `running` | 否 | 正在模型推理或工具执行 |
| `awaiting_human` | 否 | 正在等待真实的人工确认 |
| `success` | 是 | Agent 明确完成并给出结果 |
| `failed` | 是 | 工具、模型、输出、遥测或规划失败，且不属于更具体终态 |
| `interrupted` | 是 | 用户中断，或进程消失后由 reconcile 收口 |
| `timeout` | 是 | 总任务 deadline 或模型/服务超时 |
| `quota_limited` | 是 | 唯一阻断原因是配额/限流 |
| `denied` | 是 | 用户拒绝，或非交互模式遇到必须确认的操作 |

操作系统返回的权限不足属于 `failed + permission_denied`；只有策略或用户拒绝执行才使用任务状态 `denied`。达到 `max_steps` 或检测到无进展重复循环属于 `failed + planning_nonconvergence`。同一工具同一输入重复失败不得无限继续。

总任务超时时，剩余预算传递给模型与可支持的工具调用；到期后不再启动新调用，写入 `timeout` 终态。`KeyboardInterrupt` 写 `interrupted`。交互模式等待确认时为 `awaiting_human`；非交互模式不能等待，直接 `denied`。

成功率只以六个终态为分母：`success / terminal`。失败率是非 success 终态占比；`queued/running/awaiting_human` 单独展示活跃数，不进入成功率或失败率分母。平均耗时只统计具有有效起止时间的任务。

### 4.3 会话与压缩存储

每个会话继续使用唯一 ID，目录调整为：

```text
~/.oagent/sessions/<session_id>/
  meta.json             会话元数据与当前上下文版本
  messages.jsonl        追加式完整转录，不因压缩改写
  context.json          原子替换的当前活跃上下文
  compactions.jsonl     压缩时间、原因、摘要、保留范围和 token 快照
~/.oagent/logs/sessions/<project_id>/<session_id>/segments/
  <run_id>.jsonl        结构化执行事件
```

新消息同时更新完整转录与活跃上下文。自动或 `/compact` 压缩后，完整转录保持不变，活跃上下文由“压缩摘要 + 最近保留消息”组成。恢复时优先加载与 meta 匹配的 `context.json`；旧会话没有该文件时从 `messages.jsonl` 重建。context 损坏时发出明确警告并回退完整转录，不能静默丢失历史。

## 5. 工具安全与遥测可靠性

保留 `shell/read_file/write_file/edit_file/list_dir/search`。路径判定统一使用解析后的真实路径与 `commonpath`，防止 `..` 或符号链接绕过工作区；敏感路径优先按高风险处理。shell 安全判定覆盖管道、重定向、命令替换和链式命令，不能只按首个命令词判断。

- `plan`：仅只读工具。
- `ask`：写入、普通 shell 和高风险操作按规则确认。
- `auto`：普通修改可自动执行，高风险操作仍需确认。
- 所有模式都不能自动批准明确危险操作；非交互无法确认时写 `denied`。

事件信封版本化为 `oagent.events.v1`，字段为：

```text
schema_version, event_id, ts, seq, level, type,
session_id, run_id, turn_id, loop_id, request_id, tool_call_id, data
```

`turn.started` 带任务描述摘要、模型、权限模式、task_type、prompt_profile 和总 deadline。`turn.finished` 显式携带九态之一、error_type、error_detail、起止时间、duration_ms、steps、模型/工具/错误次数、input/output tokens、human_wait_ms 和结果摘要。`run.started/run.heartbeat/run.finished` 带 pid、起止时间和最后心跳，用于崩溃后的状态收口。

派生器优先采用 `turn.finished.data.status/error_type`；旧日志缺少显式字段时沿用现有推断，保证兼容。

遥测写入失败不得被静默吞掉：启动时无法写事件则任务不执行；运行中写失败则以 `failed + telemetry_write_failed` 返回非零，并尽力写终态和 stderr 诊断。所有事件数据继续递归脱敏、限制文本大小；遥测故障不能制造一个表面 success 的任务。

## 6. 派生存储与状态收口

SQLite 仍是派生事实库，采用 WAL、幂等 upsert、文件指纹增量采集和差量补列迁移。新增维度而不是另建平行数据库：

- `tasks`：`task_type`、`prompt_profile`、显式状态原因、完整计数与结果摘要。
- `runs`：`ended_at`、`last_heartbeat_at`、`status`、`exit_code`，由 run 生命周期事件真实写入。
- `events`：schema 版本和 event_id 关联信息，支撑任务证据时间线。
- `lessons`：`source`、`sample_size`、`metrics_json`、`evidence_tasks`、`status`、`source_digest` 和审批时间。
- 必要索引覆盖 status、model、tool、task_type、prompt_profile 和时间组合查询。

reconcile 规则：

- 有显式 `turn.finished` 时以它为最高优先级。
- running 在 run 仍存活且心跳新鲜时保持 running。
- run 已结束或进程不存在，且任务超过现有 120 分钟僵死阈值时，收口为 `interrupted`。
- awaiting_human 在对应 run 仍存活时保持等待；run 已消失且超过阈值时收口为 `interrupted`，不能永久等待。
- queued 只进入长时间排队异常列表；没有执行证据时不伪造执行终态。
- 缺失终态但仍有新鲜事件的任务不被提前收口。

## 7. 失败归因与异常检测

保留现有七类问题域，并确保错误类型覆盖：

- `model_unavailable`
- `network_timeout` / `service_timeout`
- `tool_execution_error` 及具体工具错误
- `context_too_long` / `compression_failed`
- `planning_nonconvergence`
- `permission_denied` / `user_denied`
- `output_format_error`
- `repeated_tool_waste`
- `quota_limited`
- `telemetry_write_failed`

归因优先级必须先识别显式终态与 error_type，再分析模型调用、工具调用和事件证据。一个任务可保留主要 error_type，同时在 issues 中记录多个证据，不用 429 等次要噪声覆盖真正的构建或工具失败。

异常检测至少包括：

- 同项目、同错误指纹反复失败，以及后续是否自愈。
- 同任务同工具同输入重复调用，标注重复次数、错误次数和结果相关性。
- 长时间 queued、running 无心跳、awaiting_human 僵死。
- 高模型重试、高空响应、高工具错误率和反复不收敛。
- 成功但耗时显著高于同 task_type 基线的任务，作为拆分候选。

任务详情提供一条证据时间线：任务摘要、终态和原因、模型请求/重试、工具输入摘要/退出码/错误、权限事件、压缩事件和最终事件。报告解释“为什么失败”和“下一步建议”，但不展示敏感原文。

## 8. 看板信息架构与接口

页面分为六个区域：

1. 全局筛选：CLI、状态、模型、工具、task_type、prompt_profile、项目、since/until。
2. 总览：总任务数、终态数、成功率、失败率、活跃数、平均/最长耗时、token 与调用量。
3. 状态与趋势：九态分布、每日任务/失败趋势、长时间排队和僵死任务。
4. 失败与异常：失败任务列表、主要原因、复发、重复浪费、高重试和不收敛。
5. 任务证据详情：点击任务查看模型、工具、权限、压缩和事件时间线。
6. 经验与策略：候选/已批准经验、task_type 失败率、工具错误率、模型与 prompt_profile 效果比较。

只读 GET API：

```text
/api/filters
/api/summary?cli=&status=&model=&tool=&task_type=&prompt_profile=&project=&since=&until=
/api/tasks?<same filters>&limit=
/api/task?id=TASK_ID
/api/anomalies?<same filters>
/api/lessons?status=&task_type=&model=&prompt_profile=
```

所有筛选使用集中的参数化查询构造器。model/tool 通过 `EXISTS` 关联调用表，避免把调用表列错误套到 tasks/issues 上。summary 的 KPI、趋势、异常、任务和经验区块使用同一筛选口径，不出现“卡片已筛选、列表仍全局”的分裂。

`serve` 通过 SQLite URI `mode=ro` 打开已存在派生库；数据库不存在时明确报错并提示先 ingest。默认仅绑定 `127.0.0.1`，只实现 GET，不调用 `init_db` 或 `refresh`。

## 9. 经验提炼与策略比较

规则经验使用最小样本阈值，至少覆盖：

- task_type × model × prompt_profile 的成功率、失败率、平均耗时和调用量。
- 高失败 task_type、易错工具、高重试模型组合。
- 同任务类型下，样本量足够的 prompt_profile 优劣比较。
- max_steps、不收敛、重复浪费、高耗时任务的拆分建议。
- 有效策略必须有成功任务证据，不能只凭单次成功生成通用规则。

每条经验包含稳定 ID、类型、标题、正文、适用范围、样本量、指标快照、证据任务 ID、来源、置信度和 `candidate/approved/rejected` 状态。重新分析更新同一指纹候选的指标，不重复插入，也不把 rejected 自动改回 candidate。

模型反思接口由 `hermes_board.reflection` 提供，签名以 `conn`、`chat_fn`、筛选条件和可选 session 为输入。`oagent reflect` 负责传入 Ollama `chat_fn`。模型只能返回规定 JSON；候选引用的证据 ID 必须属于输入白名单，坏 JSON、空结果或伪造证据均不写入。模型输出置信度不能替代样本量与规则校验。

`oagent lessons --approve/--reject` 是唯一人工晋升入口。approve 幂等更新状态并重建 `promoted.md`，重复批准不产生重复文本；reject 不进入提示词。Web 不提供审批按钮。后续 Agent 只注入 `promoted.md` 中已批准且总量受限的内容。

## 10. 分阶段交付（本轮全部完成）

### MVP：可靠执行与观察闭环

- 每回合统计、九态、任务级 timeout/interrupted/denied。
- 工具权限收紧、非交互拒绝、显式 turn.finished。
- 会话压缩持久化与恢复、run 生命周期、遥测写失败可见。
- 新事件兼容派生、老库迁移、僵死 reconcile。
- KPI、组合筛选、失败任务证据、只读 Web、基础报告。
- `oagent` 打包和 console script。

### 增强：分析与经验闭环

- 复发、排队、无心跳、重复浪费、高重试和不收敛异常检测。
- task_type 与 prompt_profile 任务画像和策略效果比较。
- 扩展规则经验、证据快照、样本阈值和候选生命周期。
- 模型辅助反思、JSON/证据校验、人工 approve/reject 与 promoted.md。
- 全链路 fake Ollama 测试、原始文件哈希不变验证和最终门禁。

## 11. 测试策略与验收

测试不依赖真实 Ollama，使用 fake chat、临时 HOME、合成 JSONL 和临时 SQLite。

1. **会话记录**：多轮消息完整保存；每回合统计隔离；压缩后恢复使用摘要上下文；旧会话回退；context 损坏可恢复。
2. **权限与状态**：九态、denied 与 OS 权限错误区分、总超时、键盘中断、max_steps、不收敛、非交互拒绝、遥测失败。
3. **派生与迁移**：显式终态优先、旧事件推断兼容、run 心跳、running/awaiting_human 僵死收口、重复 ingest 幂等、老库补列。
4. **失败归因**：模型不可用、网络超时、工具错误、上下文过长、规划不收敛、用户拒绝、输出格式错误、重复浪费均有稳定分类和证据。
5. **看板统计**：终态分母、平均耗时、状态分布、所有组合筛选、summary 各区块口径一致、任务详情证据完整。
6. **只读保证**：Web 无写路由、readonly 连接拒绝写操作、库不存在不自动创建；ingest/analyze/report/API 前后原始文件哈希不变。
7. **经验提炼**：样本阈值、策略比较、重复提取去重、rejected 不复活、模型坏 JSON/伪证据拒绝、approve/reject 幂等和 promoted.md 去重。
8. **端到端**：fake Ollama 完成 `run → ingest → analyze → report/API`，再覆盖失败、超时和 denied 三条链路。

最终执行聚焦测试、完整 `python3 -m pytest tests/ -q`，以及 `scripts/all_gate.sh`（secret scan、pytest、agent eval、legion check、legion preflight）。只有实际通过的检查才可声明完成。

## 12. 设计决策复核

以下为在本次讨论中由设计方确定、请重点复核的默认值：一个 turn 对应一个 task；保留 `quota_limited` 并新增 `denied` 形成九态；未标记任务使用 `general/default`；每个 turn 总 deadline 默认 1800 秒；沿用 120 分钟僵死阈值；模型与规则经验统一进入 SQLite candidates；只有人工批准内容进入 `promoted.md`。这些决策均可用配置或后续迁移调整，但首版实现按本文执行。

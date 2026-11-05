# Local Agent CLI Observability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 `oagent + hermes_board` 上交付可靠的本地 Agent 执行、九态遥测、只读分析看板与人工审批经验闭环。

**Architecture:** `oagent` 继续作为唯一执行写者，输出显式终态和版本化 JSONL；`hermes_board` 只读原始文件并写派生 SQLite。共享筛选器统一所有统计口径，Web 使用 SQLite readonly 连接，模型反思通过注入 `chat_fn` 避免反向依赖。

**Tech Stack:** Python 3.10+、标准库 `argparse/sqlite3/http.server/urllib/json`、Ollama NDJSON、pytest；零新增运行时依赖。

**Spec:** `docs/superpowers/specs/2026-11-04-local-agent-cli-design.md`

## Global Constraints

- 一个用户 turn 对应一个 task；九态固定为 `queued/running/awaiting_human/success/failed/interrupted/timeout/quota_limited/denied`。
- 六个终态才进入成功率/失败率分母；每 turn 总 deadline 默认 1800 秒，Ollama 单请求默认 300 秒，僵死阈值沿用 120 分钟。
- 原始 `messages.jsonl/context.json/compactions.jsonl/segments/*.jsonl` 只能由 `oagent` 写；看板、报告和反思不得修改它们。
- Web 默认绑定 `127.0.0.1`，只有 GET 业务接口，使用 SQLite `mode=ro`，不执行建库、采集或分析。
- 规则与模型经验统一进入 SQLite candidates；只有显式人工 approved 的内容进入 `promoted.md`。
- 不自动执行 `git commit`；只有用户后续明确要求时才按任务边界提交。

## Review Focus

- 截断或半行 JSONL 不得让任务消失或被判 success：Task 6 增加坏末行与显式终态共存测试。
- `..`、符号链接和复合 shell 不得绕过权限：Task 5 增加真实 symlink 与重定向/命令替换测试。
- 重试退避不能越过总 deadline：Task 3 使用假时钟验证 sleeping 前再次检查剩余预算。
- context 与 session 不匹配或文件损坏不得丢失完整转录：Task 4 增加回退与告警测试。
- 模型反思的伪造证据和看板任务 ID 注入不得进入产物：Task 11 校验证据白名单，Task 9 使用参数化查询和 DOM data 属性。

---

## File Structure

| 文件 | 责任 |
|---|---|
| `oagent/runtime.py`（新增） | 九态、`TurnStats`、`Deadline`、执行结果快照 |
| `oagent/{agent,ollama,telemetry,session,tools,config,cli}.py` | 执行终态、剩余预算、事件、压缩恢复、权限和命令接线 |
| `hermes_board/filters.py`（新增） | 唯一参数化任务筛选与任务列表查询 |
| `hermes_board/reflection.py`（新增） | 派生证据打包、模型 JSON 校验、候选生成 |
| `hermes_board/{errors,store,derive,ingest,states,issues,kpi,report,server,cli,lessons}.py` | 派生迁移、状态收口、异常、只读 API、规则经验与晋升 |
| `hermes_board/adapters/{base,segments}.py` | v1 事件/run 生命周期与显式 turn 数据归一 |
| `tests/test_{oagent_runtime,oagent_agent_states,oagent_board_e2e,board_filters,board_anomalies,board_readonly,reflection}.py`（新增） | 新链路的聚焦测试 |
| `tests/test_{oagent,board,derive_states,kpi_report_states,store_schema,doc_facts}.py` | 旧行为兼容与九态口径回归 |
| `pyproject.toml`、`README.md`、`docs/01-architecture.md` | 安装入口和长期口径同步 |

### Task 1: 执行状态、每回合统计与配置基线

**Files:**
- Create: `oagent/runtime.py`, `tests/test_oagent_runtime.py`
- Modify: `oagent/config.py`, `tests/test_oagent.py`

**Interfaces:**
- Produces: `TASK_STATUSES: tuple[str, ...]`、`TERMINAL_STATUSES: tuple[str, ...]`。
- Produces: `TurnStats.snapshot(status: str, **fields) -> dict`，只含当前 turn 的计数。
- Produces: `Deadline(timeout_s: float, clock: Callable[[], float] = time.monotonic)`，属性 `at: float`，方法 `remaining_s() -> float`、`check() -> None`；到期抛 `TurnTimeout`。
- Produces: `config.load_user_config()` 新增 `task_timeout` 与 `prompt_profiles`；`config.prompt_profile_text(name: str, profiles: dict) -> str`。

- [ ] **Step 1: 写失败测试**：验证九态、两个 turn 的 snapshot 不共享计数、假时钟到期、`general/default` 默认值、未知 profile 抛 `ValueError`、1800 秒配置覆盖。

```python
assert runtime.TASK_STATUSES[-1] == "denied"
assert len(runtime.TERMINAL_STATUSES) == 6
with pytest.raises(runtime.TurnTimeout):
    runtime.Deadline(10, clock=iter([0, 11]).__next__).check()
```

- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent_runtime.py tests/test_oagent.py -q`，预期因 runtime 不存在和新配置键缺失而失败。
- [ ] **Step 3: 实现最小代码**：用 dataclass 定义独立 TurnStats；Deadline 使用 monotonic，拒绝非正超时；默认 profile 为空追加文本，配置中的命名 profile 只返回对应策略文本。
- [ ] **Step 4: 验证 GREEN**：重跑 Step 2，预期全部通过；同时更新旧 config 字典相等断言以包含新键。
- [ ] **Step 5: 回归**：运行 `python3 -m pytest tests/test_oagent.py -q` 和 `git diff --check`，不提交。

### Task 2: 版本化遥测与可见写失败

**Files:**
- Modify: `oagent/telemetry.py`, `oagent/config.py`
- Test: `tests/test_oagent_runtime.py`, `tests/test_oagent.py`

**Interfaces:**
- Produces: `TelemetryError(RuntimeError)`。
- Produces: `Telemetry(path, echo=False, session_id="", run_id="")`。
- Produces: `emit(...) -> dict`，信封固定含 `schema_version="oagent.events.v1"`、`event_id/session_id/run_id` 及原有关联字段。

- [ ] **Step 1: 写失败测试**：验证信封字段、逐行 flush、secret 脱敏、单字符串 4000 字上限；monkeypatch 文件对象写失败时必须抛 `TelemetryError`，不得返回成功事件。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent_runtime.py -k telemetry -q`，预期旧构造参数和静默写失败断言失败。
- [ ] **Step 3: 实现事件合同**：event_id 使用 `run_id-seq-uuid`，递归 redact 后截断文本；write/flush 异常包装为 TelemetryError 并保留原异常链。
- [ ] **Step 4: 验证 GREEN**：重跑聚焦测试，预期通过且 JSONL 每行可独立 `json.loads`。
- [ ] **Step 5: 回归**：运行 `python3 -m pytest tests/test_oagent.py tests/test_oagent_runtime.py -q`，不提交。

### Task 3: Agent 终态、总 deadline 与非交互拒绝

**Files:**
- Modify: `oagent/agent.py`, `oagent/ollama.py`, `oagent/cli.py`
- Create: `tests/test_oagent_agent_states.py`

**Interfaces:**
- Consumes: Task 1 的 `TurnStats/Deadline/TurnTimeout` 与 Task 2 的 Telemetry。
- Produces: `Ollama.chat(..., timeout: float | None = None, deadline: float | None = None)`；每次连接和 retry sleep 前使用剩余 monotonic 预算。
- Produces: `Agent(..., task_timeout_s=1800, task_type="general", prompt_profile="default", prompt_profile_text="")`。
- Produces: `run_turn()` 返回并落盘相同快照，含 `run_id/turn_id/started_at/ended_at/status/error_type/error/duration_ms` 和全部单回合计数。

- [ ] **Step 1: 用 fake Ollama 写参数化失败测试**：两个连续 turn 计数不累积；success、failed、quota_limited、timeout、interrupted、denied；max_steps=`planning_nonconvergence`；第三次同工具同输入失败=`repeated_tool_waste`；非交互确认立即 denied 且 handler 未执行；遥测失败非零结果。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent_agent_states.py -q`，预期旧 `aborted`、累积计数和缺少 error_type 导致失败。
- [ ] **Step 3: 实现执行收口**：每 turn 新建 stats/deadline；`turn.started` 写画像和 deadline，`turn.finished` 写完整显式快照；`_exec_tool_calls` 返回 `(error_count, denial)`，denied 后不再请求模型；ModelError 增加稳定 `error_type`，429/timeout 映射专用终态。首次执行写 `run.started(status=running,pid)`，每次循环写 heartbeat，正常 `close()` 写 `run.finished(status=completed,alive=0)`；进程崩溃时没有 finished，由看板 reconcile 处理。
- [ ] **Step 4: 接入 CLI**：`chat/run` 增加 `--timeout-sec/--task-type/--prompt-profile`，解析 config profile；`run --json` stdout 保持纯 JSON，非 success 返回 1；`/status` 才显示进程累计值。
- [ ] **Step 5: 验证 GREEN 与回归**：依次运行新测试和 `python3 -m pytest tests/test_oagent.py tests/test_oagent_runtime.py -q`，全部通过后 `git diff --check`，不提交。

### Task 4: 可恢复的持久化上下文压缩

**Files:**
- Modify: `oagent/session.py`, `oagent/agent.py`
- Test: `tests/test_oagent_runtime.py`, `tests/test_oagent_agent_states.py`

**Interfaces:**
- Produces: `Session.context_path`、`Session.compactions_path`、`Session.context_source`。
- Produces: `Session.replace_context(messages: list[dict], *, summary: str, trigger: str, tokens_before: int, turn_id: str) -> None`。
- Produces: `Session._load_context() -> list[dict] | None`；resume 优先 context，缺失/损坏/会话不匹配时回退完整转录并 `warnings.warn`。

- [ ] **Step 1: 写失败测试**：append 同时更新两份存储；压缩后 messages.jsonl 哈希与行数不变；resume 得到摘要上下文；旧会话无 context 可恢复；错误 session_id 和坏 JSON 均回退并告警。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent_runtime.py -k 'context or compaction' -q`，预期新文件和恢复行为不存在。
- [ ] **Step 3: 实现原子 context**：context JSON 含 `version=1/session_id/messages`，临时文件 flush+fsync 后 `os.replace`；compactions 追加摘要、范围、trigger 和 token 快照；meta 同样原子写避免版本错配。
- [ ] **Step 4: 接入 Agent 压缩**：`_compact` 调 `replace_context`；摘要模型失败时写 `compression_failed` 错误事件并使用确定性的截断摘要，不删除完整转录。
- [ ] **Step 5: 验证 GREEN 与回归**：运行两个 oagent 测试文件，预期通过；检查压缩前后完整转录未变，不提交。

### Task 5: 路径与 shell 权限收紧

**Files:**
- Modify: `oagent/tools.py`, `oagent/agent.py`
- Test: `tests/test_oagent.py`, `tests/test_oagent_agent_states.py`

**Interfaces:**
- Produces: `resolve_path(cwd: str, path: object) -> str`，realpath 后必须位于 cwd 内，否则抛 `PermissionError("path_outside_workspace")`。
- Produces: `is_simple_readonly_shell(command: str) -> bool`，仅无复合语法的只读命令返回 True。

- [ ] **Step 1: 写失败测试**：`../outside`、指向外部的 symlink 在 decide 和 handler 两层都被拒；`cat a >b`、`ls && rm x`、`cat $(cmd)`、反引号、换行命令均不免确认；普通 `cat file`/`rg pattern .` 在 ask 下可只读。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent.py -k 'path or readonly or shell' -q`，预期现有 normpath/前缀判断被绕过用例打红。
- [ ] **Step 3: 实现双层防护**：所有文件 handler 调 resolve_path 并返回结构化 permission/path 错误；decide 先判敏感/危险，再拒绝把 `|;&><`、命令替换和换行归为 readonly；移除可写解释器、tee/xargs/sed/awk 等白名单。
- [ ] **Step 4: 接入剩余预算**：shell 执行前把 timeout 限制为 `min(工具请求值, 配置上限, ceil(deadline.remaining_s()))`，预算耗尽不启动 subprocess。
- [ ] **Step 5: 验证 GREEN 与回归**：运行完整 `tests/test_oagent.py` 和 Agent 状态测试，不提交。

### Task 6: 九态派生、run 生命周期与 SQLite 迁移

**Files:**
- Modify: `hermes_board/errors.py`, `adapters/base.py`, `adapters/segments.py`, `derive.py`, `ingest.py`, `store.py`
- Test: `tests/test_derive_states.py`, `tests/test_store_schema.py`, `tests/test_board.py`

**Interfaces:**
- Consumes: `oagent.events.v1`，但缺新字段的旧事件继续有效。
- Produces: `SessionDoc.run_data: dict`；`derive(doc)` 额外返回 `runs: list[dict]`。
- Produces: `Event.schema_version/event_id`；有 event_id 时以其派生稳定 event_key，否则保留旧位置键。
- Produces: turn.finished `req` 含显式 `status/error_type/task_type/prompt_profile` 和完整计数；tasks 新增 `task_type/prompt_profile`。
- Produces: runs 新增 `ended_at/last_heartbeat_at/status/exit_code`，events 新增 `schema_version/event_id`。

- [ ] **Step 1: 写失败测试**：显式 denied/timeout/failed 优先于文本推断；旧 abort 仍 interrupted；两 turn 使用各自显式计数和画像；run.started/heartbeat/finished 派生一行；坏末行被忽略但前一个显式终态保留；老库差量补列不丢数据。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_derive_states.py tests/test_store_schema.py -q`，预期八态断言、新列和新 runs 输出失败。
- [ ] **Step 3: 实现归一与迁移**：errors 增加 denied 及新错误类型/标签/category；segments 解析 run 与 turn 全量 data；derive 首先消费合法显式终态和 error_type，再走旧 `_status_of`，显式计数只覆盖提供过的字段。
- [ ] **Step 4: 落库**：ingest upsert derived runs；DDL 与 SCHEMA_COLUMNS 同步，新增 model/tool/task_type/prompt_profile/started_at 索引；所有文本仍 safe_text。
- [ ] **Step 5: 验证 GREEN 与兼容回归**：运行 `python3 -m pytest tests/test_derive_states.py tests/test_store_schema.py tests/test_board.py -q`，全部通过，不提交。

### Task 7: 统一筛选、KPI 与报告口径

**Files:**
- Create: `hermes_board/filters.py`, `tests/test_board_filters.py`
- Modify: `hermes_board/kpi.py`, `hermes_board/report.py`, `hermes_board/cli.py`

**Interfaces:**
- Produces: `FILTER_KEYS = ("cli","status","model","tool","task_type","prompt_profile","project","since","until")`。
- Produces: `task_scope(filters: dict, alias: str = "t") -> tuple[str, list]`，返回以 ` AND ` 开头的参数化 SQL。
- Produces: `task_rows(conn, filters=None, limit=100) -> list[dict]`。
- Changes: `kpi(conn, filters=None)`、`daily_trend(conn, days=14, filters=None)`、`build_summary(conn, filters=None)` 全部使用同一 scope。

- [ ] **Step 1: 写失败测试**：构造跨模型/工具/画像/日期的任务，逐一及组合筛选；tool 同时匹配 tool_name/tool_kind；until=YYYY-MM-DD 包含当天；恶意值只作为参数；非 success 终态含 denied；所有 summary 区块集合一致。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_board_filters.py tests/test_kpi_report_states.py -q`，预期 filters 模块不存在及旧维度不足。
- [ ] **Step 3: 实现共享查询**：model/tool 用 EXISTS 关联调用表；日期 until 转为次日排他上界；kpi 不再字符串替换 where，model_usage/tool_top 均 JOIN tasks 并使用别名 scope。
- [ ] **Step 4: 接入报告和 CLI**：build_summary 的 issues/lessons/sessions/tasks/anomalies 只取筛选任务证据；kpi/report 增加 FILTER_KEYS 同名参数，report 生成保持显式分析写职责。
- [ ] **Step 5: 验证 GREEN 与回归**：运行 `python3 -m pytest tests/test_board_filters.py tests/test_kpi_report_states.py tests/test_board.py -q`，不提交。

### Task 8: 僵死收口、失败归因与异常检测

**Files:**
- Modify: `hermes_board/states.py`, `hermes_board/issues.py`, `hermes_board/errors.py`
- Create: `tests/test_board_anomalies.py`

**Interfaces:**
- Produces: `anomalies(conn, filters=None, limit=20) -> dict`，键固定为 `recurring_failures/repeat_waste/stalled_queue/stale_active/model_retry/nonconvergence/slow_outliers`。
- Changes: `reconcile_stale()` 同时处理 running/awaiting_human；只有 alive=1 且 heartbeat 新鲜的 run 才阻止收口。

- [ ] **Step 1: 写失败测试**：新鲜 running 保留；旧 running 且 run 已结束变 interrupted；旧 awaiting_human 且进程消失变 interrupted；旧 queued 仅进 stalled_queue；重复失败、重复浪费、高重试、不收敛和相对同 task_type 慢离群均返回证据 task_id。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_board_anomalies.py tests/test_derive_states.py -q`，预期 awaiting 和心跳判定缺失。
- [ ] **Step 3: 实现状态与异常**：以 run.status/alive/last_heartbeat_at 联合判活；所有异常函数接受 Task 7 filters；慢离群需同类型至少 3 个成功样本且超过 `max(10 分钟, 2×均值)`。
- [ ] **Step 4: 扩展 issues**：task_errs 纳入 denied；新增 planning_nonconvergence、repeated_tool_waste、tool_execution_error、output_format_error、compression_failed、telemetry_write_failed 的分类、中文标签和修复建议。
- [ ] **Step 5: 验证 GREEN 与回归**：运行新测试及 `tests/test_board.py tests/test_kpi_report_states.py`，不提交。

### Task 9: 真正只读的 Web API 与任务证据页

**Files:**
- Modify: `hermes_board/store.py`, `hermes_board/server.py`, `hermes_board/cli.py`
- Create: `tests/test_board_readonly.py`

**Interfaces:**
- Produces: `connect_readonly(db_path: str | Path) -> sqlite3.Connection`，不存在则 FileNotFoundError，URI `mode=ro`。
- Produces: GET `/api/filters`、`/api/summary`、`/api/tasks`、`/api/task?id=`、`/api/anomalies`、`/api/lessons`；筛选键与 Task 7 相同。
- Produces: `/api/task` 返回 `task/tool_calls/model_calls/events` 四条有序证据。

- [ ] **Step 1: 写失败测试**：readonly 连接 INSERT 抛 OperationalError；serve 不创建缺失 DB；POST/PUT/PATCH/DELETE 返回 405；各 API 组合过滤一致；task 404；页面含九态和新增筛选器且不用内联 onclick 拼接任务 ID。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_board_readonly.py -q`，预期当前可写 connect 和新路由失败。
- [ ] **Step 3: 实现只读服务**：serve 分支在 init_db 前分离；每个请求 connect_readonly；路由只调用查询函数，异常响应不泄露路径或 SQL；写方法统一 405。
- [ ] **Step 4: 完成信息架构**：增加模型/工具/类型/profile/项目/until 控件、失败原因列、异常区和任务证据 drawer；前端用 data-task-id 与 addEventListener，所有动态文本转义。
- [ ] **Step 5: 验证 GREEN 与回归**：运行 `python3 -m pytest tests/test_board_readonly.py tests/test_board_filters.py tests/test_board.py -q`，不提交。

### Task 10: 规则经验、任务画像与策略效果比较

**Files:**
- Modify: `hermes_board/lessons.py`, `hermes_board/store.py`
- Test: `tests/test_board_filters.py`, `tests/test_lessons.py`, `tests/test_store_schema.py`

**Interfaces:**
- Produces: `strategy_stats(conn, filters=None, min_samples=3) -> list[dict]`，按 `task_type/model/prompt_profile` 返回 terminal/success/failure/avg_duration/tool/model calls。
- Changes: lessons 新增 `source/sample_size/metrics_json/approved_at/rejected_at`；`extract(conn, filters=None)` 保留 approved/rejected 状态。

- [ ] **Step 1: 写失败测试**：少于 3 个样本不出策略经验；task_type 高失败、工具错误率、prompt_profile 成功率差≥0.2、max_steps/重复浪费/慢任务分别生成正确类型；重复 extract 不增行且 rejected 不复活，证据必须含真实 task_id。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_board_filters.py -k 'lesson or strategy' -q`，预期字段和规则缺失。
- [ ] **Step 3: 实现指标快照**：规则 SQL 使用共享 scope 和终态分母；工具错误候选至少 3 次错误且错误率≥25%；profile 双方各≥3 个终态才比较；每条 lesson 保存样本量、metrics_json、source 和最多 15 个证据任务。
- [ ] **Step 4: 保证幂等生命周期**：source_digest 稳定；upsert 更新指标与 evidence，但 SQL 保留已 approved/rejected 状态和审批时间。
- [ ] **Step 5: 验证 GREEN 与迁移回归**：运行 lessons、filters、store schema 和 board 测试，不提交。

### Task 11: 模型反思与人工经验晋升

**Files:**
- Create: `hermes_board/reflection.py`, `tests/test_reflection.py`
- Modify: `hermes_board/lessons.py`, `oagent/cli.py`, `oagent/config.py`

**Interfaces:**
- Produces: `evidence_bundle(conn, session_id=None, filters=None, limit=20) -> dict`。
- Produces: `reflect(conn, chat_fn: Callable[[str], str], *, session_id=None, filters=None) -> list[dict]`。
- Produces: `review_lesson(conn, lesson_id: str, status: Literal["approved","rejected"]) -> dict`。
- Produces: `promoted_markdown(conn, cap: int = 4000) -> str`；oagent 原子重建 `PROMOTED_LESSONS`。

- [ ] **Step 1: 写失败测试**：fake chat 返回坏 JSON、空数组、超过 5 条、伪造 evidence_id 均不写候选；合法候选写 SQLite；approve/reject 幂等；重复 approve 的 promoted.md 只有一条，reject 不注入；反思输入不含完整消息原文。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_reflection.py -q`，预期模块和统一存储不存在。
- [ ] **Step 3: 实现模型边界**：prompt 只放派生任务/调用/事件摘要和证据白名单；严格解析 JSON 数组及 category/title/body/confidence/evidence；reflect 不 import ollama，候选 source=model_reflection。
- [ ] **Step 4: 统一 CLI**：reflect 先对 oagent 执行 ingest+refresh，再注入 `chat_fn(prompt)->str`；lessons 支持按 ID approve/reject/list，批准后从 approved 行重建 promoted.md，旧 JSON candidates 只读迁移去重，不回写旧文件。
- [ ] **Step 5: 验证 GREEN 与回归**：运行 `python3 -m pytest tests/test_reflection.py tests/test_lessons.py tests/test_oagent.py -q`，不提交。

### Task 12: 打包、文档与端到端验收

**Files:**
- Modify: `pyproject.toml`, `README.md`, `docs/01-architecture.md`
- Create: `tests/test_oagent_board_e2e.py`
- Modify: `tests/test_doc_facts.py`（仅当文档事实断言需要同步）

**Interfaces:**
- Produces: 安装后的 `oagent = "oagent.cli:main"` console script，setuptools packages 包含 `oagent*`。
- Verifies: fake Ollama 的 `run → ingest → analyze → report/API` 全链路，以及原始文件哈希不变。

- [ ] **Step 1: 写失败端到端测试**：在临时 HOME 分别构造 success、denied、timeout，执行 ingest/analyze/report 和只读 API；断言九态、失败证据、筛选 KPI、经验候选，且 messages/context/compactions/segments 的 SHA-256 前后完全一致；tomllib 断言打包入口。
- [ ] **Step 2: 验证 RED**：运行 `python3 -m pytest tests/test_oagent_board_e2e.py tests/test_doc_facts.py -q`，预期打包声明和全链路缺口失败。
- [ ] **Step 3: 完成交付接线**：更新 pyproject、命令示例和架构中的九态/只读/经验边界；不新增运行时依赖，不把本机路径或真实会话写进测试与文档。
- [ ] **Step 4: 验证聚焦链路**：运行 `python3 -m pytest tests/test_oagent_board_e2e.py tests/test_doc_facts.py tests/test_board_readonly.py -q` 与 `python3 -m oagent --version`，预期通过。
- [ ] **Step 5: 全量门禁**：运行 `python3 -m pytest tests/ -q`，再运行 `bash scripts/all_gate.sh`；必须看到 `ALL_GATE_OK`，最后运行 `git diff --check`，不提交。

## Completion Checklist

- [ ] 所有新测试先经历 RED，再以实现转 GREEN；旧事件、旧会话和旧 SQLite 均有兼容测试。
- [ ] CLI 结果、turn.finished、SQLite task 和 API 对同一 turn 的状态及计数一致。
- [ ] 看板所有区块使用同一筛选集合，Web 与原始文件均无写副作用。
- [ ] 失败、超时、中断、拒绝不会停留 running； queued 只作为在制品和异常展示。
- [ ] 规则/模型经验有样本与证据，坏模型输出不入库，只有人工 approved 进入提示词。
- [ ] `scripts/all_gate.sh` 实际通过并记录结果；未执行的检查不得声明成功。

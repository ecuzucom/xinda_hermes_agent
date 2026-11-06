# 17 · openclaw-legion 参照系：会话采集面的健壮化与一条死掉的前车（2026-11-06）

记录层。分析对象 `<tools>/ai-tools/openclaw-legion`（36MB，22 个子目录，全部 mtime 落在
2026-02-27 与 2026-03-03；`openclaw-monitor.log` 末行 2026-03-03 19:30 是整个目录最新的
一次写入 ⇒ 该项目实际停在 3 月初）。目的有两个：**把它的数据面形态拿来检验本仓采集器的
健壮性**，以及**把它为什么死写清楚，免得我们的同类机制走同一条路**。

## 0. 一句话结论

那个项目的会话文件形态（`.jsonl.lock`、`.jsonl.tmp`、`<sid>.jsonl.deleted.<ISO>`、
`parentId` 链、`usage{cacheRead,cacheWrite,cost}`、`custom/model-snapshot`）里有两种
**本仓采集器今天会静默出错**的形状：控制文件被当会话读（产出空事件幻影会话），以及
同一会话 id 的相同快照被当两条会话各采一次（轮次/工具调用/错误翻倍进分母）。本轮把这两条
修掉了并有用例钉住；另外四条是 latent 缺口（分叉链、未知条目、`model_usage` 死表、
排队时长无单源），已分卡。它为什么死，见 §5——那部分比机制更值得留档。

## 1. 它的数据面长什么样（逐条取自文件，非概括）

会话主存 `openclaw/agents/main/sessions/`：72 个文件，其中 **21 个** 是
`<sid>.jsonl.deleted.2026-02-26T23-54-49` 形态的软删除残骸；`openclaw-config/agents/main/sessions/`
另有逐份副本。追加式 JSONL：

| 条目 | 字段 |
|---|---|
| 首行元信息 | `type:"session"`, `version:3`, `id`, `timestamp`, `cwd` |
| 消息 | `type`, `id`, **`parentId`**（链表式父子 ⇒ 天然分叉）, `timestamp`, `message` |
| `message` | `role`(user/assistant/toolResult), `content`, `timestamp`, **`stopReason`**(stop/toolUse/**error**), `usage`, `api`, `provider`, `model` |
| `usage` | `input`, `output`, `cacheRead`, `cacheWrite`, `totalTokens`, `cost{input,output,cacheRead,cacheWrite,total}` |
| 工具 | `content[]` 里 `type:"toolCall"` + `id`/`name`/`arguments`；`type:"thinking"`+`thinkingSignature`；`role:"toolResult"` 独立成条（单文件 763 条） |
| 控制/旁证 | `<sid>.jsonl.lock`（内含 `pid`、`createdAt`，残留 pid 56039）、`session.json`（`model.provider/name/baseUrl`）、`type:"custom"` + `customType:"model-snapshot"`（模型切换史） |

逐条记账是真的：21 个会话聚合出 643 条 usage、`totalTokens` 合计 1.33 亿。**没有耗时字段**，
只有逐条 timestamp（该会话中位间隔 0.6s、总跨度 11.0h ⇒ 时长只能差值推算）。

任务面：运行时任务只有 7 个字段（`task-queue.sh:34-43` 生成 `id/priority/assign_to/created_at/
status/source`，完成补 `completed_at`），优先级即目录名 high/normal/low；而
`task-assignment.md:143-163` 写了 7 状态状态机、`:171-183` 按优先级分档 `max_wait/timeout`、
`:51-54` 每 agent `max_tasks_per_agent` 与过载阈值、`:97` `estimated_hours`、`:42-45`
`avg_completion_time`/`queue_length` 反馈指标；`task-scheduler-config.yaml:9` 有 `preempt`（P0 抢占）、
`:34` `max_concurrent: 20`（v2 提到 40）。

## 2. 本仓采集器对这些形态的处置（对照表，证据带行号）

采集入口在 `hermes_board/ingest.py:89 run_ingest()`（源发现 → 适配器 → 派生 → 落库）；
`agentops_hub/extract.py` 只做教训蒸馏，**不**负责会话转录。openclaw 源定义为
`sources.py` 的 `"*/sessions/*.jsonl*"` glob。

| 它的数据形态 | 本仓采集器本轮之前的处置 | 本轮 |
|---|---|---|
| `<sid>.jsonl.lock`（含残留 pid） | glob 以 `*` 收尾会收进来；`util.iter_jsonl` 对非 JSON 行**静默跳过** ⇒ 一条空事件幻影会话，不读 pid、不报错、无用例 | **已修**：`CONTROL_SUFFIXES` 排除，`is_control_file()` |
| `<sid>.jsonl.deleted.<ISO>` / `.reset.<ISO>` | `is_archived()` 只打 `archived=True`，仍入库；`session_key` 含文件名（含后缀）⇒ 同一 sid 两份各成一条会话，**翻倍计数** | **已修**：`(transcript_key, size)` 相同才折叠，留下最新，其余在 warnings 留痕 `duplicate_snapshot=N` |
| 首行 `type:"session"` / `custom/model-snapshot` | 无 `message` 的行直接 `continue`（`adapters/openclaw.py:47-49`、`anthropic.py:33-34`）；全仓 grep `model-snapshot`/`customType` **命中 0** ⇒ 模型切换史丢失且**不知道丢了多少** | 未修 → FC-54 |
| `parentId` 分叉链 | 任何适配器都不读 `parentId`/`parentUuid`；`derive._turns_by_user`（`derive.py:91-104`）线性按 user 消息切轮，无父图去重 ⇒ 分叉多支会重复计入 | 未修 → FC-53（本机实测见 §6：0/87 文件有分叉，属 latent） |
| `usage.cacheRead/cacheWrite/totalTokens/cost` | `base.extract_usage`（`base.py:202-227`）只取 `input/output`；cost 只有 hermes sqlite 与 opencode 落库，openclaw 的 cache/cost **不入库** | 未修 → FC-55 |
| `model_usage` 表 | DDL 已建（`store.py:373-389,485`）但**全仓无任何写入代码**；KPI 的 model_usage 是对 `model_calls` 的即时聚合（`kpi.py:66-72`）⇒ 一张哑表 | 未修 → FC-55 |
| 文件截断/轮转 | 指纹=大小+mtime+头 4KB，整文件重采而非偏移续传；默认 `replace=False` 时旧派生行不清 ⇒ **残留幽灵行进失败分母** | 未修 → FC-56 |

## 3. 本轮落地的两条（判据 + 现网效果如实分开）

改动面：`hermes_board/sources.py`（`CONTROL_SUFFIXES` / `is_control_file()` /
`transcript_key()` / `_fold_duplicate_snapshots()`，并在 `_iter_source_files()` 两条分支都排除
控制文件）；用例 `tests/test_sources_control_files.py` 6 条。

现网效果（`python3 - <<'PY'` 用同一函数在真实家目录上跑）：

- `discover()` 得 1154 个源文件，折叠后仍报 1154，其中 **1 条带 `duplicate_snapshot=2` 留痕**
  （改动前该组是 2 条会话）⇒ **本地真实减少 1 条重复会话**，即那份 2,723 行 / 5,303,762B 的
  `4515a23e…jsonl.reset.21-11-58` 与 `…21-14-30` 逐字节相同的快照（用行内容前缀比对确认为同一份）。
- **控制文件命中 0**：本机 `~/.openclaw/agents/*/sessions/` 今日的 2 个 `.tmp` 实为
  `sessions.json.<uuid>.tmp`，文件名不含 `.jsonl`，本来就不被该 glob 命中；`.jsonl.lock` 只在
  会话进行中转瞬存在。所以这一条是**关掉一个竞态**，不是修掉一个已观测缺陷——
  别把它记成「消灭了 N 个幻影会话」。
- 折叠的判据边界有用例钉住：大小不同（同会话不同时期）两份都留、不同 sid 恰好等大不折叠、
  折叠必须留痕（不许静默少采）。

`board.db` 侧基线：sessions 共 1043 条（openclaw 483 / qoder-segments 181 / codex 171 /
hermes 161 / qoder-cn 29 / opencode 7 / oagent 6 / claude 5）。本轮**没有**重采现场库
（不碰他人在写的 `hermes_board/kanban.py`、`web.py`，也不在你没要求的范围里改数据），
下次 `ingest --replace` 时折叠才落到既有的那一条上。

## 4. 值得吸收的契约（不是代码，是字段）

| 它的字段 | 本仓现状 | 落到 |
|---|---|---|
| `estimated_hours`（卡的预估工时） | 卡片无工时字段，预算在卡外决定（`docs/16` L2） | FC-47（与预算同源推导合并） |
| `max_wait` 按优先级分档 + `queue_length`/`avg_completion_time` 反馈指标 | `stalled_queue()` 只列 `status='queued'` 按 `queued_at ASC`（`states.py:295-303`），而 `queued_at` **只有 plan 适配器写**（`plan.py:141`），turn 派生任务恒为 `None`（`derive.py:476`）⇒ 排队时长算不出来 | **FC-57** |
| `max_tasks_per_agent` / `overload_threshold`（每主体并发上限） | 并发上限是调度侧 flock 约定（`agentops_hub/loop.py:251`、`docs/09`），**不是看板计算项**，也无每 assignee 指标 | **FC-57** |
| `preempt`（P0 抢占） | 无抢占概念；单派发者去重（HC-36）是它的近亲但不是同一件事 | FC-57 只登记为待裁定，不在本卡实现 |
| 选档 `reason` 字段（可审计的「为什么用这个档」） | 路由决策没有「理由」这一列，`config_surface_audit.py` 只有 verdict/missing_evidence | FC-50（探针一并对齐审计口径） |

## 5. 它为什么停在三月初（三条硬证据，比机制更该留档）

**(a) 没有终态断言的自愈＝自我宣布成功。** `openclaw-monitor.log` 里
`Gateway 进程未运行` 命中 **406 次**、`运行中容器：0 个` **124 次**（末两次在 :4038/:4058），
而每轮都以 `尝试重启 Gateway…` → `✅ 自动修复完成` 收尾（该句出现 **182 次**，:4054 是最后一次）。
判据自相矛盾：pgrep 已经失败，同一轮却打「✅ Gateway 端口可访问 (18791)」。**16 容器军团在日志
后半程一直是 0 容器**，"修复完成"只是因为脚本没报错。
→ 对应本仓：`all_gate.sh` 每一步都要打终态标记，FC-41 新鲜证据门要求 evidence 是当场跑出来的
读数；`docs/16` 的判据之所以带 `unmapped` 非零退出，就是为了不许「没报错＝成功」。

**(b) 状态机写在文档里，代码只支持一条边。** `task-queue.sh:98` 用
`sed 's/"status": "pending"/"status": "completed"/'` 完成转移，**匹配不到 `in_progress`**；
两个活任务 `queue/task-2026022709*.json` 的 `status` 是人工手改的 `in_progress`（还自己加了
`updated_at`/`reason`），而 `queue/high/` 里同一 task id 的副本仍是 `pending` —— **同一任务两处
互相矛盾的记录**。`tasks/completed/` 目录根本不存在（:103-104 的落地目标），证明 `complete`
从未成功跑过一次；`next_task`（:76）是 `find|head -1`，无 FIFO、无排序、无重试/超时实现。
→ 对应本仓：这正是 **FC-58**（单写入者 + 不可变 ID + 同一任务两处不一致的对账判据）的动机。
本仓现状是主键幂等 `INSERT OR REPLACE`（`store.py:558-611`，用例 `test_store_schema.py:60`）
加 flock 单派发者（`test_tick_single_dispatcher.py`），**但没有任何用例保证「同一 task 的状态
只能由一个写入面推进」**——这个缺口是实的。

**(c) 版本只追加不收敛，且无人验证。** 根目录并存 `speed-up.sh`/`speed-up-v2.sh`/`speed-up-v3.sh`、
`ultimate-acceleration-v4`、`dynamic-model-router-v6`、`EXPERIENCE-SUMMARY-v7`、
`model-router-config.yaml`(v8)、`CODE-PLAN-UNLIMITED-v9`、`MINIMAX-CODE-PLAN-v10`，
mtime 全挤在 2026-02-27 19:29–20:12 的 43 分钟内；全项目**零测试**（只找到一个
`templates/tests/unit-test-template.java` 与 3 个 `*-test-config.yaml`，无 CI、无 pytest/npm test 入口）。
`token-monitor.log:21` 显示日预算从 `10000000` 被改成 `999999999`，`token-budget.json` 的
`alert_threshold_*` 为 `null` ⇒ **降级机制在启用当天就被"unlimited"关掉**。
`evolution-v2.log` 的所谓"进化"只是生成 5 份 md 模板，零可执行变更；`evolve.sh:99-104` 把 git
提交数折算经验值、`>500/>1000` 即"升级"；`evolution.log:9-13` 出现日志自我嵌套
（`log $(...)` 里调了会写日志的函数）这种自伤 bug。
另两条形状问题：`config-protection.sh` 守护 4 类配置面（`openclaw.json`、`channels/*.json`、
`agents/*/auth-profiles.json`、`cron/jobs.json`）的**唯一判据是「能否 `json.load`」**（:20,:29,:40），
无 schema/语义校验；`restore_config`（:86-115）解压到 `/tmp` 后直接 `cp -r` 覆盖，**覆盖前不备份
当前版本**，把误删变成不可逆；`auto-backup.sh` 与 `config-protection.sh` 的备份逻辑重复
（抄同一份、写同一 `backup/`）；`self-update.sh` 名字与内容无关（实为 GPU/内存/容器监测 :15-58）。

## 6. 本地实测与限度（这些结论不能外推的部分）

- **分叉链**：本机扫 openclaw 40 个文件、codex 40 个、claude 7 个，**parentId 多子的分叉 0 处**。
  所以 FC-53 是「按它的格式迟早会踩」的 latent 缺口，不是本仓今天的数据错误。
- **控制文件**：本机 `.jsonl.lock` 命中 0（见 §3），关掉的是竞态。
- 折叠只影响 1 条会话，占 openclaw 侧 483 条的 0.2%；**不要**把它说成"失败率虚高 20%"。
- 它 21 个 `.deleted` 残骸与本机 471 个 `.deleted` + 12 个 `.reset` 的规模差说明两边的
  reset/delete 频率不同，形态同源但量不可互推。

## 7. 明确不采纳（带路径，免得下次又当成候选）

1. **预算触发的自动降级路由**（`model-router-config.yaml:115-130` 的 `downgrade_map`：
   qwen3-max→qwen3.5-plus→MiniMax-M2.5→glm-4.7，`token-monitor.sh:50-93` 写
   `model-router-downgraded.yaml`）：与 2026-11-05 人类裁定直接冲突——kimi 全厂摘除、
   hermes `fallback_providers: []` 纯本地无云端兜底，恢复任何被裁通道需授权 + 单词探针
   （本机指令 + `docs/03` R11/R10）。且 `token-budget.json` 顶层有明文 `api_key` 字段，
   属凭据面，不抄不读值。
2. **容器扩缩容 / 负载均衡 / GPU 加速**（`container-scaler.sh`、`docker-load-balancer.sh`、
   `gpu-*.sh`、`parallel-500-config.yaml`）：属部署面，人类档；本仓不启 timer、不改 unit
   （FC-11/FC-09 口径）。
3. **以 git 提交数折算"经验值"并自动升级**（`evolve.sh:99-104`）：无外部证据的自评级，
   正是本仓「教训只收被回归用例钉住的」铁律的反面（`agentops/memory` + L-16/L-17 同族）。
4. **只判「能否 JSON 解析」的配置守护**：本仓 `schemas/` + `plan --check` + `additionalProperties:false`
   已是更强口径，不降级。

## 8. 卡号对照

本轮落地 → **FC-52**（done）。后续 → **FC-53** parentId 分叉去重、**FC-54** 未知条目计数与
model-snapshot、**FC-55** usage 的 cache/cost 入库与 `model_usage` 死表二选一、
**FC-56** 截断轮转的幽灵行清理、**FC-57** 排队时长/每主体并发（吸收 §4 字段）、
**FC-58** 单写入者与不可变 ID。台账镜像行见 `04_军团台账.md` 同日小节。
失败率口径与六条杠杆见 `docs/16`。

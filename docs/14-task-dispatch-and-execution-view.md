# 14 任务卡下发与执行情况查看（需求）

> 规范层。回答两个问题：**任务卡怎么被安全地下发**（FR-D 组），以及
> **下发之后执行情况怎么看、看到什么才算数**（FR-V 组）。
> 门禁规则原文在 `03-gate-rules.md`，角色枚举在 `04-legion-roles.md`，
> 卡字段语义在 `02-card-schema.md`——本文只引用，不另立第二真源。

## 1. 立项背景（两条实测事实）

1. **状态是声明、run 是事实**。2026-11-06 实测 inspect-robot-ws 板 36 张卡：
   15 张已闭环（`tasks.status` 为 done/archived）里 5 张最后一次
   `task_runs.outcome` 是 `timed_out`/`crashed`/`reclaimed`——按状态口径
   「已归档」，按运行口径**没跑成**。查看面若只译 `status`，就会把失败数进产出。
2. **下发通道不在版本控制里**。此前每次派单都走各下游项目仓内的
   `host/hermes_kanban_submit.sh`（OpenClaw exec 白名单入口），本仓没有可复用的
   实现：五个项目的 wrapper 各自演化，参数上限、审计形状、assignee 白名单
   没有对账基准。本需求把「下发」的**规范**收进本仓，并给出仓内实现。

## 2. 需求

### FR-D 任务卡下发（实现：`hermes_dispatch/cli.py`，入口 `python3 -m hermes_dispatch submit`）

| 编号 | 需求 | 判据 |
|---|---|---|
| FR-D1 | 只暴露三类动作：**建卡**（`create`）、**生命周期控制**（一张固定动词白名单，逐条映射到看板既有的子命令）、**改卡**（`edit`/`set-model`）；不代理 chat/exec/dispatch/daemon/gc/repair 等其它 hermes 子命令 | 代码里出现的外部命令仅限 `create`、`promote`、`schedule`、`block`、`unblock`、`reclaim`、`archive`、`complete`、`reassign`、`link`、`unlink`、`edit`、`set-model`（`CONTROL_VERBS` 是唯一白名单表）；`--rm` 一个都不出现 |
| FR-D2 | 参数白名单：assignee ∈ `coordinator/architect/engineer/reviewer/documenter`（`04-legion-roles.md` 的五个同名 profile）；title 非空、单行、不以 `-` 开头、≤200 字节；`--created-by` 非空、单行、不以 `-` 开头、≤64 字节（它同样落进卡片与单行台账）；正文 ≤16KB；`--max-runtime` ∈ 60..7200 秒（默认 1800，取据见 §3 的 completed 分布）；`--max-retries` ∈ 1..5（默认 2） | 任一越界 → stderr 打 `REFUSED: …`、退出码 2，不产生卡片 |
| FR-D3 | 看板必须真实存在：`--board` 的 slug 要能在 `HERMES_HOME/kanban/boards/` 下盘点到，未知即 REFUSED 并列出可用 slug | 防「派到不存在的板、卡静默蒸发」 |
| FR-D4 | 不拼 shell：外部命令一律 subprocess 列表参数；正文经临时文件以 `--body-file` 传递，不进命令串 | 审计与代码走查均可复核 |
| FR-D5 | `--dry-run` 只打印将执行的命令，不创建卡 | 退出码 0，审计行记 `dry_run: true` |
| FR-D6 | 全量审计：每次调用（含被 REFUSED 的，**也含 argparse 层拒参数**）追加一行 JSONL，字段含 board/assignee/title/runtime/retries/正文长度与 sha256 前 12 位/task_id/rc；解析不出来的字段留空并记 `stage: parse`；**不记正文内容** | 默认落 `HERMES_HOME/logs/hermes_dispatch_audit.jsonl`，`HERMES_DISPATCH_AUDIT` 可覆盖 |
| FR-D7 | 成功下发后回显 `SUBMITTED task=<id>` 与 `TRACK: …` 跟踪指引 | task id 取自 hermes `--json` 输出，解析不到按失败处理 |
| FR-D8 | 启动面认得**四种工作树形态**：`scratch`、`worktree`、`worktree:<path>`、`dir:<path>`，外加 `--branch`（只与 worktree 形态搭配）与 `--project`（id 或 slug）；**缺省工作树位不变**（仍是看板 `default_workdir`，改缺省属行为变更，见 `18` §6） | 四种形态原样透传给 `create --workspace`；未知形态、多行值、形似选项的值 → REFUSED、退出码 2、不建卡；`--branch` 配 `dir:`/`scratch` 即拒 |
| FR-D9 | 卡面急迫度带到看板：`--priority` 收 0..100，按 `18` §0 复算的看板实测档压成 tiebreaker 再透传；**带没带、带成几档必须回显**，静默丢即违规（本条与 `18` FR-P3 同一条需求，编号在此登记以免漂走） | 高/中/低三档各复算一次（90→2、50→1、10→0）；未给 `--priority` 时 argv 里不出现该 flag 且回显「未指定」；越界值 REFUSED |
| FR-D10 | 生命周期控制走**固定动词白名单**：`start/pause/block/resume/release/stop/finish/move/link/unlink` 逐条映射到看板既有子命令，按上游各自的参数形状拼 argv；每个动词都要 `--task`，理由单行 ≤200 字节并落审计 | 白名单外的动词（含 `dispatch`/`daemon`）parse 层即拒；单卡动词收到多张 → REFUSED；`stop` 只归档，`--rm` 在本包一个都不出现 |
| FR-D11 | 卡面调整：`edit` 改标题/正文/急迫度/结果/摘要，钉模型走 `set-model`，两条命令一次调用发出；沿用 FR-D9 的同一映射 | 一个字段都没给 → REFUSED；回显 `ADJUSTED task=… fields=…` 并落一行 `stage: adjust` 审计 |
| FR-D12 | 取卡顺序交给**看板结构**而不是人工反复 `pause`：`link`/`unlink` 用 edge 形状拼两个位置参（第一张=父、第二张=子），上游不收理由时 `--reason` 只落本包审计并当场打话，不静默丢 | `link` 收到不是两张的 `--task` → REFUSED；argv 逐字复算为 `… kanban --board <slug> link <父> <子>`；`--reason` 给了必须有 `NOTE:` 回显；父未闭环时子留在 `todo`（看板自己的门，不由本包判定） |

### FR-V 执行情况查看（实现：`hermes_board/kanban.py` + `scripts/verify_card_execution.py` + `python3 -m hermes_dispatch status`）

| 编号 | 需求 | 判据 |
|---|---|---|
| FR-V1 | 看板级快照只读呈现：状态计数、统筹卡→分派归属（结构链优先、无链退回时间窗并如实标注）、执行中/受阻/停滞/超预算 | `hermes_board` CLI `kanban` 子命令与 Web 看板 |
| FR-V2 | **声明与事实两列并排**：`tasks.status` 与最后一次 `task_runs.outcome` 同时可见；done/archived 且末次 outcome ≠ `completed` 的卡单列 `closed_unfinished`，不得计入产出 | `kanban.RUN_SUCCESS` 为唯一「跑完」判据；Web 与文本渲染均单独播报 |
| FR-V3 | 逐卡四层取证：状态层（status/completed_at）、运行层（末次 run 的 outcome/error/summary）、交付层（result/附件/评论）、预算层（attempt 时钟 vs max_runtime + 心跳）；漂移卡（如 `archived_unfinished`、`done_outcome_mismatch`）逐张列出 | `python3 scripts/verify_card_execution.py`，有漂移即退出码 1 |
| FR-V4 | 单卡直查：派单方拿到 task id 后不必刷全板，可按卡读观察卡 | `python3 -m hermes_dispatch status --board <slug> --card <id>` |
| FR-V5 | 监听只在变化时打印：轮询指纹只含绝对量（状态/事件时刻/心跳/失败计数），不含每次都会动的派生值 | `hermes_board` CLI `kanban --watch N` |
| FR-V6 | 查看面全程只读：连接一律 `mode=ro`，不建库、不落 -wal/-shm；默认不外带 result/summary 正文 | 上表三个入口共用同一约束 |

## 3. 接口与退出码

```
python3 -m hermes_dispatch submit --board <slug> --assignee <role> --title <text> \
        [--body <text> | --body-file <path>] \
        [--workspace scratch | worktree | worktree:<path> | dir:<path>] \
        [--branch <git-ref>] [--project <id|slug>] [--priority 0..100] \
        [--parent <task-id>]… \
        [--max-runtime N] [--max-retries N] [--created-by <client>] [--timeout N] [--dry-run]

python3 -m hermes_dispatch control --board <slug> <verb> --task <id> [--task <id>]… \
        [--reason <text>] [--assignee <profile>] \
        [--block-kind capability|dependency|needs_input|transient] \
        [--result <text>] [--summary <text>] [--created-by <client>] [--timeout N] [--dry-run]
#   verb ∈ start pause block resume release stop finish move link unlink
#   link/unlink 是 edge 形状：正好两个 --task，第一个是父、第二个是子（顺序即语义）；
#   其余动词的 --task 数量限制见 FR-D10

python3 -m hermes_dispatch adjust --board <slug> --task <id> \
        [--title <text>] [--body <text> | --body-file <path>] [--priority 0..100] \
        [--result <text>] [--summary <text>] [--model <name>] [--provider <name>] \
        [--created-by <client>] [--timeout N] [--dry-run]

python3 -m hermes_dispatch status [--board <slug>] [--card <id>] [--json] [--full-paths]
```

- submit：0 成功（或 dry-run）· 2 被参数/白名单拒绝（argparse 层缺参、非整数、未知选项同样
  打 `REFUSED:` 并落审计，不再倒 usage）· 1 找不到 hermes 可执行
  或创建失败 · 其余透传 hermes 退出码。
- control / adjust：0 成功（或 dry-run）· 2 被白名单/参数拒绝 · 其余透传 hermes 退出码；
  两者与 submit 同一张审计，`stage` 分别记 `control`/`adjust`，动词与 task id 逐条留痕。
- status：0 查到 · 1 卡/板不存在。
- `--workspace` 缺省时沿用看板 `default_workdir` 的 `dir:` 形态（**缺省位未改**）；
  `--branch` 只与 `worktree`/`worktree:<path>` 搭配，`--project` 与工作树形态无关但须显式给出。
- `--priority` 的落点是看板 tiebreaker（实测 0/1/2 三档），映射唯一实现位在
  `hermes_dispatch.cli.card_priority_tier`；回显必须说明带没带、带成几档（FR-D9）。
- `--full-paths` 只影响工作树读数的**出法**（末段 ↔ 全路径），默认不外带本机绝对前缀
  （隐私判据见 `18` §1 FR-W5，本页不重述）。
- hermes 可执行定位顺序：`HERMES_DISPATCH_BIN` → PATH → `~/.nvm/versions/node/*/bin/hermes`。
- **`dir:` 形态的并发代价是实测过的**（2026-11-07 本包首派）：同一板一次下发 4 张
  `dir:` 卡，派发器在数秒内起 4 个 worker 同写一棵工作树——`release`(reclaim) 只释放
  claim、**不改状态声明**，卡回到 `ready` 后当场被重新 claim（新 pid 起跑）。要把卡真正
  撤出队列只有 `pause`(schedule)。
  编制配额（≤3 并行 + 单写者，`FC-11`）因此不能靠回收来守，只能靠 `pause` 或分批发。
  **派发器本体（同日纠偏，先前写成 `hermes-shuttle-loop.timer` 是错判）**：真正起 worker
  的是**嵌在 `hermes-gateway` 里的 kanban dispatcher**，`interval=60.0s`，日志逐板打
  `kanban dispatcher [<board>]: spawned=… crashed=… timed_out=… promoted=… auto_blocked=…`
  （复算：`tail -c 300000 ~/.hermes/logs/gateway.log | tr -d '\0' | grep "kanban dispatcher"`）。
  `hermes-shuttle-loop.timer`（每 15 分钟）跑的是 `agent_ide` 仓自己的 `hermes_loop.py
  run-once` 自主开发循环，与看板派单无关，它自己的 `max_cycles_per_day=8`
  耗尽只会打 `HERMES_LOOP: PASS budget_exhausted cycles=8`——两者此前被本仓混为一谈。
- **排队交给板上的边，人不再反复 `pause`**（同日实测）：把 4 张 `dir:` 同树卡用 `link`
  串成卡面降序的链 FC-65→FC-67→FC-66→FC-68（板上实有 4 条边，多出的 FC-65→FC-66
  是同向冗余、不构成环），`resume`(unblock) 使三张子卡从 `scheduled` 回到队列，
  看板父门把它们留在 `todo`（上游口径：`ready` 除非有父卡未 `done`/`archived`，
  `claim` 时还会再算一次），`dispatch --dry-run` 复算 `Promoted: 0 Spawned: 0`；
  父卡闭环后由派发器自己的 `recompute_ready` 放行下一张。**注意 `start`(promote) 只吃
  `todo`/`blocked`，`scheduled` 卡要的是 `resume`**——拿错动词上游直接拒。
- **同档卡靠边、不靠 tiebreaker**（同板实测读数）：卡面 72/70/68/64 经 `card_priority_tier`
  压出来是看板 `1/1/1/1`（`SELECT priority FROM tasks` 复算四张全为 1），派发器在同一档里
  分不出先后——所以「更急的卡先跑」只能由依赖边的形状表达，这也是 FR-D12 存在的理由；
  链的方向按 `18` FR-P2 的口径取卡面降序（72→70→68→64）。
- **并发上限是主机级、且只在网关启动时读一次**（2026-11-07 调度停摆复盘）：
  `kanban.max_in_progress` 未配时按内存推导缺省
  `clamp(MemTotal_MB/512, 2, 8)`（本机 `free -m` = 23903MB → 46 → 夹到上界 **8**），而它是**主机级**额度
  （别的板在跑的 worker 一起计入，上游 `kanban_db_dispatch.py` 注释原话）。实测代价：
  起 worker 时并发=5 的那批 run 结局是 `timed_out 7 / crashed 5 / completed 1`。
  现配 `kanban.max_in_progress=3`（`hermes config set`，与 `FC-11` 编制配额同一把尺），
  但 `_DispatcherSettings` 明写「read once at boot (restart to apply)」——**改完必须重启
  `hermes-gateway.service` 才生效**；生效判据是日志出现 `kanban dispatcher: max_in_progress=3`
  且四板 `running` 合计钉在 3。重启会把在飞 worker 打成 orphan→计入 crashed（本机实测 7 张），
  这批属外部事件致死，`resume`(unblock) 会把 `consecutive_failures` 归零后重新排队。
- **超时才是 blocked 的主型，而缺省预算本身太小**（同役复算）：四板 blocked 61 张里
  `gave_up: elapsed Ns > limit Ns` 占大头（inspect 19、xinda-zy 15、yiye-main 4）。
  17 次 completed run 的时长分布 **p25=136s / 中位=648s / p75=2650s / p90=5369s**
  （`SELECT started_at,ended_at FROM task_runs WHERE outcome='completed'` 跨四板合并），
  即旧缺省 900s 只覆盖 59% 的历史成功 run、1800s 覆盖 65%——**派单缺省本身在制造超时型
  blocked**，故 FR-D2 的 `--max-runtime` 缺省改为 1800。另一头，`max_runtime` 上游只在
  `create` 提供、`edit` 不收（实测 `hermes kanban edit -h` 无该 flag），**已建卡的预算改不了**，
  预算给错的卡只能重派，不能就地修——这条是 FR-D11 的实测边界。
- **同树卡的排队只能交给边，扩并发会撞单写者**（同役 21:39 实测）：把超时型 blocked 直接
  批量 `resume` 是危险的——四板这类卡里 26 张的工作树是**同一个 `dir:` 路径**
  （inspect 13 张同写 `inspect_robot_ws` 一棵树、xinda-zy 11 张同写 `xinda-consume`、
  yiye-main 2 张同写 `yiye-main`；末段口径，全路径不外带，判据见 `18` FR-W5），
  额度一放就是多 worker 同写一棵树。
  本轮做法：按 id 序（这些卡卡面 `priority` 全为 0，`card_priority_tier` 分不出先后，
  链向不违 FR-P2）`link` 成单链再 `resume`，父门把子卡留在 `todo`——复算
  `SELECT status,COUNT(*) FROM tasks WHERE id IN (…) GROUP BY status` 得
  `ready=1 / todo=13`（inspect）、`ready=1 / todo=10`（xinda-zy）、`ready=1 / todo=1`（yiye-main）；
  四板 `task_links` 图无环（拓扑遍历复算）、`status IN ('ready','running')` 且 `workspace_kind='dir'`
  的同树计数每板 ≤1。**顺带纠自己的一处错**：新链首 `t_012fe804` 与在跑的统筹卡
  `t_5b5e3868` 同树，`resume` 后当场并起 2 个 worker 写同一棵树——补一条
  `link t_5b5e3868 → t_012fe804` 才把同树并发压回 1；**resume 前必须按树对账，不是靠额度兜**。
  留着的 5 张不是漏网：它们带 `block_kind`（`needs_input`/`capability`），等的就是人类输入，
  派单包不该替人类 `resume`。顺带把两个计数器分清（上游 `kanban_db.py` 实测注释）：
  `consecutive_failures` 是派发器的起卡/crash 计数，`resume` 会归零（等于重给一次重试预算）；
  `block_recurrences` 是 unblock-loop 计数，**`resume` 不清**、到 `BLOCK_RECURRENCE_LIMIT=2`
  后再受阻直接转 `triage` 交人类——但超时型 auto-block 不累加它（本轮 26 张 resume 后
  `SELECT block_recurrences …` 全为 0，只有显式带 kind 的 5 张为 1），所以串行重排不会把
  它们推上 `triage`。
- **`dispatcher stuck: ready queue non-empty … 0 workers spawned` 在额度饱和时是误报**
  （同役 21:32/21:37 日志，且 2026-11-06 21:31→23:40 连续 70+ tick 刷同一句）：
  上游 `_spawn_budget_for_tick` 在 `total_running >= max_in_progress` 时
  `return False, None`（`kanban_db_dispatch.py:2266-2269`），**不往 `DispatchResult` 记任何原因**，
  于是 `describe_suppression()` 回空串，告警只能怪「profile health（venv/PATH/凭据）」。
  本机实测反证：告警时三张 `running` 的 worker pid 全在 `/proc` 且心跳 55s 内
  （`SELECT id,worker_pid,last_heartbeat_at FROM tasks WHERE status='running'`），
  `running` 合计恰好等于配的 3——**是额度钉满、不是派单坏**。判读口径：看到这句话先查
  「全局 running 是否 = `kanban.max_in_progress`」，相等就是正常排队，别去动 profile/凭据。
  上游把这条压制的形状 surfaced 给查看面属后续卡（本包只读，不改 vendor 运行码）。
  另一头 `kanban.dispatch_stale_timeout_seconds` 本机为缺省 0（停滞检测关闭），
  即 worker 若活着但不推进会长期占住额度——这是本轮未解的风险，只记不判。
- **死门会永久饿住孩子，而超时循环没有棘轮**（同役 22:40 实测，本轮第三条根因）：
  「死门」= `status='blocked' AND consecutive_failures >= COALESCE(max_retries,2)`
  （`gave_up` 事件的 `limit_source: task`），派发器从此不再回访这张卡；但看板父门只认
  `done`/`archived`，**死门既不放行也不消失**，孩子就永远留在 `todo`。本机实测
  死门 inspect 18 / xinda-zy 5 / yiye-main 2 = **25 张**，其中 4 张孩子被
  `t_5b5e3868` 饿住（该卡 4 次 run：`timed_out` ×3 每次都跑满 3600s 且全程心跳、
  `crashed` ×1，`f=2/2`）。处置：**先 `link` 活门再 `unlink` 死门**（顺序反了会有一瞬
  无门可守、撞上同树并发），复算 `被饿住=0 / 环=0 / 同树 ready+running ≤1`。
  更麻烦的是**没有棘轮**：超时型 auto-block 不累加 `block_recurrences`（实测死门们
  `rec=0`，只有显式带 `block_kind` 的才 +1），而 `resume`(unblock) 又把
  `consecutive_failures` 归零——于是「resume → 跑满预算 → 超时 → 再 resume」可以无限循环，
  每圈白烧一个主机级槽位（本机 3600s/圈），且永远不会升到 `triage` 交人类。
  判读口径：`todo` 卡长期不动先查父卡是不是死门；反复满预算超时的卡**不要再 resume**，
  要么扩预算重派（`max_runtime` 是 create-only，见 FR-D11 边界）要么交人类处置。
  这两条的查看面读数属后续卡（FC-71 死门饿住、FC-72 重复满预算超时），本包只读不代判。

## 4. 验收（机判）

- `tests/test_hermes_dispatch.py`：FR-D1..D7 的 REFUSED/dry-run/审计/回显路径，
  FR-D8 的四种工作树形态与 `--branch`/`--project` 配对、FR-D9 的三档映射与「未指定/未透传」
  两条打话、FR-D10 的动词白名单与参数形状（含 `stop` 不出 `--rm`）、FR-D11 的
  `edit`+`set-model` 两条命令，FR-D12 的 edge 形状（argv 逐字、`--reason` 打话不进命令串、
  非两张即拒）与每个动词的 `--reason` 落审计，及 FR-V4 单卡直查（含 `closed_unfinished` 可见）。
- `tests/test_worktree_readings.py`：FR-W1..W5 的读数、缺列容错、只读边界与隐私默认位。
- `tests/test_kanban_watch.py`：FR-V2「归档≠跑成」单列与播报。
- `tests/test_board_readonly.py`：FR-V2 的 outcome 标签单一真源（走 `/api/filters`）。
- `tests/test_doc_facts.py`：FR-V2/V3 引用的两个脚本存在、§3 承诺的每条 flag 真被 parser
  声明（`hermes_dispatch` 已入本仓入口白名单，写实现而没有的 flag 就是红）、
  `02` §4.1 的优先级域与两个方言 schema 的界对账。
- `tests/test_verify_card_execution.py`：FR-V3 四层判定与只读边界。

## 5. 边界（不做什么）

- **不替换下游 wrapper**：OpenClaw 侧 exec 白名单入口仍是各项目
  `host/hermes_kanban_submit.sh`；本包是本仓的通用实现与规范真源，两边收敛
  属后续卡，不在本需求内。
- **不直写看板库**：建卡只经 `hermes kanban create`，控制与调整只经表中所列的生命周期
  子命令；查看只经 `mode=ro`。
- **不暴露不可逆动作**：`archive --rm`、`gc`、`repair`、`dispatch`/`daemon` 一类
  不从本包出现——物理删除与派单器启停属人类档（`03` 的 `risk_level: human` 口径）。
- **不改派单缺省工作树位**：`scratch` ↔ 看板 `default_workdir` 的取舍是行为变更，
  与并发配额互相影响，落在 `18` §6 的人类档，本包只把四种形态做成可显式指定。
- **不自动仲裁**：FR-D9 的映射只做透传与回显，`status` 的急迫度漂移、工作树读数的
  「读不到」都只判红与说清，不代人类改写卡面或看板值。
- **不碰凭据**：本包不读取、不记录任何密钥；审计正文只存长度与哈希。
- 本状态机（todo/ready/running/blocked/done/archived）与 `hermes_board`
  九态会话口径**互不并入**（FC-23），下发/查看都只作用在看板这一套。

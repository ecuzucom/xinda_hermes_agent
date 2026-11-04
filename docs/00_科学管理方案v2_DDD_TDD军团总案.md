# 科学管理方案 v2 — DDD驱动·TDD·军团化重构总案

> 定版：2026-11-03　调度真源：本机 hermes（orchestrator）　适用范围：inspect_robot_ws / xinda_zy / yiye-main
> 前案：agent-cli-audit REPORT.md（2026-11-01 审计，D8/D10/D12 优化）+ doc/13 Agent自治迭代手册

> **v2.1 修订（2026-11-04）**：本文降级为**战役记录层**（`docs/README.md` §1）。
> 它原有的 §1 借鉴范式表、§2 统一作战协议、§4 军团组织、§6 度量口径与规范层
> （`02`/`03`/`04`/`05`/`06`）**逐条重复且已经开始漂移**，现在正文只留战役决策，
> 规范细节改为链接。原表格全文在 git 历史 `HEAD~` 之前的版本里，未删除内容语义。

## 0. 一句话战略

以 **DDD 定边界、TDD 定节奏、任务卡定授权、lessons 定进化、hermes 定调度**，
把三个 agent 主导项目纳入同一套「计划 → 执行 → 评测 → 沉淀 → 重规划」闭环，持续迭代。

## 1. 借鉴范式（已并入规范层，此处不复述）

工程实证表与"落到哪条战线"的映射统一维护在
[`05-ddd-tdd-method.md`](05-ddd-tdd-method.md) §4（4.1 机制层 / 4.2 项目落点映射，
含本节原先八行内容与 2026 趋势裁定）。星标数是定案时点快照，本框架不复核它。

## 2. 统一作战协议 → 规范层细则

五条协议各自的**字段、判据、事故依据**现在只在规范层维护，本文只留"当时为什么定这五条"：

| 协议（原序） | 细则真源 | 定这条的战役原因 |
|---|---|---|
| 任务卡是唯一执行入口 | [`02-card-schema.md`](02-card-schema.md)（§0 先选方言） | 三项目的"下一步做什么"散在会议纪要里，无法机判、无法对账 |
| TDD 节奏（RED 先行，skip 不算证据） | [`05-ddd-tdd-method.md`](05-ddd-tdd-method.md) §1 + [`03-gate-rules.md`](03-gate-rules.md) R2/R8 | xinda 642 个测试文件、yiye 502 个从未跑过；绿灯先要可复算 |
| 教训只收已用例化的 | [`06-self-evolution.md`](06-self-evolution.md) §2/§2.1 | 审计结论：同类 bug 反复发生，散文式"经验"不可证伪 |
| DDD 纪律（聚合根唯一写入，跨上下文只走 OHS/ACL） | [`05-ddd-tdd-method.md`](05-ddd-tdd-method.md) §1~§3 | xinda ADR-0001 已定，推广为三项目公用 |
| 不做破坏性动作（他人 WIP 不动不覆盖不 stash） | [`03-gate-rules.md`](03-gate-rules.md) R2/R4 + [`04-legion-roles.md`](04-legion-roles.md) §3 | 三项目都有他人在途改动（xinda 132 项、yiye 2.4 万条暂存），覆盖即事故 |

> 卡字段清单、状态机转移图、`risk_level` 三档的机器行为，见 `02` §1/§3/§5——
> 本文原有那份 13 字段散文清单已删，因为它与两份 schema 的实际必填集都对不上
> （v1 必填 12、v2 必填 13，见 `02` §0 的复算命令）。

## 3. 三线作战地图

> ⚠ **本节的基线数字是 2026-11-03 定案时的宣称，Phase 2 勘察已逐条纠正。**
> 现行事实底座与复算口径一律以
> [`08_四项目勘察事实清单_Phase2.md`](08_四项目勘察事实清单_Phase2.md) 为准
> （其 §0 列了三条"必须先纠正的前提"，其中第一条正是针对 `02_快照`/`03_日志` 的引用口径）。
> 原文按记录层纪律保留不改写，只加注记。

### 3.1 inspect_robot_ws（ROS 2，基线最绿）— 战法「原地手术」
- 基线：648 用例绿（static 534/integration 114/hil 14-skip）+ ctest 9/9；14 卡已 done。
  - ⚠ 勘察实测拆分不同：`tests/static/` **49 个文件**、`tests/integration/` 15、
    `tests/` + 包内合计约 **684 个 `def test_`**；`ci/static.sh` 的近期真值是
    `532 passed / 1 skipped`（提交 `509a666`、`ef01fe6`）。复算：`bash ci/static.sh`。
- 债务：`fire_exec.py` 964 行、`mcp_server_node.cpp` 1070 行、`patrol_node.py` 664 行；8 个包零单测。
- Phase 1 卡（本方案直接产出）：
  - **AG-15** fire_exec 六级联锁抽 `FireLockStateMachine` 纯逻辑类（tests/static 先 RED），fire_exec.py 只留 ROS 壳。
  - **AG-16** mcp_server_node.cpp 拆 tool_dispatch/safety_gate 两 TU + gtest 补齐。
  - **AG-17** patrol_node 任务编排逻辑抽 `PatrolPlanner`（无 ROS 依赖，仿 tests/patrol 模式内移）。
  - **AG-18** insp_actuator/insp_dock/insp_evidence 三包补 mock-hardware 式单测（仿 ros2_control）。
- 门禁链不变：`bash ci/static.sh` → `make gate` → `make hil`。

### 3.2 xinda_zy（Java17/SB3.5，蓝本已备）— 战法「试点先行」
- 基线：DDD_BLUEPRINT（C1–C14 上下文地图 + ArchUnit 6 硬规则 + W0–W8 阶梯）已存在；**642 测试文件从未跑过（NOT_RUN）**是最大风险。
  - ⚠ 定案当晚 W0 破冰已推翻"从未跑过"的全称：`xinda-module-tms-order` **112/112 绿**
    （47 份 surefire XML 落盘）。**但口径缺口仍在**：那 112 个排除了 2 个编译不过的类
    （`OrderAggregateTest` 40 例 + `AddressValueObjectTest` 8 例），聚合根/值对象的
    **48 个用例从未执行**；且「ArchUnit 6 硬规则」里只有 `DddArchitectureTest` 的
    18 个测试今天可跑。复算：`08` §2「测试」小节的命令与证据路径。
- Phase 1 卡：
  - **XD-01** 打通 W0：`mvn -pl xinda-module-tms-order -am test` 真实跑绿（修环境/`${revision}` 解析），产出 surefire 报告为证。
  - **XD-02** ArchUnit 门禁本地可执行化（FreezingArchRule 基线入库），接入 agentops 式 backlog。
  - **XD-03** tms-dispatch 双套并存收敛：domain/aggregate 为准，遗留 service 标记 deprecated 并在用例钉住行为。
  - **XD-04** energy 与 tms-energy、driver 与 tms-driver 重复域裁定卡（risk=human，出裁定建议不擅删）。
- 注意：`/tools` 为嵌套 git 根，卡片与报告只写 xinda_zy 内路径；132 项脏变更保持原样。

### 3.3 yiye-main（Java8/SB2.7 单体，基线最坏）— 战法「先清场后建制」
- 基线：不能稳定编译；502 测试文件从未执行（CI skip）；20 个 tmp 垃圾文件被 git 跟踪；33 个编译脚本硬编码失效旧路径。
  - ⚠ 两处宣称被实测纠正（教训 `HC-02`）：**硬编码旧路径的脚本实测 5 个**，不是 33 个；
    YY-00 的"清场"是**归档不是删除**——25 个根部垃圾件（`tmp_rovodev_*`/`Test.java`/
    `TestCompile.java`）`git mv` 进 `archive/root-cleanup-20261103/`，5 个脚本改为
    环境变量取路径。502 个测试文件里另有 **175 处 `@Disabled`（80 个文件）**。
    复算：`08` §3「测试」「git 状态」两小节。
- Phase 0/1 卡：
  - **YY-00** 清场：`git rm` 20 个跟踪的 tmp_* 与 Test*.java（走 review 卡，diff 留档 agentops/runs），33 脚本路径参数化为环境变量。
  - **YY-01** 编译基线：以 MODULE_REGISTRY.yaml 24 个默认聚合模块为目标，逐模块 install -DskipTests 记录红/绿真值表（不许把 skip 当通过）。
  - **YY-02** 核心域试点 TDD：yiye 分润/积分域（资金敏感，Point*/Rebate* 已有 502 中的一部分测试）挑 1 个聚合先跑 RED→GREEN，立 yudao 式 api/biz 分层样板。
  - **YY-03** agentops/lessons 从空 .gitkeep 到有第一条真教训（由 YY-00/01 执行过程产出）。
- 升级 JDK/SB 属战略决策，出 ADR 提案，risk=human，不自动执行。

## 4. 军团组织与调度（hermes 为总指挥）

```
hermes (orchestrator, cron 驱动)
 ├─ 每项目一个 division：coordinator 拆卡 → engineer 执行 → reviewer 复审 → documenter 归档
 ├─ guard：allowed_paths + risk_level（auto 直接干 / confirm 需外层确认 / human 只出报告）
 ├─ evals：每 division 的守卫评测集（allow/deny 案例），防止 agent 越权退化
 └─ memory：lessons 双轨——执行中即时收卡 + 每周 sleep-time 复盘批量沉淀
```

- 上面这四行是**编制意图**。角色与 `owner` 枚举的对应关系、七角色编制、执行者≠评审者
  与并发四条规则，真源在 [`04-legion-roles.md`](04-legion-roles.md)（§1.1 给了 v1 五枚举
  与七角色的映射，以及 profile 只有三份定义的缺口）；本机 tick 链路的实测形态
  （`scripts/agent_loop_tick.py` + `hermes_dispatch/profiles/`）在
  [`01_军团调度协议.md`](01_军团调度协议.md)。
- 复杂推理任务按全局纪律转 `qoder-cn` 无头通道；deepseek 已永久弃用
  （摘除口径见 `03-gate-rules.md` R11，本机纪律见 `/home/<user>/AGENTS.md` 模型路由裁定）。
- 节奏：工作日每日 tick（推进 ≤2 卡/项目），周日 weekly-review 出评分报告
  （`agentops_hub/report.py` 管道，`FC-04`）。
- 回流：三项目的 backlog 增量、lesson、报告由 hermes 汇总写入本机 agentops 台账，
  并同步本仓库 `docs/`；战线真值表在 `registry.legion.yaml`
  （复算：`python3 scripts/legion_check.py` → `LEGION_OK divisions=3 drift=0`）。

## 5. hermes-agent 开源工程（本仓库）

目标：把本机 hermes + agentops + 调度脚本沉淀为可复用的「Agent 军团管理框架」。
包形态与 v1/v2 并存关系现在只在 [`01-architecture.md`](01-architecture.md) §2 维护，
此处只留四条目标：

- `agentops/`（v1，从 inspect_robot_ws 泛化）：loop（backlog/plan）、evals、memory、
  guard、checks、inventory、report、runs、upstream、skills。
- `agentops_hub/`（v2 中枢）+ `hermes_board/`（只读观察）+ `oagent/`（本地小模型档）。
- `hermes_dispatch/profiles/`：profile ACL 样例（`engineer`/`reviewer`/`readonly` 三份）。
- 纪律：只提交 `*.example`；推送前 `bash scripts/all_gate.sh`（含 `secret_scan` +
  `pytest tests/` + v1 评测 + `legion_check` + `legion_preflight`），
  实测基线 `ALL_GATE_OK`。

## 6. 度量与止损

KPI 五项定义、"只降不升"口径、晋升判据、季度工具重排的真源在
[`06-self-evolution.md`](06-self-evolution.md) §2~§4。本文只保留两条战役级铁律：

- **每卡必带 `acceptance`（机判命令）+ `evidence`（可复算路径）**，无证据视为未完成；
  三态记录 PASS/FAIL/NOT_RUN，不许把 NOT_RUN 写成 PASS（`02` §6）。
- **止损线**：任何卡使原绿灯套件变红且 2 次迭代内修不回 → 卡置 `blocked`、
  回滚到卡前快照、出一条 lesson 候选。

# 科学管理方案 v2 — DDD驱动·TDD·军团化重构总案

> 定版：2026-11-03　调度真源：本机 hermes（orchestrator）　适用范围：inspect_robot_ws / xinda_zy / yiye-main
> 前案：agent-cli-audit REPORT.md（2026-11-01 审计，D8/D10/D12 优化）+ doc/13 Agent自治迭代手册

## 0. 一句话战略

以 **DDD 定边界、TDD 定节奏、任务卡定授权、lessons 定进化、hermes 定调度**，
把三个 agent 主导项目纳入同一套「计划 → 执行 → 评测 → 沉淀 → 重规划」闭环，持续迭代。

## 1. 借鉴范式（GitHub 高星工程实证）

| 来源 | 借鉴点 | 落点 |
|---|---|---|
| alibaba/cola (~8k★) | adapter/app/domain/infrastructure 四层，依赖只向内 | xinda_zy、yiye 分层规范 |
| YunaiV/yudao-cloud (~20k★) | module-xxx 内 api/biz 拆分，单体与云版对齐 | yiye-main（本体即 yudao 血统） |
| macrozheng/mall (~75k★) | 模块边界 + Docker 化部署拆分 | xinda_zy 部署侧 |
| navigation2 (~2.5k★) | 单一职责小包 + launch_testing 分层验收 | inspect_robot_ws 包拆分粒度 |
| ros2_control (~1k★) | hardware_interface 与 controller 分离 + mock hardware 使控制逻辑可纯单测 | insp_base_driver / rosclaw TDD 化 |
| LangGraph (~30k★) | checkpointer 持久化 + interrupt 人工审批 + time-travel 回放 | agentops 循环的任务卡状态机 |
| Letta/MemGPT (~21k★) | 三层记忆 + sleep-time 离线反思 | lessons.yaml 双轨制（在线收卡 + 离线复盘） |
| OpenAI Agents SDK | handoff 即工具、guardrail 并行校验 | hermes 分派协议与 risk_level 闸门 |

2026 趋势裁定：工具层走 MCP、状态层走 checkpoint、经验层走可版本化 memory 文件——本机 agentops 已天然符合，继续沿用。

## 2. 统一作战协议（三项目共用法典）

1. **任务卡是唯一执行入口**。格式沿用 inspect_robot_ws `agentops/loop/backlog.yaml`：
   `id / objective / inputs / constraints / acceptance / evidence / risk_level(auto|confirm|human) / owner / status / allowed_paths / depends_on / priority / skill`。
   - `allowed_paths` 越界即红（guard 校验）；`acceptance` 必须是一条可机判命令。
   - 状态机：`backlog→planned→in_progress→review→done`，blocked 任意态进入。
2. **TDD 节奏**：先提交**失败用例**（RED），再改实现（GREEN），门禁用例不许弱化；
   `-DskipTests` 与 `skip` 标记不得作为通过证据（yiye AGENTS.md 已有此条，全项目推广）。
3. **教训只收已用例化的**：incident → lesson → 钉住它的回归用例（lessons.yaml `case:` 字段），过期未复核即 check 失败。
4. **DDD 纪律**：聚合根为唯一写入模型（xinda ADR-0001 推广为三项目公用）；跨上下文只走 OHS/ACL，禁止跨模块裸 import 与裸 SQL 出 infrastructure。
5. **不做破坏性动作**：他人未提交改动（xinda 132 项脏变更、inspect 4 项在改文件）不动、不覆盖、不 stash；重构卡只在自己 allowed_paths 内新建/迁移。

## 3. 三线作战地图

### 3.1 inspect_robot_ws（ROS 2，基线最绿）— 战法「原地手术」
- 基线：648 用例绿（static 534/integration 114/hil 14-skip）+ ctest 9/9；14 卡已 done。
- 债务：`fire_exec.py` 964 行、`mcp_server_node.cpp` 1070 行、`patrol_node.py` 664 行；8 个包零单测。
- Phase 1 卡（本方案直接产出）：
  - **AG-15** fire_exec 六级联锁抽 `FireLockStateMachine` 纯逻辑类（tests/static 先 RED），fire_exec.py 只留 ROS 壳。
  - **AG-16** mcp_server_node.cpp 拆 tool_dispatch/safety_gate 两 TU + gtest 补齐。
  - **AG-17** patrol_node 任务编排逻辑抽 `PatrolPlanner`（无 ROS 依赖，仿 tests/patrol 模式内移）。
  - **AG-18** insp_actuator/insp_dock/insp_evidence 三包补 mock-hardware 式单测（仿 ros2_control）。
- 门禁链不变：`bash ci/static.sh` → `make gate` → `make hil`。

### 3.2 xinda_zy（Java17/SB3.5，蓝本已备）— 战法「试点先行」
- 基线：DDD_BLUEPRINT（C1–C14 上下文地图 + ArchUnit 6 硬规则 + W0–W8 阶梯）已存在；**642 测试文件从未跑过（NOT_RUN）**是最大风险。
- Phase 1 卡：
  - **XD-01** 打通 W0：`mvn -pl xinda-module-tms-order -am test` 真实跑绿（修环境/`${revision}` 解析），产出 surefire 报告为证。
  - **XD-02** ArchUnit 门禁本地可执行化（FreezingArchRule 基线入库），接入 agentops 式 backlog。
  - **XD-03** tms-dispatch 双套并存收敛：domain/aggregate 为准，遗留 service 标记 deprecated 并在用例钉住行为。
  - **XD-04** energy 与 tms-energy、driver 与 tms-driver 重复域裁定卡（risk=human，出裁定建议不擅删）。
- 注意：`/tools` 为嵌套 git 根，卡片与报告只写 xinda_zy 内路径；132 项脏变更保持原样。

### 3.3 yiye-main（Java8/SB2.7 单体，基线最坏）— 战法「先清场后建制」
- 基线：不能稳定编译；502 测试文件从未执行（CI skip）；20 个 tmp 垃圾文件被 git 跟踪；33 个编译脚本硬编码失效旧路径。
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
- 复杂推理任务按全局纪律转 `qoder-cn` 无头通道；deepseek 已永久弃用。
- 节奏：工作日每日 tick（推进 ≤2 卡/项目），周日 weekly-review 出评分报告（对齐原「自主迭代评分报告」口径）。
- 回流：三项目的 backlog 增量、lesson、报告由 hermes 汇总写入本机 agentops 台账，并同步本仓库 `docs/状态快照`。

## 5. hermes-agent 开源工程（本仓库）

目标：把本机 hermes + agentops + 调度脚本沉淀为可复用的「Agent 军团管理框架」。
- `agentops/`：loop（backlog/plan）、evals、memory、guard、inventory——从 inspect_robot_ws 泛化，路径配置化。
- `hermes_dispatch/`：cron 任务模板、分派协议、profile ACL 样例（全 `*.example`，凭据零入库）。
- `docs/`：本法典 + doc/13 手册泛化版 + 三项目作战卡。
- 纪律：只提交 `*.example`；推送前跑脱敏 grep 门禁（复用 agent-cli-audit 的 mask 规则用例）。

## 6. 度量与止损

- 每卡必带 `acceptance`（机判命令）+ `evidence`（产物路径），无证据视为未完成。
- 周指标：done 卡数 / 越界拦截数 / lesson 存活率 / 三项目门禁绿灯率。
- 止损线：任何卡使原绿灯套件变红且 2 次迭代内修不回 → 卡置 blocked、回滚到卡前快照、出 lesson。

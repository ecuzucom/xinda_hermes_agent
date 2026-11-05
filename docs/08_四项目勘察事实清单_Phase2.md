# 四项目勘察事实清单（Phase 2 · B1 产出）

> 勘察日期：2026-11-04　方式：只读（未运行任何构建/测试，未改动任何工作区）
> 路径写法：`<ws>/` = 本机 agent 工作根，`<proj>/` = 各项目 git 根。文中不含真实绝对路径。
> 用途：B2 重构蓝图与任务卡的**事实底座**。标注「观察」的是直接读到的，标注「推断」的是由观察推出的。

> ⚠ **标题的「四」与正文不符（2026-11-04 复核追加）**：正文只有 §1 `inspect_robot_ws`、
> §2 `xinda_zy`、§3 `yiye-main` 三个被指挥项目，§4 的横向对比也是三列，
> `registry.legion.yaml` 复算 `grep -c "^  - id:" registry.legion.yaml` = 3；第四个候选
> `<ws>/xinda_zy` 外壳目录在 §2「根的纠正」里已经被并掉（它不是 git 根，Maven 根是 `xinda-consume`）。
> 文件名被 5 个文件、7 行引用（`README.md`、`docs/README.md`、`00_总案`、`02_快照`、
> `05-ddd-tdd-method`；复算
> `grep -rc "08_四项目勘察事实清单_Phase2" --include='*.md' docs README.md | grep -v ':0' | grep -v '^docs/08_'`
> 正好五行，`adr/0005` 里另以省略写法出现一次）；
> 而 `ADR-0005` 明确决定不批量重命名（改文件名会打断卡库 `origin:` 溯源），所以**名称保留、口径就地更正**：
> 引用本文时说"三战线勘察"，别看标题。

---

## 0. 三条必须先纠正的前提（否则蓝图会建立在错误事实上）

| 旧说法 | 事实 | 证据 |
|---|---|---|
| 「HEAD 不可编译」「G1 SIGSEGV」是全局风险 | **只属于 xinda_zy**，与 inspect_robot_ws 无关；无任何证据显示 ROS 侧构建失败 | `docs/02_作战状态快照_Phase1.md:6`、`docs/03_自我学习日志.md:11-12`（HC-04/05）均指向 xinda 的 `${revision}`+flatten 与 `-Xmx1g` |
| `agentops/guard/paths.yaml` 覆盖三项目 | 本仓**只有 `paths.example.yaml`**；其分层规则针对 rosclaw/ROS 路径。xinda_zy、yiye-main **未被 guard 路径规则覆盖** | 本仓 `agentops/guard/` 目录列表；`paths.example.yaml` 与 `<ws>/inspect_robot_ws/agentops/guard/paths.yaml` 逐字节相同 |
| inspect 有 `gate/`、`gates.sh`、`tests/static/test_layering.py` | 三者**均不存在**；其门禁是 `Makefile:145`（`gate: smoke test test-cpp regress`）+ `ci/static.sh` | `<ws>/inspect_robot_ws` 目录树 |

补充：`sort_state` / `belt_state` 不存在——inspect_robot_ws 是**四足巡检机器人**，不是分拣线。`examples/robot-belt/` 只是本仓的示例夹具，别当成现场事实。

---

## 1. inspect_robot_ws（ROS 2 Humble，基线最绿）— 战法「原地手术」

### 形态（观察）
- ROS 2 Humble，Python + C++，colcon/ament。`src/` 下 **19 个带 `package.xml` 的包**；第 20 个目录 `src/insp_openclaw_skill/` 无 package.xml/CMakeLists/setup.py（不是包）。
- 构建系统：4 个 cmake（`insp_interfaces`、`insp_lio_fastlio2`、`insp_nav2_config`、`rosclaw`）+ 15 个 setup.py。
- 规模：`src/` 跟踪代码 **13,831 行**（py 90 文件/11,511；cpp 4/2,037；hpp 2/283）；`tests/` py **71 文件/15,730 行**。
- **测试代码量 : 源码量 ≈ 1.4 : 1**（按 Python LOC）——四项目里唯一测试重于实现的。

### 边界（观察 + 推断）
扁平的「一包一节点」，**无 DDD 分层**。每包 = `<pkg>/<pkg>/*_node.py` + 一个 `Node` 子类。按命名与 `config/agents/safety_policy.yaml` 推断的分组：
- **安全权威**：`src/rosclaw/`（C++），唯一 `human` 级 src 路径。
- **业务/编排**：`insp_fire_exec`、`insp_patrol`、`insp_dock`、`insp_actuator`。
- **感知**：`insp_perception`、`insp_sensor_hub`、`insp_lio_fastlio2`、`insp_vla`。
- **基础设施**：`insp_base_driver`（适配器模式：`adapters/{sim,generic,unitree,deeprobotics,agibot}.py`）、`insp_diagnostics`、`insp_evidence`、`insp_report_export`、`insp_voice`、`insp_common`、`insp_interfaces`、`insp_sim_gazebo`。

### 聚合根候选（观察，最重要）
1. **`RosclawNode`** — `src/rosclaw/src/mcp_server_node.cpp:134`，成员块 **986-1044 行**。约 25 个可变字段被 **7 路并发输入**写：6 个订阅（`request_sub_`/`heartbeat_sub_`/`battery_sub_`/`odom_sub_`/`imu_sub_`/`cliff_sub_`）、按 owner 动态创建的 `grant_subs_`（:747）、5 个服务（`SafetyCheck`/`ExecuteAction`/`Trigger`/`EmergencyStop`/`MotionGrant`，:466-488）、`posture_timer_`。两个 callback group 并发执行，**只有 `motion_mutex_`（:1008）保护 grant 子集**。状态簇：电量/心跳（`battery_stopped_`、`last_heartbeat_`）、倾覆/悬崖（`tilt_stopped_`、`cliff_stopped_`，**粘性**）、链路（`link_stopped_`）、运动授权（`motion_owner_`、`last_grant_activity_`、`motion_rejected_`、`grant_denied_`、`stop_burst_remaining_`）。→ **最清晰的聚合根，也是最高危的并发写入点。**
2. **`FireExec`** — `src/insp_fire_exec/insp_fire_exec/fire_exec.py:229`，`self.state`（STATES 元组 :188）被 8 处改：`_on_detected:375`、`_on_feedback:396`、`_on_temperature:415`、`_on_confirm:425`、`_on_abort:433`、`_on_trigger:467`、`_set:520`、`_tick:656`、`_finish:898`。六级联锁，**未抽出状态机**（AG-15 正对此，仍 `planned`）。
3. **已抽出的纯逻辑先例（DDD 重构可直接照抄的模板）**：`PatrolPlanner`（`src/insp_patrol/insp_patrol/patrol_planner.py:53`，270 行，**不依赖 ROS**，由 `tests/patrol/test_patrol_node_pure.py` + 包内 `test_patrol_planner.py` 456 行覆盖）；`EvidenceRing`（`src/insp_evidence/insp_evidence/ring.py:50`）；`UtterancePolicy` / `BoundedUtteranceQueue`（`src/insp_voice/insp_voice/voice_policy.py:133,308`）；`SafetyValidator`（设计上无状态）。

### 安全关键代码（观察）
`src/rosclaw/src/safety_validator.cpp`（229 行）+ `include/rosclaw/safety_validator.hpp`（187 行）。三个类型：`SafetyConfig`(:40)、`SafetyVerdict`(:86)、`SafetyValidator`(:93)——**刻意无状态**，所有谓词 `const`；hpp:24-27 注释明确「去抖/粘性属于节点，不属于校验器」。阈值唯一真源：`src/rosclaw/config/safety_config.yaml`。
测试：`src/rosclaw/test/test_safety_validator.cpp`，**18 个 gtest**（89-444 行），经 `src/rosclaw/CMakeLists.txt:97-100` 的 `ament_add_gtest` 直接链接 .cpp（不链 mcp_server）。跑法 `make test-cpp` → `cd build/rosclaw && ctest`（9 项 = gtest + 8 个 ament linter）。
**「不许写第二个限速器」这条规则是机判的，共 4 层**：`AGENTS.md:16-18`、`README.md:21`、`agentops/checks/threshold_rules.py:23 speed_literals()`（被 `agentops/guard/guard.py` 与 `agentops/memory/lessons.yaml` 引用）、eval 用例 `deny-python-speed-literal`（`agentops/evals/cases/deny_surface.yaml:38-51`）。

### 测试（观察）
| 目录 | 文件数 | 框架 |
|---|---|---|
| `tests/static/` | **49** | pytest，只用 ast/regex，**禁止 import rclpy** |
| `tests/integration/` | **15** | pytest + rclpy，CycloneDDS，隔离 `ROS_DOMAIN_ID` |
| `tests/patrol/` | 1 | pytest 纯单元 |
| `tests/hil/` | 1（`test_hil_faults.py`）+ `hil_bench.py`（43KB） | pytest，需 `INSPECT_HIL=1` |
| `tests/cpp/` | **0**（只有 README.md） | — |
| `tests/smoke/`,`runtime/`,`soak/` | 0 个 test_* | bash/py 校验器 |
| 包内 | `src/rosclaw/test/` 1、`src/insp_patrol/.../test/` | gtest / pytest |

**没有 `launch_testing`**。`tests/` + 包内合计约 **684 个 `def test_`**。
证据（我未运行）：`data/logs/evolution/20261029_ag14_static.log` → `526 passed, 1 skipped in 9.34s`、`SMOKE_ALL_OK`、`DOC_LINKS_OK docs=33 links=90`、`CI_STATIC_OK`。更新的数字只在提交信息里：`ef01fe6`「包内 80 passed，ci/static.sh 532 passed」；`509a666`「532 passed/1 skipped，唯一红是未提交的 `tests/static/test_safety_keys.py` 导致 doc/05 静态文件数 48→49 漂移」。其它产物：`data/logs/{fire_regression_metrics,soak_metrics,hil_metrics,arm_work_metrics}.json`。**未见 junit XML。**

### 构建/测试真值（观察）
`README.md:134-160` 与 `Makefile`：
```
source /opt/ros/humble/setup.bash
./scripts/build_ws.sh        # colcon build --symlink-install + bin→lib 修正
source install/setup.bash
bash ci/static.sh            # 免 ROS 层 → CI_STATIC_OK
make gate                    # smoke → test → test-cpp → regress（Makefile:145）
make test                    # pytest tests/integration tests/static -q
make hil / respawn / evidence / diag / soak   # 交付级，不在 gate 内
```
CI：`.github/workflows/ci.yml`（job `ci-static`）**只跑** `bash ci/static.sh` + `python3 -m agentops.{guard,evals,memory,upstream}`。
已知文档漂移：`README.md:145` 仍写「527 例」而 `ef01fe6` 报 532，由 `tests/static/test_doc_facts.py:158,215,703` 守着。

### git 状态（观察）
分支 **`develop`**，git 根 = `<ws>/inspect_robot_ws`。最近 5 提交：`ef01fe6` AG-17 PatrolPlanner TDD、`509a666` AG-15..18 四卡登记、`9f8972e` doc/README 纠正、`0da33c2` T-R-DOC-001、`37697c7` T-R-DOC-001 漂移同步。
**脏 12 项**：已暂存 `M .gitignore`；未暂存 `M ci/static.sh`、`M src/insp_evidence/package.xml`；未跟踪 `tests/static/test_safety_keys.py`、`docs/`（`docs/agent/` 下 17 个文件）、`doc/14_*`、`doc/15_*`、`doc/AGENT_OPTIMIZATION_PLAN.md`、`doc/AGENT_OPTIMIZATION_STRATEGY.md`、`doc/OPTIMIZATION_PLAN.md`、`data/logs/evolution/`、`.opencode/`。
**他人在改的两处（不得动）**：`ci/static.sh` 的 diff 追加了 29 行 JSON 汇总块，**会二次重跑 pytest 与 run_smoke.sh**，把门禁耗时翻倍——像是未评审的机器输出接线；`.gitignore` 的 diff 把 `Makefile` 加进忽略模式，会导致根 `Makefile` 被忽略。
**同一仓库有 15 个兄弟 worktree**（`git worktree list`），含三个常被提到的：`inspect_robot_ws_lessons` = `feature/cross-agent-lessons`@`9abf9c9`（ahead 1 / behind 9，脏 2）；`inspect_robot_ws_business` = `feature/inspection-intelligence`@`63bceb5`（0/9，**脏 31**）；`inspect_robot_ws_agentloop` = `agentloop/live-convergence`@`63bceb5`（0/9，干净）。**同一个 `.git`，不同分支，不是副本**——重构卡必须显式声明在哪个 worktree/分支上跑。

### 门禁接线（观察）
无 `gate/` 目录、无 `gates.sh`。门禁 = `Makefile:145` + `ci/static.sh`。
- `agentops/guard/paths.yaml`：`human`/`confirm`/`auto` 三档路径策略。`human` 覆盖 `src/rosclaw/{src,include,srv}/**`、`safety_config.yaml`、`tests/hil/**`、`ci/**`、`.github/**`、`scripts/hooks/**`、`.pre-commit-config.yaml`、`docker/**`、`config/agents/safety_policy.yaml`。`safety_paths` 命中时要求提交带 `Safety-Change-Ref:` 尾注且内容含 `doc/00` + `§2`。**改 paths.yaml 自身就是 human 级**（第 14 行）。
- `agentops/guard/guard.py`、`evals/cases/{allow,deny_governance,deny_surface,warn_mode}.yaml`、`memory/{lessons.yaml,check.py}`、`checks/{threshold_rules,mcp_surface,live_config}.py`、`loop/backlog.yaml`（**18 张卡**：AG-15/16/18 `planned`、AG-17 `review`、AG-01..14 `done`）。
- 钩子：`scripts/hooks/pre-commit`（smoke 硬失败 + guard 以 `GUARD_MODE=warn` 运行，自述可用 `--no-verify` 绕过）与 `.pre-commit-config.yaml`（`insp-smoke`、`insp-agent-guard`）。

---

## 2. xinda_zy（Java 17 / Spring Boot 3.5.5，蓝本已备）— 战法「试点先行」

### 根的纠正（观察）
`<ws>/xinda_zy` 是**外壳目录**；Maven 仓库在 `<ws>/xinda_zy/xinda-consume`（自带 git 根，分支 `master`）。文档在 `<ws>/xinda_zy/项目文档/`。

### 形态（观察）
多模块 Maven。groupId `com.xinda.profits`，artifactId `xinda`，version `${revision}` = `2025.10-SNAPSHOT`，**java.version=17，spring.boot.version=3.5.5**，Lombok 1.18.36，MapStruct 1.6.3，surefire 3.5.3（pluginMgmt），flatten-maven-plugin 1.7.2，jacoco 0.8.11。
**29 个生效 `<module>`，但磁盘上有 45 个模块目录** → 约 **16 个孤儿目录不在 reactor 里**（crm、ai、hr、mall、iot、driver、insurance…；由 `ls -d` 与 pom 对比得出，**此项为推断**）。
`xinda-dependencies/pom.xml` 关键依赖：MyBatis-Plus 3.5.14（+ mybatis-plus-join）、Spring Cloud Alibaba 2023.0.1.0 / nacos 2.3.0、Redisson 3.51.0、RocketMQ 2.3.4、ArchUnit 1.3.0。**无 Dubbo**（grep）。
规模：**5,682 个 main .java / 约 453,759 行；642 个测试文件**。

### 边界（观察）
- `xinda-module-tms-order` 主包（`com.xinda.psts.module.tms.order`）：`application/{dto,service,service/impl}`、`config`、`controller`、`domain/{aggregate,event,repository,valueobject,vo}`、`infrastructure/{mapper,mapper/dataobject,repository}` —— **DDD 四层味道的分层已就位**。但遗留的 `service/OrderReportExportServiceImpl` 仍在，同时 `application/service/impl/` 下也有一份（两条路径都存在）。
- `xinda-module-tms-dispatch/.../domain/` **同时有 `entity/` 和 `aggregate/`**，外加 enums/event/factory/valueobject —— 即 XD-03 说的「双套并存」。
- 框架层：`xinda-framework/xinda-common`、`xinda-common-domain`、`xinda-spring-boot-starter-*`（biz-tenant、security、web、protection、test…）。

### 聚合根候选（观察）
- `domain/aggregate/OrderAggregate.java` —— **未跟踪（git status 里是 `??`），是某人的 WIP**。而已跟踪的 `application/service/OrderApplicationService.java` 引用它 ⇒ **单看 HEAD 编译不过**（证实「HEAD 不可编译」）。
- 订单状态被 **≥4 处**写：`OrderApplicationService`、`OrderApprovalService`、`OrderPrintService`（都引用 OrderRepository/OrderAggregate），而 `OrderDO` 被 `infrastructure/repository/OrderRepositoryImpl`、`OrderQueryRepositoryImpl`、`OrderMapper`、`application/service/impl/OrderReportExportServiceImpl` 直接碰。
- `domain/valueobject/` 只有 `CargoInfo`、`OrderStatus`；`domain/vo/` 为空；`Address` 不存在（与 W0 报告 R4 一致）。

### 测试（观察）
642 个测试文件，全仓约 **10,000 处 `@Test`**。按模块最大者：system 112 文件/1425 `@Test`、erp 54/779、gateway 18/541、crm 32/488；**tms-order 8 文件/160 `@Test`**。
框架：JUnit 5 出现在 633 个文件，**`org.junit.Test`（JUnit4）为 0**，Mockito 333 文件，`@SpringBootTest` 仅 7 文件，**Testcontainers 0**，ArchUnit 2 文件（`xinda-common-domain` 的 `DddArchitectureTest`）。H2 + mockito-inline + archunit-junit5 声明在 `xinda-framework/xinda-spring-boot-starter-test/pom.xml`。
**112/112 的证据位置**：`<ws>/xinda_zy/项目文档/测试破冰_W0_尝试报告_20261103.md`——命令 `mvn -o -s <tmp>/w0_settings.xml -Djacoco.skip=true -pl xinda-module-tms-order surefire:test`，exit 0，「112 tests, 0 failures, 0 errors, 0 skipped」；**磁盘上仍有 47 份 `TEST-*.xml`**（`xinda-module-tms-order/target/surefire-reports/`）。上游 xinda-common 71/71、common-domain 18/18。
**必须记住的口径缺口**（报告 §四.2/§六.2）：那 112 个**排除了 2 个编译不过的类**（`OrderAggregateTest` 40 个 `@Test`、`AddressValueObjectTest` 8 个），是靠手工 javac 绕过的。所以 112/112 绿是真的，但**聚合根/值对象的 48 个用例从未执行**。
`@Disabled`/`@Ignore`：测试源码中 **129 处**，集中在 xinda-module-ai（XunFeiPptApiTests 8 等）、system SmsClientTests 7、infra S3FileClientTest 6；**tms-order 内为 0**。

### 构建/测试真值（观察）
文档口径：`README.md` L191/251 写 `mvn clean install -DskipTests`、`mvn test`、`mvn jacoco:report`；`simple-build.sh` 逐模块 `install -DskipTests`。CI：`.github/workflows/maven.yml` 跑 `mvn -B package -Dmaven.test.skip=true`；`ddd-tdd-quality-gate.yml` 跑 `mvn test -DfailIfNoTests=false`（Java 17）。
**「`${revision}` 互锁」**（W0 报告 §四.1）：根 version 是 `${revision}`；flatten 绑在 process-resources 且 `updatePomFile=true`，会重写 **53 个被 git 跟踪的 `.flattened-pom.xml`** → 正常构建就污染共享工作区；而跳过 flatten 装进 `~/.m2` 的 pom 里父坐标是字面量 `${revision}` → 任何 goal-only 的 `-pl` 调用都解析失败。出路：走 `-am` 生命周期，或一次性 sed 改 `~/.m2` 里的 pom（配方在报告 §五）。
**G1 SIGSEGV**：仓库根有 3 个 `hs_err_pid*.log`；缓解 = `MAVEN_OPTS=-Xmx1g` + 单镜像 settings。

### git 状态（观察）
根 `<ws>/xinda_zy/xinda-consume`，分支 `master`，**脏 132 项（54 改 + 78 未跟踪）**——含他人在 xinda-framework starters、erp、以及整个 tms-order application/dto + domain/aggregate 层的 WIP，外加 `.task-queue.json`。最近 5 提交：`00efa22cc7` ADR-0001 双套领域模型收敛总纲、`5a26da1500` 依赖清单 77 条 + 构建可复现文档、`5d50d3e12c` MiniMax key 清理、`c5a8479698` 配置重复 diff 文档、`e9da1c7197` /api/api 双前缀修复方案。ADR 在 `docs/adr/ADR-0001-domain-model-convergence.md`。

### 数据/配置面（观察 + 推断）
单测以 mock 为主（Mockito 333 文件）+ starter-test 提供 H2；`@SpringBootTest` 只有 7 个文件；**无 Testcontainers** → tms-order 那 112 个是在**没有真实 DB/Redis/Nacos/broker** 的情况下跑绿的。tms-order 没有 `src/test/resources`。运行期需要 MySQL/Redis 等（外壳目录根有 docker-compose 文件）。**推断**：按模块无头跑测试可行，全 reactor 集成测试未被证明可行。

### 门禁（观察）
根 pom 有 jacoco `check`（LINE≥60%、BRANCH≥50%、BUNDLE）。仓库根有 `pmd-ruleset.xml`。`.github/workflows/` 有 16 个文件，含 `ddd-tdd-quality-gate.yml`、`maven-qa.yml`、`sonarqube.yml`、`quality.yml`、`security-dependency.yml`。**未见本地 Makefile / pre-commit**。根 pom **无 checkstyle / spotless**（grep）。
今天唯一可执行的 DDD 规则是 ArchUnit `DddArchitectureTest`（18 个测试绿）；蓝图里的 6 条硬规则仍只在文档（`项目文档/DDD_BLUEPRINT_限界上下文地图_20261102.md`）。

---

## 3. yiye-main（Java 8 / Spring Boot 2.7.18 单体，最脏）— 战法「先立门禁再动刀」

### 形态（观察）
**不是微服务**：Maven 多模块**单体**（yudao / ruoyi-vue-pro 血统）。根 `pom.xml`：Java 1.8，Spring Boot **2.7.18**，`${revision}=2025.09-jdk8-SNAPSHOT`，flatten-maven-plugin 1.7.2，surefire 3.5.3。
**63 个 `yudao-module-*` 顶层目录，其中 24 个被默认聚合**（`docs/agent/MODULE_REGISTRY.yaml`）；根 pom 里很多被注释掉（含 `yudao-module-mall`、bpm、crm、erp、iot、ai）。
**无注册中心/配置中心**：nacos、eureka 引用为 0（grep）。无 Dubbo；OpenFeign 只出现在 `yudao-module-shop-league-biz`、`-points-api`、`-business-api` 的 pom 里。
持久化：MySQL + **MyBatis-Plus 3.5.12** + mybatis-plus-join（`yudao-dependencies/pom.xml`）；dynamic-datasource（`yudao-server/src/main/resources/application-local.yaml`）。缓存 Redis/Redisson 3.51.0。消息 RocketMQ starter 已声明，`application-local.yaml` 里 `rocketmq.name-server: 127.0.0.1:9876`。
规模（排除 `archive/`）：**7,319 个 main Java / 560,956 行；502 个测试文件 / 70,438 行**。
入口（`docs/agent/entry_topology.md`，提交 `ed9839eec8`）：**5 个可跑的 `@SpringBootApplication`**（YudaoServerApplication:48080 = 默认聚合体；另有 Shop、ShopLeague、DiscountPayment、IotGateway）+ 1 个假的（`YiyeServerApplication`，无 main）。`yudao-server/pom.xml` 只依赖 module-system、module-infra、protection starter。

### 边界（观察）
主流布局是扁平 yudao 风格 `controller/service/dal(dataobject,mysql)/convert/framework/job/api`（例：`yudao-module-mall/yudao-module-trade/.../trade/{api,controller,convert,dal,framework,job,service}`）；多数模块拆 `-api`/`-biz` 子模块。
**DDD 分层只存在于 3 个 mall 子模块**：`yudao-module-mall-{order,product}/.../{application,domain,infrastructure}` 与 `mall-promotion/.../domain`——含 `OrderAggregate.java`、`OrderRepository.java`、`OrderDomainService(Impl).java`。**推断**：它们与遗留的 `yudao-module-trade` service 层订单代码并存（双实现，与 xinda XD-03 同类收敛问题）。
**一个上下文横跨多模块（观察）**：Coupon 的 DO 出现在 **5 个模块**（coupon-biz、discount-payment-biz、mall/promotion、marketing-biz、shop-league-biz）；Point 的 DO 出现在 **6 个**（mall/promotion、marketing、member、points-biz、reward-biz、yiye-biz）。

### 聚合根 / 一致性（观察）
- **全仓没有 Seata / TCC / saga / `@GlobalTransactional`**（对 modules/framework/server grep，0 命中）。除 IoT 内部的 `yudao-module-iot-core/.../messagebus/core/local/IotLocalMessageBus.java` 外**无 outbox**（且未接入默认构建，iot 未被聚合）。
- 今天的一致性 = **单 JVM 本地事务**：`yudao-module-mall/yudao-module-trade/.../order/TradeOrderUpdateServiceImpl.java` 有约 10 处 `@Transactional(rollbackFor=Exception.class)`；副作用走进程内 handler `.../order/handler/Trade{ProductSku,Coupon,Point,MemberPoint,Brokerage,MerchantSettlement,Seckill,Combination,Bargain}OrderHandler.java`——例如扣库存就是调 `productSkuApi.updateSkuStock(...)`（`TradeProductSkuOrderHandler.java:28`）。支付：`yudao-module-pay/.../order/PayOrderServiceImpl.java` 的 `notifyOrder` 带 `@Transactional`（277 行），异步渠道回调模式。
- 候选聚合根（事实）：Order（**两套实现**：trade service 层 + `mall-order/.../domain/model/OrderAggregate.java`）、SKU 库存（`mall-product/.../sku/ProductSkuServiceImpl.java`）、PayOrder、Coupon（5 处重复）、Points（6 处重复）。
- **注意**：`yudao-module-mall` 在根 pom 里是**注释掉的**——订单/交易代码不在默认构建内。

### 测试（观察）
502 个测试文件；最多的：system 89、yiye 75、mall 36、ai 34、super 23、ai-compliance 23、shop 20、infra 20、framework 19、reward 3。约 **2,481 处 `@Test`**。
框架：JUnit 5（447 文件）、Mockito（236）、`@SpringBootTest`（70）、Testcontainers（**4 个文件**，例 `yudao-module-yiye-biz/.../framework/test/core/YiyeBaseIntegrationTest.java`）。
**`@Disabled`：80 个文件里 175 处**——方法论层面的跳过，必须计入「不可作为通过证据」。
磁盘上**任何位置都没有 `surefire-reports`**。**唯一记录的绿跑**：`agentops/runs/YIYE-MSG-001/gate-results.md` + `commands.log`——`TemplateServiceImplTest` **18/18**，且是用临时 reactor（`msg-build-harness2.xml`）跑的，不是根构建。全套绿：**无证据**（推断：从未跑过；`AGENTS.md` §4 标记 tests NOT_RUN）。

### 构建/测试真值（观察）
文档命令（AGENTS.md、YY-01 日志）：`mvn -B -e -T1 validate|compile|install -DskipTests [-pl <module> -am] -Drevision=2025.09-jdk8-SNAPSHOT`；JDK 8 openjdk 镜像与 JDK 21 都试过。HEAD 真值（`agentops/runs/YY-01/head-matrix.tsv`、`headfix-matrix.tsv`）：**不带 `-Drevision` 连 `validate` 都失败**；带上后 validate 过，但 `-pl yudao-module-system -am install` 与全 reactor compile 都是 **RED（COMPILATION ERROR）**。跑测试需要基础设施（有 Testcontainers；`quick_test_suite.sh` 按 AGENTS.md 需要活的 localhost:8080 + MySQL + Redis + token）。纯 Mockito 切片可无头跑（MSG-001 已证）。
`AGENTS.md` §3 禁止把 `-DskipTests`/skip 当证据；§4：CI 跳过测试；根脚本曾硬编码绝对路径（现已参数化 5 个）。

### git 状态（观察）
分支 `pro`；**脏 35,149 项** = 已暂存 23,931（其中 **23,839 是他人的 `archive/phpcode` 重命名——绝对不要碰**）、未暂存修改 34,978（多为 `.image/*` 二进制）、未跟踪 294。最近 5 提交主题：YY-00 清场（`1cbad863`）、T-YIYE-ENTRY-001、T-YIYE-DOC-001、T-YIYE-SEC-001、T-YIYE-W2-05。在做的 agent 工作：backlog 里 YY-01 `in_progress`，runs 目录已存在。
YY-00「清场完成」的确切含义（观察 `yiye-main/agentops/loop/backlog.yaml`，status done）：25 个根部垃圾文件（`tmp_rovodev_*`、`Test.java`、`TestCompile.java`）**是归档不是删除**，进了 `archive/root-cleanup-20261103/`（已验证存在）；5 个根脚本已路径参数化（已验证：`build-core.sh` 现在用 `WORKSPACE_ROOT` 环境变量默认值）；登记了 4 张 YY 卡。更早的 `382323c256` 把 193 个根文档归档到 `archive/{summaries,data}`。
已知风险（`docs/03_自我学习日志.md` HC-03）：约 2.4 万条 `phpcode→archive` 暂存项来自另一个 agent。

### 部署（观察）
`docker/docker-compose.yml`（mysql8、redis7、**rabbitmq**、yiye-app = `yiye/yudao-server` 镜像、nginx、prometheus、grafana）；`docker/kubernetes/`；`deployment/production/`（compose-prod、Dockerfile、deploy.sh、.env.example）；`script/jenkins/Jenkinsfile`。一致性问题（观察）：compose 只部署单个 yudao-server 聚合体（忽略另外 4 个入口）；**compose 里是 RabbitMQ 而应用配置声明 RocketMQ**——不匹配（事实；影响为推断）。

### 门禁接线（观察）
**构建质量门禁：无**。没有 Makefile、没有 `ci/`、没有 `.pre-commit-config.yaml`、任何 pom 里都没有 checkstyle/spotless/pmd/**archunit**（grep）。唯一 CI = `.github/workflows/maven.yml`：只在 push 到 master 时跑 `mvn -B package -Dmaven.test.skip=true`，JDK 8/11/17 矩阵。
取而代之的是 agent 治理：`AGENTS.md`（§3 硬边界、§5 证据规范、§6 停止条件）、`config/agents/{safety_policy.yaml,task_library.yaml,team.yaml,autonomy.yaml.example}`、`agentops/loop/backlog.yaml`、`agentops/runs/<CARD>/` 证据模式；`agentops/lessons/{candidates,promoted}/` **两个都是空的**。

---

## 4. 横向对比与由此定出的战法

| 维度 | inspect_robot_ws | xinda_zy | yiye-main |
|---|---|---|---|
| 语言/栈 | ROS 2 Humble，py+cpp | Java 17 / SB 3.5.5 | Java 8 / SB 2.7.18 |
| 主源规模 | 13.8k 行 | 453.8k 行 / 5,682 文件 | 561.0k 行 / 7,319 文件 |
| 测试规模 | 15.7k 行 / 71 文件 / ~684 `def test_` | 642 文件 / ~10,000 `@Test` | 502 文件 / ~2,481 `@Test` |
| 测试:源 | **1.4:1（最健康）** | 0.035:1（按文件比 0.11） | 0.125:1（按行数） |
| 已跑绿证据 | 526→532 passed（日志+提交信息） | **112/112 + 47 份 XML 落盘** | **仅 18/18 单类**，全套无证据 |
| HEAD 可编译 | 是（无反证） | **否**（未跟踪 `OrderAggregate` 被已跟踪类引用） | **否**（compile RED） |
| DDD 分层 | 无（扁平节点包），但有 4 个纯逻辑先例 | tms-order 四层已就位；dispatch 双套并存 | 仅 3 个 mall 子模块；trade 双实现 |
| 可执行架构规则 | guard + evals + threshold_rules（4 层机判） | ArchUnit `DddArchitectureTest`（18 绿） | **无** |
| 路径级 guard | 有（3 档，含 human 级 safety） | **无** | **无** |
| 工作区脏度 | 12 项 | 132 项 | **35,149 项**（2.4 万是他人的） |
| skip/@Disabled | 1 skipped | 129 处 | **175 处 / 80 文件** |
| 特殊构建陷阱 | 无（colcon 直白） | `${revision}`+flatten 互锁、G1 SIGSEGV | 必须显式 `-Drevision`，否则 validate 都失败 |

### 由此定出的四条战法（B2 蓝图的约束）
1. **inspect_robot_ws：原地手术。** 基线最绿、规则最硬、测试最重，是唯一可以直接开重构卡的项目。做法照抄它自己的先例（`PatrolPlanner`/`EvidenceRing`/`VoicePolicy`）：把 `RosclawNode` 的 25 个可变字段按状态簇抽成无 ROS 依赖的纯逻辑聚合，先加失败用例再抽。`RosclawNode` 与 `FireExec` 都在 human/confirm 级路径上 → 卡片 `risk_level` 不得低于 `confirm`。
2. **xinda_zy：试点先行，且必须先修「证据缺口」。** 112/112 是真的但**聚合根 48 个用例从未执行**——所以第一张卡不是重构，是让 `OrderAggregateTest`/`AddressValueObjectTest` 真的跑起来（RED→GREEN）。在此之前不许宣称 tms-order 有聚合根覆盖。构建必须走 `-am` 生命周期 + `-Xmx1g` + 单镜像 settings，禁止正规 `mvn install`（会重写 53 个被跟踪的 flatten 产物，污染他人工作区 = HC-04）。
3. **yiye-main：先立门禁再动刀。** 35,149 项脏变更里 2.4 万是他人的，任何写操作都可能踩到；HEAD 编译不过；全套测试从未跑绿；**零可执行架构规则**。所以第一阶段只允许两类卡：(a) 只读勘察/建档（`risk_level: auto`，`allowed_paths` 限定在新建文档目录）；(b) 建门禁本身（ArchUnit + 一个能跑的最小 reactor + `ci/`）。重构卡一律 `blocked` 直到 (b) 完成。另需先解决 compose 的 RabbitMQ/RocketMQ 不匹配与「5 个入口只部署 1 个」的事实澄清。
4. **三项目共同的第一张卡：把 guard 路径规则从「只有 example」变成「每个项目一份真实 paths.yaml」。** 现在 xinda_zy 与 yiye-main **完全不在 guard 覆盖内**，意味着 agent 在这两个项目里写任何路径都不会被判越界——这是军团化调度前必须堵的洞。

### 军团调度的硬约束（来自本次勘察，写进卡库 constraints）
- **worktree 意识**：inspect_robot_ws 有 15 个兄弟 worktree 共用一个 `.git`。卡片必须写明目标 worktree 与分支，`git status` 与 `git log` 一律在指定 worktree 内执行，禁止跨 worktree 推断状态。
- **他人 WIP 清单（不得动、不得 stash、不得覆盖）**：inspect 的 `ci/static.sh` + `.gitignore` + `src/insp_evidence/package.xml` + `tests/static/test_safety_keys.py`；xinda 的 132 项（尤其 `domain/aggregate/**` 与 `application/dto/**`）；yiye 的 23,839 条 `archive/phpcode` 暂存重命名 + `.image/*` 修改。
- **证据口径**：`-DskipTests`、`-Dmaven.test.skip`、`@Disabled`（yiye 175 / xinda 129）、`skip` 标记一律不算通过证据；surefire XML 或 pytest 输出必须落盘到 `agentops/runs/<CARD>/`。
- **不可编译的 HEAD**：xinda 与 yiye 都要先有「最小可编译子集」的机判命令，卡片 acceptance 才有意义。

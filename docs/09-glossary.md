# 09 · 通用语言表（术语唯一口径）

> DDD 的第一件交付物就是通用语言表（`04-legion-roles.md` §1 把"通用语言表"列为参谋部产出）。
> 本框架的文档里同一件事长期有两三个叫法，这份表负责收敛：**术语只在这里定义，别处只用不加解释**。
> 每行「机器落点」是该术语在代码/配置里的真名；「不是什么」是最容易踩的混用。

## 1. 组织与执行

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **战线 / division** | 一个被指挥的目标项目及其台账、门禁、缺口 | `registry.legion.yaml` 的 `divisions[].id`（如 `inspect-robot-ws`） | 不是 git 分支，不是 worktree，不是模块 |
| **项目 / project** | 一个独立 git 仓根，可被中枢登记 | 运行时读 `projects.yaml` 的 `projects[].id` + `repo`；该文件是现场，字段口径在 `templates/projects.example.yaml` + `schemas/projects.json` | 不是"仓库里的子目录"（嵌套 git 根必须拆开登记，见 `07` 第 1 步） |
| **卡 / 任务卡 / card** | 唯一执行入口，一张卡 = 一次可回滚的改动 | 卡库 `backlog.yaml` 的 `tasks[]`，`id` 同时是分支名与证据目录名 | **不是聊天记录、不是会议纪要、不是 TODO 行** |
| **工单 / work order** | 卡被派下去时生成的执行说明（含红线动作枚举） | `agentops_hub.plan.work_order()`；v1 落 `data/logs/team/orders/<id>.md` | 不是卡本身；卡是持久真源，工单是一次性产物 |
| **台账 / backlog** | 一个战线/框架的全部卡及其状态 | v1 `<repo>/agentops/loop/backlog.yaml`；v2 `projects/<id>/backlog.yaml` | 不是周报，不是快照文档 |
| **波次 / wave** | 一批有先后依赖的卡，前一波未过不许开下一波 | 卡面 `depends_on` + `05` §3 的顺序 | 不是 sprint，不是日历周 |
| **tick** | 一次调度动作：选一张卡、派一张单 | `scripts/agent_loop_tick.py` + hermes cron job | 不执行任务本身（`01_军团调度协议` 不变式 1） |
| **profile** | hermes 侧收窄后的工具面身份 | `hermes_dispatch/profiles/*.yaml` | 不是角色（角色是编制概念，见 `04` §1.1 的映射与缺口） |
| **lane（派发档位）** | 这张卡交给本地档还是复杂任务档 | 卡面 `lane: local\|complex`（仅 v2 方言有该字段） | 不是风险等级；`risk_level` 管能不能自动合，`lane` 管谁来做 |

## 2. 边界与门禁

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **守卫 / guard** | 判定"这次改动能不能自动合"（路径分级 + 内容红线 + trailer） | `agentops_hub/guard.py`、`agentops/guard/guard.py` | 不是沙箱，不阻止进程写文件；纵深防御的一层（`../README.md` 安全声明） |
| **门禁 / gate** | 一组必须真的跑绿的命令 | `projects.yaml` 的 `gates`；项目侧 `ci/static.sh`、`make gate` | 不是"配置里声明了阈值"——声明了没人跑不算门禁（`06` §5 模式「声明了但没人跑」） |
| **评测集 / golden evals** | 证明守卫既放行正常又挡住越权的案例集 | v2 `evals/cases/*.yaml`；v1 `agentops/evals/cases/*.yaml` | 不是模型跑分（`03` R7：CLI 适用性只看实测） |
| **红线 / redline** | 跨路径的**写法级**禁止（删测试、放宽断言、`--no-verify`） | `policies/<id>.yaml` 的 `redlines` | 不是路径分级；命中即 `human` 且不许 trailer 洗白 |
| **`allowed_paths`** | 这张卡允许改动的 glob 白名单 | 卡面字段，越出判 `denied` | 不是提示词里的"劝告"；边界由代码保证（`04` §1） |
| **三档风险 `auto/confirm/human`** | 这次改动的不可逆程度 → 机器有没有资格自动合 | 卡面 `risk_level` + `policies.tiers` | 不是难度；`human` 意为"机器没有签字资格" |
| **trailer** | 提交信息里的审批/安全引用尾注 | `Safety-Change-Ref:`、`Approval-Ref:` | 不是 commit message 正文；伪造尾注 = 立即终止该工具本轮任务 |

## 3. 演进与证据

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **证据 / evidence** | 可复算的产物路径或可重放命令 | 卡面 `evidence[]`；每卡四件套在**被迭代仓**里，经该战线的 `telemetry:` 采集（`06` §1） | **不是"已完成/测试通过"式文字**（`02` §6 铁律） |
| **三态 PASS / FAIL / NOT_RUN** | 门禁结果只有这三种，NOT_RUN 不许写成 PASS | `gate-results.md` 原样输出 | 不是"大概通过了" |
| **候选教训 / `HC-xx`** | 尚未晋升的事故条目 | 人读轨 `docs/03_自我学习日志.md`；机器轨 `state/<pid>/lesson_candidates.jsonl` | 不是收编完成的教训 |
| **收编 / pinned** | 教训被真实存在且可运行的用例钉住 | 正式库 `lessons.yaml` 的 `case:` 指向该用例文件 | 不是"已写进文档"；`case:` 文件查不到即未收编（`HC-06`） |
| **正式轨教训 / `L-xx`** | 已晋升、带复核期限的经验 | `projects/<pid>/lessons.yaml`（v2）/`agentops/memory/lessons.yaml`（v1，gitignore） | 不是散文；过期仍 `active` 会被 `lessons.check()` 报 FAIL |
| **纯核 / pure core** | 零框架依赖、零 IO 的领域逻辑 | 例：`PatrolPlanner`、`EvidenceRing`、`SafetyValidator` | 不是"某个 service 类"；纯核的判据是能脱离运行时单测 |
| **characterization 测试** | 用**当前（哪怕错误的）行为**固化断言，再搬代码 | 先 RED 的静态/单元用例 | 不是"正确行为测试"；它是"证明是重构不是重写"的手段（`05` §1 纪律 1） |
| **白名单（边界例外）** | 首版边界用例登记下来的存量违规 | 静态契约用例的例外表 | 不是配额：只许减不许增（`05` §2） |

## 4. 文档与规范自身

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **规范层 / 记录层** | 长期口径 vs 时点快照 | `docs/NN-kebab.md` vs `docs/NN_中文.md`（`docs/README.md` §1） | 不是"英文文档 vs 中文文档"——按时效分，不按语种分 |
| **真源 / source of truth** | 同一事实唯一允许**维护**的位置，且必须是入库的那一份 | `schemas/`、`policies/`、`templates/`、`registry.legion.yaml` | 不是"最先被引用的那份"，也不是"运行时被读到的那份"：`projects.yaml` 与 `agentops/**/backlog.yaml` 是读取入口但属现场文件（见 §5），把它们当真源会导致新克隆上无物可对账（`HC-09`/`ADR-0007`）；漂移即为缺陷 |
| **方言 / dialect** | 两种同时在册的卡库契约（v1 战役 / v2 中枢） | `agentops/schemas/backlog.json` vs `schemas/backlog.json`（`02` §0） | 不是版本新旧可混用；一份卡库只能用一种 |
| **ADR** | 已定决策及其代价，供以后翻案时有依据 | `docs/adr/` | 不是设计文档；ADR 只记"为什么这样定"，不记"怎么做" |

## 5. 现场、模板与分发

> 这一节是 2026-11-04 一天之内复发七次（`HC-07`/`09`/`10`/`12`/`13`/`15`/`16`）之后补的：
> 那几个事故之所以反复发生，是因为「现场」「模板」「回退」「漂移」在文档里被混着叫——
> `HC-16` 是同一族里最省事也最容易漏的一种：连「哪个文件算真源」这张清单本身就把现场列了进去。
> 口径决策见 [`adr/0007-runtime-state-example-fallback.md`](adr/0007-runtime-state-example-fallback.md)。

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **运行现场 / 现场文件** | 本机跑出来的状态文件，必然带本机绝对路径或当日在途状态，因此不入库 | `.gitignore` 的 `/state/`、`/data/`、`/projects.yaml`、`agentops/{loop/backlog,memory/lessons,registry}.yaml` | 不是"配置备份"，更不是"顺手提交的东西"——入库即隐私扫描红（`HC-01`/`HC-13`） |
| **模板 / `*.example.yaml`** | 现场文件的入库版本：教字段口径的起步夹具 | 各同名 `.example.yaml`（`agentops/registry.example.yaml`、`templates/projects.example.yaml` 等） | 不是"文档里的举例"；模板里每个路径字段都必须在同一次克隆里存在（`HC-12`） |
| **接线 / wiring** | 把入库的字段口径落到本机真实路径上的那次人工填写 | `cp templates/projects.example.yaml projects.yaml` 后改 `repo`/`gates`/`agent_cmd` | 不是"配置即代码"：只 `cp` 不改，体检会照报 `FAIL repo 不存在: /srv/work/…`；换机器要重接，因此它不算真源 |
| **回退 / example fallback** | 现场缺失时读同目录模板，并往 stderr 出声 | `agentops/paths.load_yaml_with_example(path, label)` | 不是"内置默认值"（那是 ADR-0007 里被放弃的方案）；现场存在时**绝不**改变优先级 |
| **`{LABEL}_FALLBACK`** | 一行告警：你现在在裸克隆上，读到的是夹具不是实况 | stderr `BACKLOG_FALLBACK` / `LESSONS_FALLBACK` / `REGISTRY_FALLBACK` | 不是错误，也不是"已配置好"；投产要用现场文件覆盖模板 |
| **未接下游 / `WARN`** | 某项一致性校验依赖别的战线才有的文件 | `agentops.inventory` 的 `WARN 未接下游: 缺 …（MCP 一致性未校验）` | 不是 drift，也不是通过；覆盖面缺口要出声，而不是凭空造一份假真源来变绿 |
| **双真源** | 同一事实被两处各写一份且已开始分叉 | `cross_check()` 报的 `卡库双真源——registry=… / projects.yaml=…` | 不是"文档重复"：重复只是难看，双真源会让两边被不同的人各改一半（`HC-10`/`HC-14`） |
| **drift vs warn** | 对账结果的两档严重度 | `drift` → 门禁红（启用位不一致）；`LEGION_WARN` → 出声不阻断（停用/未登记/无 `projects.yaml`） | 不是同义词；把 warn 升成 drift 会让"换台机器少接一条战线"的人开不了工 |
| **断口表** | 全新克隆上"文档对外承诺的命令"逐条实测清单 | [`07-adoption-guide.md`](07-adoption-guide.md)「全新克隆的已知断口」 | 不是 FAQ：每条都要有当时的报错原文 + 现在的复算输出 + 钉住它的用例 |
| **对账 / reconciliation** | 比对两份真源是否同指一处 | `scripts/legion_check.py`（战线表↔中枢接线）、`agentops/checks/staged_load.py`（暂存压力）、done 对账（ADR-0004） | 不是"跑一遍测试"：对账判的是记录一致性，测试判的是行为 |
| **复算 / recompute** | 让读者用一条命令自己得到同一个数 | 每个数字旁边跟着 `python3 …`；门禁侧 `bash scripts/all_gate.sh`（ADR-0006） | 不是"附上来源链接"；带日期的快照数字必须注明"以实跑输出为准" |
| **快照分发** | `git archive` / release tarball 摊开的目录（没有 `.git/`） | 复算前提的已知缺口：`commit: HEAD` 在其中无法解析（`HC-15`） | **不是**干净克隆——写复算命令时要连它的前提（一份有历史的 git 工作树）一起写 |

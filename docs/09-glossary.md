# 09 · 通用语言表（术语唯一口径）

> DDD 的第一件交付物就是通用语言表（`04-legion-roles.md` §1 把"通用语言表"列为参谋部产出）。
> 本框架的文档里同一件事长期有两三个叫法，这份表负责收敛：**术语只在这里定义，别处只用不加解释**。
> 每行「机器落点」是该术语在代码/配置里的真名；「不是什么」是最容易踩的混用。

## 1. 组织与执行

| 术语 | 一句话定义 | 机器落点 | 不是什么 |
|---|---|---|---|
| **战线 / division** | 一个被指挥的目标项目及其台账、门禁、缺口 | `registry.legion.yaml` 的 `divisions[].id`（如 `inspect-robot-ws`） | 不是 git 分支，不是 worktree，不是模块 |
| **项目 / project** | 一个独立 git 仓根，可被中枢登记 | `projects.yaml` 的 `projects[].id` + `repo` | 不是"仓库里的子目录"（嵌套 git 根必须拆开登记，见 `07` 第 1 步） |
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
| **证据 / evidence** | 可复算的产物路径或可重放命令 | 卡面 `evidence[]`、`state/runs/<pid>/<卡号>/` 四件套（`06` §1） | **不是"已完成/测试通过"式文字**（`02` §6 铁律） |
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
| **真源 / source of truth** | 同一事实唯一允许维护的位置 | `schemas/`、`policies/`、`projects.yaml`、`registry.legion.yaml` | 不是"最先被引用的那份"；漂移即为缺陷 |
| **方言 / dialect** | 两种同时在册的卡库契约（v1 战役 / v2 中枢） | `agentops/schemas/backlog.json` vs `schemas/backlog.json`（`02` §0） | 不是版本新旧可混用；一份卡库只能用一种 |
| **ADR** | 已定决策及其代价，供以后翻案时有依据 | `docs/adr/` | 不是设计文档；ADR 只记"为什么这样定"，不记"怎么做" |

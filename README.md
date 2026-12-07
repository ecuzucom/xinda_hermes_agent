# hermes-agent — Agent 军团科学管理框架

> **一句话**：让 AI agent 军团长期接管一个真实软件项目，靠的不是更强的模型，而是可机判的施工制度——
> 任务卡是唯一入口，`allowed_paths` 是写范围的硬边界，TDD 门禁决定能不能合并，教训库挡住同一个坑踩第二次。

**60 秒版**

- **是什么**：零第三方依赖的 Python 治理框架。v1 `agentops/` 单人闭环（卡 + 守卫 + 评测 + 教训），v2 `agentops_hub/` 多项目自迭代中枢，`hermes_board/` 只读看板把各 CLI 会话变成失败率与归因。
- **凭什么是这套**：结论来自 26MB agent 会话事件审计——**45.7% 的失败是协议类越界**，所以规则落在路径级、且每条都能被脚本判红，不是流程口号。
- **怎么验**：`bash scripts/all_gate.sh` 一条命令串起脱敏扫描 → pytest → 两套守卫评测 → 战线对账 → 开工预检，对外承诺的符号是 `ALL_GATE_OK`。
- **怎么接自己的项目**：`docs/07-adoption-guide.md`；想换推理后端到 Grok，见 [用 Grok 跑这套框架](#用-grok-跑这套框架)。

把「多智能体持续接管软件项目研发」做成一套可复制的工程框架：**任务卡驱动、路径守卫、TDD 门禁、教训沉淀、cron 自迭代**。
框架本身不含业务代码；它在三个生产战线（ROS 2 机器人 / Spring Boot 电商单体 / Java17 微服务）上被使用，
逐项目实测勘察见 [`docs/08_四项目勘察事实清单_Phase2.md`](docs/08_四项目勘察事实清单_Phase2.md)。

> **对外发布口径（2026-11-05 人类裁定，见 `NOTICE` 与 `docs/11` §1 B1-3）**：本仓**含**真实战线的目录名、
> 策略路径模式与门禁命令——它们以治理示例形态保留，用于说明某条规则为何存在；仓内**不含**这些项目的
> 源码、配置、SQL、凭据或任何可寻址的主机信息。`check_privacy.py` 不查业务模块名，
> 所以「扫描器绿」本身不等于发布许可。

## 它解决什么问题

Agent 主导开发三大顽疾（来自 26MB 会话事件审计的量化结论）：
1. **协议类失败**（45.7%）→ 任务卡带 `allowed_paths`，越界即红，守卫机判；
2. **教训不沉淀**（同类 bug 反复发生）→ `lessons.yaml` 只收「已被回归用例钉住」的教训，带 `expires_at` 强制复核；
3. **自我进化无节奏** → hermes cron 每工作日 tick 推进卡片，周日 sleep-time 复盘批量收 lesson。
   当下有**两条互不知情的调度链**，配额不是一回事：kanban 链每 tick ≤1 张、中枢链每轮 ≤2 张
   （`loop --max-cards 2`）。名义日派发量因此超过编制配额（≤3 并行 + 单写者），
   这条治理卡在框架卡库登记为 `FC-11`，口径见 `docs/01_军团调度协议.md`。

## 先读哪几页

文档分两层（分层理由与代价见 [`docs/adr/0005`](docs/adr/0005-doc-layering-single-source-for-rules.md)）：
**规范层** = 长命、单一真源、可执行；**记录层** = 某时点快照、只追加不改写。全部入口在
**[`docs/README.md`](docs/README.md)**，术语口径在 **[`docs/09-glossary.md`](docs/09-glossary.md)**。

| 你要做的事 | 去这一页 |
|---|---|
| 理解整体结构（包地图 / 真源优先级） | [`docs/01-architecture.md`](docs/01-architecture.md) |
| 写一张卡（v1 与 v2 两种方言先选边） | [`docs/02-card-schema.md`](docs/02-card-schema.md) §0 |
| 改门禁规则 / 想知道 R1~R11 原文 | [`docs/03-gate-rules.md`](docs/03-gate-rules.md)（唯一真源） |
| 把框架接到自己的项目 | [`docs/07-adoption-guide.md`](docs/07-adoption-guide.md) |
| 查某个词在这里到底指什么 | [`docs/09-glossary.md`](docs/09-glossary.md) |
| 看某个不可逆决策为什么这么定 | [`docs/adr/README.md`](docs/adr/README.md) |

## 目录

```
agentops/            # v1 核心闭环（Python，无第三方依赖；MIT 历史快照）
  loop/              #   backlog.yaml 任务卡 + plan.py 状态机校验
  evals/             #   守卫评测集（allow/deny/warn 案例，防 agent 权限退化）
  memory/            #   lessons.yaml + check.py（教训存活率巡检）
  guard/             #   allowed_paths 越界拦截（唯一已修好 example 回退的加载器）
  checks/            #   配置漂移检测（hermes/openclaw MCP 面真值对账 + 暂存压力）
  upstream/          #   外部代码引入登记表（license / pin / signoff）
  inventory.py       #   本机 agent 清单机判（输出前自动 _assert_no_secrets）
agentops_hub/        # v2 workspace 级自迭代中枢（卡片库/门禁/闭环运行器，Apache-2.0）
hermes_board/        # agent CLI 会话与任务执行看板（只读观察子系统，纯标准库）
  adapters/          #   各 CLI 形态解析器：转录型 jsonl + 事件流 segments + 任务清单 plan
  states.py          #   八态收口：project 回填、重复调用打标、结果相关性、僵死 running 改判
  errors.py          #   错误归因唯一真源（derive/issues/experience 共用，14 类细项 + 7 类域）
oagent/              # 只读分析型 agent（任务清单 plan 的消费方）
gate/                # 派单/合入门禁的脚本侧实现（规则原文在 docs/03-gate-rules.md）
policies/ schemas/ templates/ examples/   # 机判策略、卡库 JSON Schema、脱敏模板、可跑样例战线
registry.legion.yaml # 战线登记（入库真源，3 个 division）；projects.yaml 是本机接线，不入库
scripts/             # 门禁与运维（all_gate / legion_check / legion_preflight / secret_scan / safe_commit）
hermes_dispatch/     # 任务卡下发与执行情况查看（cli.py：submit 白名单校验+审计、status 只读观察卡；
                     #   需求真源 docs/14-task-dispatch-and-execution-view.md）+ profile ACL
                     #   （engineer/reviewer/readonly 三档）。注意这里**没有** cron 模板：
                     #   排程真值表在 docs/01_军团调度协议.md（记录层），配置模板在 scripts/hermes_config.example.yaml
docs/                # 规范层 01~07 + 09-glossary + adr/；记录层 00_~10_（续号会涨，见 docs/README.md §1）
```

## 快速开始

**只有这一条命令是对外承诺的门禁**，干净克隆 + 一份 `projects.yaml` 接线即可跑通（模板在 `templates/`，本机绝对路径不入库）：

```bash
bash scripts/all_gate.sh        # → ALL_GATE_OK
```

它串起五步（`cat scripts/all_gate.sh` 为准）：
`secret_scan` → `pytest tests/`（含 v2 golden 评测）→ `agentops.evals.run`（v1）
→ `legion_check` → `legion_preflight`。干净克隆上的实测基线（2026-11-05）：

```
SECRET_SCAN_OK
N passed / 0 skipped             # 条数不写死（钉住 HC-02 的裁定见下）。复算：
                                 #   python3 -m pytest -q --collect-only $(git ls-files 'tests/*.py') | tail -1
                                 # 只数入库文件：本仓有并发 agent 在同一棵工作树上写在制品，
                                 # 整树收集数比入库数多出来的那几条不属于干净克隆。
                                 # 为什么不"当场对账"：嵌套跑一次 pytest 收集会把这条门禁从 ~30s 拖到 459s，
                                 # 慢到没人跑的门禁等于没有门禁（判据与实测都写在
                                 # tests/test_doc_facts.py::test_readme_does_not_pass_off_a_stale_test_count）。
                                 # skip 已归零——CONTRIBUTING.md / SECURITY.md 落地后那条「尚未落地」的 skip 转 pass。
AGENT_EVAL_OK cases=14 deny=10   # v1 守卫评测
EVALS_OK total=12 deny=9         # v2 golden（agentops_hub.evals，经 tests/test_evals.py 跑）
LEGION_OK divisions=3 drift=0
PREFLIGHT_OK divisions=3
ALL_GATE_OK
```

> **在别人机器上会停在哪**：`all_gate.sh` 最后两步要读本机接线的 `projects.yaml` 与三条战线的台账
> （都在仓外的工作目录里，绝对路径不入库）。现场文件不在时，前四步照样绿，`PREFLIGHT_OK` 必然红——
> 那不是回归，是「台账不存在」。这条断口的成因与补齐顺序写在 `docs/07-adoption-guide.md`「全新克隆的已知断口」。

想只复算其中一项：

```bash
python3 scripts/secret_scan.py .             # 推送前脱敏门禁（命中即非零退出）
python3 -m agentops.evals.run                # v1 守卫评测
PYTHONPATH=. python3 -m agentops_hub.evals   # v2 golden 评测
python3 scripts/legion_check.py              # 战线登记对账
python3 scripts/legion_preflight.py          # 自治 tick 开工前逐战线台账预检（含暂存压力读数）
```

v1 的三个加载器现在**自带模板回退**（教训 `HC-09`，2026-11-04 收编）：裸克隆上不铺现场
也能跑，会往 stderr 打一行 `*_FALLBACK` 说明它用的是评审夹具——那是正常状态，不是配错了。
只有 `projects.yaml` 仍要先铺（它必然写着本机绝对路径，属本地接线，不在回退口径内）：

```bash
cp templates/projects.example.yaml       projects.yaml                 # 改 id / repo / gates
python3 -m agentops.loop.plan --check                                   # → BACKLOG_FALLBACK + BACKLOG_OK tasks=14
python3 -m agentops.memory.check                                        # → LESSONS_FALLBACK + LESSONS_OK count=5
python3 -m agentops.inventory                                           # → REGISTRY_FALLBACK + INVENTORY_OK agents=3 drift=0
python3 -m agentops_hub.loop --check                                    # v2 中枢体检（坏配置逐行 FAIL，不再崩栈）
```

要投产就用现场文件覆盖模板（`cp agentops/loop/backlog.example.yaml agentops/loop/backlog.yaml` 起步）：
现场存在时优先级高于模板，回退只补空位。`agentops.inventory` 的模板是
`agentops/registry.example.yaml`（此前**连 `.example` 都没有**，见 `HC-09` 第 2 条）；
战线级对账仍以 `scripts/legion_check.py` 为准，它已把 `registry.legion.yaml` 与
`projects.yaml` 的卡库指向做成同一条比对（启用位不一致 = drift，停用位 = `LEGION_WARN`）。
逐条根因与复算口径见 [`docs/07-adoption-guide.md`](docs/07-adoption-guide.md)「全新克隆的已知断口」，
对应教训 [`HC-09`/`HC-10`/`HC-12`/`HC-13`](docs/03_自我学习日志.md)（`HC-12`：模板自身也必须自指自洽，
`python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml` → `LESSONS_OK`；
`HC-13`：跑完上面四条命令 `git status` 不该多 `??`——`/data/` 与 `agentops/registry.yaml` 属运行现场，
由 `.gitignore` 兜住，反向判据是模板与入库真源不许被同一规则误伤）；
别把单条命令当门禁，承诺以 `all_gate.sh` 为准。

会话执行看板（只读：解析各 agent CLI 历史会话 → 任务/失败/经验统计）：

```bash
PYTHONPATH=. python3 -m hermes_board sources                # 全部 CLI 数据源盘点
PYTHONPATH=. python3 -m hermes_board ingest                 # 采集全量（增量、脱敏）
PYTHONPATH=. python3 -m hermes_board ingest --cli codex    # 按 CLI 过滤
PYTHONPATH=. python3 -m hermes_board ingest --cli qoder-plan,qoder-segments,oagent  # 事件流+任务清单
PYTHONPATH=. python3 -m hermes_board analyze               # 状态收口 + 归因 + 经验提炼
PYTHONPATH=. python3 -m hermes_board kpi                   # 终端打印核心指标
PYTHONPATH=. python3 -m hermes_board trend --days 14       # 失败趋势可视化（按天×错误类型）
PYTHONPATH=. python3 -m hermes_board report                # 生成 Markdown/JSON 报告（含失败趋势图）
PYTHONPATH=. python3 -m hermes_board serve                 # 本地只读 Web 看板 127.0.0.1:8788
PYTHONPATH=. python3 -m hermes_board kanban                # 统筹卡分派与执行进度（读 hermes 看板库）
PYTHONPATH=. python3 -m hermes_board kanban --watch 60     # 监听：进度指纹变化时才播报（Ctrl+C 退出）
```

派单与逐卡取证（`submit` 会真的建卡，**不是**只读；参数白名单、退出码与审计口径见
[`docs/14-task-dispatch-and-execution-view.md`](docs/14-task-dispatch-and-execution-view.md)）：

```bash
PYTHONPATH=. python3 -m hermes_dispatch submit --board <slug> --assignee <role> --title <text> --dry-run
PYTHONPATH=. python3 -m hermes_dispatch submit --board <slug> --assignee <role> --title <text> \
        --workspace worktree --branch wt/<id> --priority 90 --dry-run   # 四种工作树形态任选
PYTHONPATH=. python3 -m hermes_dispatch control --board <slug> start --task <task_id>   # 生命周期动词白名单
PYTHONPATH=. python3 -m hermes_dispatch adjust --board <slug> --task <task_id> --priority 95 --model none
PYTHONPATH=. python3 -m hermes_dispatch status --board <slug> --card <task_id>   # 只读观察卡
python3 scripts/verify_card_execution.py --board <slug>    # 状态声明 vs 运行事实，有漂移即退出码 1
```

> 三条写命令（`submit`/`control`/`adjust`）都是白名单参数 + 逐次审计，`--dry-run` 只打印
> 上游命令不执行；`stop` 只归档，物理删除（`--rm`）不从本包暴露。看板读数里的
> `工作树=…`（`scratch`/`worktree`/`dir`，含分支与项目）与 `worker pid` 属只读观察面，
> 默认只出路径末段，要全路径加 `--full-paths`（隐私口径见
> [`docs/18-worktree-priority-and-card-sets.md`](docs/18-worktree-priority-and-card-sets.md) FR-W5）。

> `kanban` 读的是 **hermes kanban 自己的库与状态机**（todo/ready/running/blocked/done/archived），
> 与上面九态口径分开统计、互不并入——并入会让失败率分母随排队长度漂移。分派归属**两条通道，优先用结构链**：
> 统筹卡在自己板内建的卡带 `creator_task_id`（实测 inspect-robot-ws 板 5 张）与 `task_links`，此时
> `attribution=creator_task_id`；由外部（openclaw）派单、字段为 null 的卡没有结构链，退回按「统筹卡开跑之后
> 新建的卡」推断并标 `attribution=time_window`。每张看板都同时给出 `link_evidence` 实测计数，
> 「哪条通道用了几次」当场可复算，不把推断说成链接。

本地小模型 agent（`oagent`，Ollama 推理；安装后同名 `oagent` 命令与 `python3 -m oagent` 等价）：

```bash
PYTHONPATH=. python3 -m oagent --version                          # 打印版本
PYTHONPATH=. python3 -m oagent run "把 x 重构为 y" --mode ask --json   # headless 一次性任务（九态终态进看板）
PYTHONPATH=. python3 -m oagent reflect --session last --db state/board.db      # 模型反思 → SQLite candidate
PYTHONPATH=. python3 -m oagent lessons --status candidate --db state/board.db # 查看待审经验
PYTHONPATH=. python3 -m oagent lessons --approve LESSON_ID --db state/board.db # 人工晋升 → 重建 promoted.md
```

## 用 Grok 跑这套框架

框架不绑模型：守卫、卡库、门禁、看板只认**事件与文件**，不认是谁在推理。换成 Grok，改的是「谁来干」这一层，
治理口径一条都不用动。下面两条路径，一条今天能接，一条是路线图——写在这里是为了让路径可被复算，不把计划说成现状。

### 一、模型层：把执行端的推理换成 Grok API

`hermes_dispatch` 派出去的卡由 Hermes CLI 执行，Hermes 的模型段走 OpenAI 兼容协议
（见 `scripts/hermes_config.example.yaml`：`provider: custom` + `base_url`）。把端点指向 Grok 的兼容接口即可：

```yaml
model:
  default: "grok-4.6"          # 按你账号可用的版本填
  provider: custom             # Hermes 0.22.4 的 provider 校验列表里没有 xai，OpenAI 兼容端点一律走 custom
  base_url: "https://api.x.ai/v1"
  api_key: "<从环境变量注入，勿入库>"   # secret_scan 是 all_gate.sh 第一步，硬编码会被拦
  context_length: 131072       # Hermes 0.22.4 有 64000 硬门槛，低于即 raise
```

换完按这张顺序自查，别只看「没报错」：

```bash
python3 -m hermes_dispatch submit --board <slug> --assignee <role> --title <text> --dry-run  # 先空跑，确认参数白名单
python3 -m hermes_dispatch status --board <slug> --card <task_id>                            # 卡是不是真在跑
python3 scripts/verify_card_execution.py --board <slug>                                      # 状态声明 vs 运行事实
```

第一张卡请开 `risk_level: human`（只出报告），确认卡在 `allowed_paths` 内取证、产物落进 `agentops/runs/<CARD>/` 之后再放 `auto`。

**口径**：本仓 CI 不含任何模型凭据，`pytest` 里没有一次真实调用——上面是接入口径与 Hermes 侧配置形态，
不是「clone 下来就能复算已验证」的结论。

### 二、执行端：把 Grok Build 的会话接进看板（未实现）

`hermes_board` 现在解析五类源（codex / qoder / openclaw / hermes / oagent），统一成 `Event` + `SessionDoc`
（`hermes_board/adapters/base.py`）。接 Grok Build 就是新加一个 adapter：先 `python3 -m hermes_board sources` 盘点会话目录，
再按转录型（jsonl）或事件流（segments）落一个同名模块，派生层（状态收口、错误归因、KPI）不用改。
**这一条还没做**，当前看板里没有 Grok 的任何数据；验证路径与判据登记在
[#1](https://github.com/ecuzucom/xinda_hermes_agent/issues/1)。

想直接开工：`templates/grok-migration.example.yaml` 是成套的三张卡——先证明后端跑通且取证无漂移，
再做 qwen/Grok 同批卡对照，结论成立才接看板 adapter。复制进 `projects/<id>/backlog.yaml` 再派单。

### 三、没有 CLI 的执行端：把它当施工单消费者

Grok Bot 这类「自带一台电脑」的 agent 没有可编程入口，只能读一段自然语言。硬接就得解析它私有的会话存储，
那是反编译别人的客户端，不是集成。所以走第三条：**卡是唯一真源，施工单是卡的投影**。

```bash
python3 scripts/sand_brief.py --backlog projects/<id>/backlog.yaml --card T-XXX --out agentops/runs/T-XXX/brief.md
```

它把 objective / constraints / allowed_paths / acceptance 原样搬进一份作业书，并规定回报格式（判据 → 证据路径）；
回来之后仍由 `scripts/verify_card_execution.py` 和卡上的 acceptance 判通过，**不采信对话里的自述**。
换执行端因此不改治理口径——这正是本仓唯一承诺的那件事。

**这一格的边界（2026-12-07 真机验收）**：施工单是文字，不是沙箱。实测执行端会在 `allowed_paths` 之外
建自己的工作副本——真正拦得住的是 `guard`，不是一段 prompt。它每跑一条本机命令还要人点一次确认，
所以定位只能是**人在环**：人贴施工单、人批权限、回来由脚本对账，别把它写进无人值守的派单链。

**还有一类失败要单独防：伪证。** 同一张卡换后端对照时，出现了这样一种回报——格式完全合规、
退出码也真，只是 `EVIDENCE` 里那几个文件名全是从施工单上抄的，它根本没有工具、没看过那个目录。
这种回报在验收侧是"过"的。所以要有一条硬判据：证据行必须带来施工单之外的读数
（字节数、mtime、退出码、耗时），否则不算证据。`scripts/evidence_lint.py` 把这条判据变成退出码，
按 `--brief` 与 `--report` 两个入参跑，写进日志里那句判词是 `EVIDENCE_LINT_OK`；
在施工单这一侧，`scripts/sand_brief.py --check-report <回报>` 直接把这个对账接上，
所以"贴施工单 → 收回报 → 对账"是一条命令的事。

## 任务卡法典（核心抽象）

| 字段 | 语义 |
|---|---|
| `objective` / `inputs` | 干什么 + 真实证据路径（`inputs` 只准填 grep 实测结果，禁止转录文档数字——教训 `HC-02`） |
| `acceptance` | **一条可机判命令**，无证据视为未完成 |
| `allowed_paths` | 写范围硬边界，越界即拒 |
| `risk_level` | `auto`（直接干）/ `confirm`（外层确认）/ `human`（只出报告） |
| `status` | backlog→planned→in_progress→review→done，blocked 任意态 |

卡库有**两套并存的方言**：v1 `agentops/`（ID `AG-/XD-/YY-/FC-`，12 必填，owner 收 5 值枚举）与
v2 `agentops_hub/`（ID `T-*`，13 必填含 `lane`）。对比表与选边规则见
[`docs/02-card-schema.md`](docs/02-card-schema.md) §0；ID 正则泛化的裁定见
[`docs/adr/0002`](docs/adr/0002-card-id-generalization.md)。

TDD 节奏铁律：先提交 **失败用例（RED）** 再改实现；`-DskipTests`、`-Dmaven.test.skip`、`@Disabled`、
`skip` 标记一律不算通过证据，产物（surefire XML / pytest 输出）必须落盘到 `agentops/runs/<CARD>/`。
DDD 纪律：聚合根为唯一写入模型；跨限界上下文只走 OHS/ACL，禁止跨模块裸 import。

## 安全声明

- 本仓库只提交 `*.example` 配置模板，凭据零入库；本地与 CI 用 `scripts/secret_scan.py` 把关（它是 `all_gate.sh` 第一步）。
- 发布脱敏由 `secret_scan.py` + `check_secrets.py` + `check_privacy.py` 三个门把关，**没有**额外的打包脚本这一步。
  `NOTICE` 与 `.gitignore` 的旧版本各点名过一个从未入库的打包脚本（教训 [`HC-11`](docs/03_自我学习日志.md)），
  两处文案已更正；`tests/test_doc_facts.py` 现在会机判「散文里写的 `scripts/*` 必须存在」，这类幽灵引用再也回不来。
- guard/evals 是纵深防御不是沙箱：收窄 agent 能力面请用 profile ACL（见 `hermes_dispatch/profiles/`，
  目前只覆盖 5 个 owner 值中的 3 个，缺口见 [`docs/04-legion-roles.md`](docs/04-legion-roles.md) §1.1）。

## License

- 新增工程（含 `agentops_hub/`、`hermes_board/`、`oagent/`）：Apache-2.0（见 `LICENSE`）
- 历史快照（`agentops/` v1 框架等，2026-11 之前的 master 提交）：MIT（见 `LICENSE-MIT`）
- 双许可如何切分、以及为何保留 v1 不重写：[`docs/adr/0001-dual-license-v1-v2.md`](docs/adr/0001-dual-license-v1-v2.md)

# docs 文档地图

> 这一层只回答一个问题：**你要找的东西写在哪一份文档里，以及它说的话还算不算数**。
> 进来先读这里，不要直接猜编号。

## 1. 两层文档，两套编号（不要混）

| 层 | 文件名形态 | 时效 | 内容 |
|---|---|---|---|
| **规范层** | `NN-kebab-case.md`（英文 slug） | 长期有效，改了就影响以后所有卡 | 架构、卡 schema、门禁规则、角色编制、方法论、进化机制、接入指南 |
| **记录层** | `NN_中文名.md`（下划线 + 中文） | **时点快照**，只追加不改史 | 战役总案、调度协议实例、作战快照、学习日志、台账、待批简报、勘察事实 |

同一个编号在两层里各有一份（`01-architecture.md` 与 `01_军团调度协议.md`），
**这是既成事实，不是笔误**——历史上规范层先英文命名，记录层是战役产出。
新文档按层续号：规范层已用到 `07`，另有 `09-glossary.md`（`08` 被记录层的事实清单占走，
词表只能跳号）；记录层已用到 `10_`。续号现状别背，复算
`ls docs/ | grep -c '^0[0-9]-'`（规范层）与 `ls docs/ | grep -c '^0[0-9]_\|^1[0-9]_'`（记录层）。
所以**编号不承载层级信息，前缀 `-` 还是 `_` 才承载**。

在途草稿不算任何一层。`docs/superpowers/{plans,specs}/` 是 agent 生成的实现计划与设计稿，
2026-11-05 随 `oagent`/`hermes_board` 那批改动能一起入库，并按 §2 登记；它们**不属于两层中的任一层**
（既不是长期规范，也不是战役快照，而是某一次实现的图纸），判层靠前缀 `-`/`_`，这两个文件名两者都不是。
入库之后它们就进了 `tests/test_doc_facts.py` 的视野：唯一入口、§2 的目录表、
`test_every_file_under_docs_is_indexed` 都管得到它们（登记了才算真源，同 `HC-16`）。
另一处根层 `doc/`（当日开源准备度工作稿）已按「先续号、再登记」两步转正为
`11_开源就绪_Phase3.md`，目录已删，别再造回来——`test_no_stray_markdown_is_tracked`
会把根层另开的 `doc/` 直接判红。

第三类是**仓的门面文件**，它们不属于任何文档层，也不该被当成"根层另开的文档目录"：
`README.md`、`CONTRIBUTING.md`、`SECURITY.md`、`CHANGELOG.md`、`CODE_OF_CONDUCT.md`、
`SUPPORT.md`、`GOVERNANCE.md`（清单以 `tests/test_doc_facts.py` 的 `_ROOT_COMMUNITY_MD`
为准，复算 `python3 -c "import sys;sys.path.insert(0,'tests');import test_doc_facts as T;print(sorted(T._ROOT_COMMUNITY_MD))"`）。
其中 `CONTRIBUTING.md` 与 `SECURITY.md` 已于 2026-11-05 落地（复算
`python3 -m pytest tests/ -q -rs` → 不再出现 `SKIPPED ... CONTRIBUTING.md 尚未落地`）；
其余四个仍是集合里的预留位，**不存在也不判红**——它们是放行名单，不是待办清单。
放行**按文件名**而不是按目录：`docs/` 仍然是技术文档唯一的家，根层随便起个
`ROADMAP.md` 照样判红。要新增门面文件就改那个集合，别把规则放宽成"根层 md 都行"——
那样两层划分的边界就没了（理由见 [`adr/0005-doc-layering-single-source-for-rules.md`](adr/0005-doc-layering-single-source-for-rules.md) 的 2026-11-04 追加）。

## 2. 按问题找文档

| 你的问题 | 去这里 | 类型 |
|---|---|---|
| 这套东西分几层？仓库里那些包各是什么？ | [`01-architecture.md`](01-architecture.md) | 解释 |
| 任务卡每个字段什么意思？该用哪种方言？ | [`02-card-schema.md`](02-card-schema.md) | 参考 |
| R1~R11 门禁规则为什么存在？ | [`03-gate-rules.md`](03-gate-rules.md) | 参考 + 解释 |
| 有哪七个角色？owner 该填什么值？ | [`04-legion-roles.md`](04-legion-roles.md) | 参考 |
| 存量系统怎么重构才不返工？ | [`05-ddd-tdd-method.md`](05-ddd-tdd-method.md) | 方法 |
| 证据怎么留？教训怎么晋升？KPI 怎么算？ | [`06-self-evolution.md`](06-self-evolution.md) | 参考 |
| **把一个新项目接进来** | [`07-adoption-guide.md`](07-adoption-guide.md) | 操作 |
| 术语到底指什么（战线/division/卡/工单/台账…） | [`09-glossary.md`](09-glossary.md) | 参考 |
| 任务卡怎么安全下发？执行情况怎么看才算数？ | [`14-task-dispatch-and-execution-view.md`](14-task-dispatch-and-execution-view.md) | 需求（FR-D 下发 / FR-V 查看） |
| 卡跑在哪个工作树怎么看？急迫度怎么从卡面管到派单？卡片集要不要实体？ | [`18-worktree-priority-and-card-sets.md`](18-worktree-priority-and-card-sets.md) | 需求（FR-W 工作树 / FR-P 优先级 / FR-S 卡片集 / FR-G 分组视图） |
| 某个设计为什么这样定？ | [`adr/README.md`](adr/README.md) | 决策记录 |
| 现在仗打到哪一步了？ | `02_作战状态快照_Phase1.md` → `04_军团台账.md` → `05_待批卡方案简报.md` | 记录 |
| 这场战役最初是怎么规划的（v2.1 已降级为记录层） | `00_科学管理方案v2_DDD_TDD军团总案.md` | 记录（总纲，规则均已迁至规范层） |
| 三个目标项目的真实现状事实 | `08_四项目勘察事实清单_Phase2.md` | 记录（事实底座） |
| 同类错误会不会再犯？ | `03_自我学习日志.md`（候选轨） | 记录 |
| 军团怎么被 cron 驱动的（实例，非规则原文） | `01_军团调度协议.md` | 记录 |
| 并发改造（治本 C）批不批？ | `09_治本C_lane并发改造卡.md` | 记录（**待批**，结论=暂缓） |
| 真模型编辑真项目怎么落地（治本 D）？ | `10_治本D_真模型编辑真项目落地卡.md` | 记录（2026-11-05 入库） |
| 本仓怎么开到「可开源」、发布前后哪些是 agent 无权自批的闸 | `11_开源就绪_Phase3.md` | 记录（BLOCKER 清单 + §5 发布流程 + §6 执行顺序） |
| Phase 2 之后今天实测新增了什么、哪些前提被推翻 | `12_四战线勘察增量_Phase3_20261105.md` | 记录（含本页 §2 一次假 P0 的就地更正 / yiye diff 噪声根因 / FC-13~19 来源） |
| 本地 qwen（Ollama）与云端 kimi 通道对智能体的实际差别 | `13_本地qwen与云端通道对智能体的影响_20261105.md` | 记录（看板库实测对照，含 §5 局限；不构成路由裁定） |
| 高 star 开源项目的规范/门禁/前端机制各自落到哪张卡 | `14_参照系调研_高star开源项目的规范门禁与前端范式_20261106.md` | 记录（出处对照表；§5 含一次「锚点指向不存在文件」的本机取证纠错，不构成发布许可） |
| 第二轮调研：四项目 Spec 化落地与前端缺口量化 | `14_参照系调研_第二轮四项目落地_20261107.md` | 记录（新一轮基线读数；机制出处沿用上一轮不重抄，不构成发布许可） |
| 三条业务战线本轮新落的 11 张业务卡与基线读数 | `15_四战线业务需求丰富_20261106.md` | 记录（AG-19~22 / XD-05~07 / YY-19~21；含一次「零测试」假命题的当场撤回；本轮未派单） |
| 任务失败率到底多少、为什么不是「卡死」、六条杠杆各落到哪张卡 | `16_任务失败率分析_六条降失败率杠杆_20261106.md` | 记录（attempt 面 87.1%／心跳全新鲜⇒截断；含一次「聚合 38.4% 可作基线」的当场撤回） |
| 隔壁 openclaw-legion 的会话/任务面教会我们什么、以及它为什么三月就死 | `17_openclaw_legion参照系_会话采集面的健壮化_20261106.md` | 记录（采集面 7 项处置对照 + 本轮已落 2 项 + 不采纳清单 + 三条死因硬证据） |
| `oagent` + `hermes_board` 这次实现的设计口径 | [`superpowers/specs/2026-11-04-local-agent-cli-design.md`](superpowers/specs/2026-11-04-local-agent-cli-design.md) | 实现图纸（不属两层） |
| 那张设计是怎么被逐任务落地的 | [`superpowers/plans/2026-11-04-local-agent-cli.md`](superpowers/plans/2026-11-04-local-agent-cli.md) | 实现计划（不属两层） |

## 3. 真源优先级（冲突时的裁定顺序）

裁定链**只写在** [`01-architecture.md`](01-architecture.md) §4（那里还有四条配套规则）；
本目录不复述一遍——同一份清单抄在两处，就保证不了改的时候两边都改到（`HC-10` 的
「双真源」在文档里也是同一个形状）。一句话记忆点：
**能落进机器可判定文件（`policies/`、`schemas/`、`templates/`）的口径，优先级高于任何 md**。

推论两条：

- **记录层永远不能推翻规范层**。记录层写的是"当时观察到什么"，规范层写的是"以后按什么做"。
  二者数字不一致时，以规范层的复算命令实测为准，然后把记录层的错值标注更正（不删原文）。
- **实测压过宣称**。记录层 `08_四项目勘察事实清单_Phase2.md` §0 已经用实测纠正过
  `00_总案`/`02_快照`/`03_日志` 的三处前提；那类纠正一律**就地加 ⚠ 注记 + 指向实测证据**，
  不改写历史正文。

## 4. 更新纪律（这三条约束本目录；机断覆盖程度如实标在每条末尾）

1. **文档里出现的每个数字，旁边必须跟它的复算命令**。做不到就别写数字，写口径。
   反例已立案：`HC-02`（宣称 33 个脚本硬编码，实测 5 个）、`HC-05`（宣称"样板冻结✅"，
   实测 HEAD 不可编译）。
2. **同一事实只允许一个真源**。规则正文只在规范层出现一份；记录层要引用就写链接，
   不复述表格。`gate/AGENT_GATE_RULES.md` 与 `docs/03-gate-rules.md` 曾经各写一份 R1~R11
   并已经漂移，现在前者是指针。
3. **改文档必须同步改模板与示例**。工单口径写在 `templates/`、`examples/`、`schemas/` 里，
   只改散文等于没改（`01-architecture.md` §4）。

**这三条的机断覆盖度并不齐**（逐条如实标在这里，别当成"三条都有机器在跑"——那正是
`06` §5 模式库里「声明了但没人跑」的形状）：第 1 条只对根 `README.md` 的判据基线块有断言
（`test_readme_baselines_match_recomputed_commands`），正文散文里的数字仍靠人审；
第 2 条覆盖最全（`R1~R11` 单源 + 指针、规范层不读现场文件、ADR 与文档索引）；
第 3 条**目前没有对应断言**——相邻能机判的是两件事：文档点名的 `scripts/*` 必须存在
（`test_referenced_scripts_exist_in_this_repo`，钉 `HC-11`）、教训模板指向的用例路径必须存在
（`test_lessons_example_is_self_consistent`，钉 `HC-12`），两者都不校验"口径是否两边都改了"。
本条今天实测到的**反向**缺口记在 `HC-18`：`templates/policies.example.yaml` 与
`07-adoption-guide.md` 第 2 步把 `redlines`/`safety_paths`/`trailers` 写成接入必做项，
而三条已登记战线的 `policies/<id>.yaml` 整段没有这三项（复算命令见 `07` 第 2 步的 ⚠）。
它没有断言不是漏写：补那三段是改路径分级与安全红线 = `human` 级，而"三段必须齐"这条一落地
就会当场把别人的战线判红——红该出现在人补配置的那一刻，不该由文档门禁替人做裁定。
§5 的表是机断侧的完整清单。

## 5. 复算本目录的健康度

```bash
bash scripts/all_gate.sh                               # ALL_GATE_OK（干净克隆即通，承诺以此为准）
python3 -m agentops_hub.evals                          # EVALS_OK total=12 deny=9
python3 -m agentops.evals.run                          # AGENT_EVAL_OK cases=14 deny=10
python3 scripts/legion_check.py                        # LEGION_OK divisions=3 drift=0
python3 scripts/legion_preflight.py                    # PREFLIGHT_OK divisions=3（逐战线 BACKLOG_OK）
```

文档自身的判据**已经进门禁**了，不再靠人肉复算——`tests/test_doc_facts.py`（教训
`HC-11`/`HC-12`/`HC-16`/`HC-17`/`HC-19`/`HC-20` 的钉住用例）逐条机判，`bash scripts/all_gate.sh` 的 pytest 阶段就会跑到。
**条数不写在这里**（写死就会漂，本段自己以前写的「十四条」就是这么过期的），以命令为准：
`python3 -m pytest tests/test_doc_facts.py -q --collect-only | grep -c '::'`。

| 断言 | 钉住的漂移 |
|---|---|
| 所有 markdown 相对链接指向的文件存在 | 文档重构后链接指空 |
| 规范层口径文件（`NOTICE`/`.gitignore`/`README.md`/`docs/NN-*.md`/`gate/AGENT_GATE_RULES.md`）里写的 `scripts/*` 必须存在 | `HC-11`：NOTICE 与 .gitignore 各点名一个从未入库的打包脚本 |
| 记录层引用的**外部**脚本名不得出现在规范层 | 勘察记录里的下游 repo 命令被当成本仓入口 |
| `lessons.example.yaml` 每条 `case`/`evidence_path` 在同一份克隆里存在 | `HC-12`：模板从下游实例拷贝，`case` 指向本仓没有的 `tests/static/` |
| `memory.check --file <模板>` 输出 `LESSONS_OK` | 新环境"教训巡检"逻辑上不可能变绿 |
| 每份 `docs/NN*.md` 都在 `docs/README.md` 索引里、每份 ADR 都在 `docs/adr/README.md` 里 | 孤儿文档（写今天才发现总案与治本C 两份游离在索引外） |
| 入库的 markdown 只有 `docs/` 一个家：根层不得另开 `doc`/`documentation`/`wiki`/`notes` 目录（`examples/**` 的下游样板布局除外） | 根层 `doc/` 一旦成形，两层划分就悄悄变成三处，而上一条索引断言看不见它——`_top_docs()` 只扫 `docs/`。只判入库文件，未跟踪的在制品不判红 |
| `docs/` **整棵树**（`adr/` 除外，它有自家索引）的入库 md 都要在 `docs/README.md` 留名 | `os.listdir` 只看根层，新开的 `docs/superpowers/{plans,specs}/` 子树整体在检查之外——和上一行是同一个失效模式，只是深一层 |
| `R1~R11` 编号连续且正文只在 `03-gate-rules.md` 一份，实现侧只能是指针 | 两份 R1~R11 各自漂移（ADR-0005） |
| README 写的每条判据基线此刻仍可复算 | `HC-02`：宣称 33 个脚本、实测 5 个 |
| 规范层（含本文件与根 `README.md`）里不出现「读动词 + 被 `git check-ignore` 命中的仓库相对路径」这种可复制命令；`cp templates/… projects.yaml` 这类**接线**动作不算违规 | `HC-16`：文档把不入库的本机现场列进真源清单并教人去读它，干净克隆上那条"对账命令"必然落空 |
| 规范层点名的中枢源码路径必须存在：前缀限 `agentops_hub/`、`schemas/`、`templates/`、`policies/`、`scripts/`、`evals/`、`hermes_dispatch/`、`examples/`、`gate/`、`bin/`（**不含** `agentops/` 现场文件、`tests/static/` 下游命名、`NN-*` 占位写法） | `HC-17`：散文点名一个从没存在的落点（`state/runs/<pid>/<卡号>/`）比 `HC-11` 的幽灵脚本更难发现，因为它看着像"框架内部路径" |
| 入库 markdown 里每张表格的每行列数一致（单元内的竖线必须写成 `\|`，代码围栏里的 `\|` 起头行不算表格） | `HC-16` 那行写了个裸 `--collect-only \| grep -c`，于是它的 `状态` 列在渲染后跑到别的列里去——账本"哪条已钉住"这个唯一真源自己错位，而没有任何报错 |
| 规范层承诺的每条**本仓命令**，入口能解析到源码、flag 真被 `argparse`/脚本声明（外部入口 `pytest`/`git` 与下游 `ci/static.sh` 不参与；shell 续行先并成一行再扫；散文里的裸写法如 `plan --check` 按 v2 中枢面**从严核**——同名实现在两套方言里各有一份时取交集，v1 必须写全 `-m agentops.xxx`） | `HC-11` 的同一失效模式落在命令行面上：文档写一条带不存在 flag 的命令，读者照抄后要跑到 argparse 才炸，还会以为是自己接错了 |
| 规范层与 ADR 里每处 `§N` 引用，指向的文件存在且该编号章节还在：只认 `` `NN` §K ``、`` `文件名.md` §K `` 与 `§K1/§K2` 链式写法（简称 `00_总案` 这类解析不到的写法直接判违规）；**记录层不参与**——它引的常是下游项目 `AGENTS.md` 的章节，本仓核不动 | `HC-20`：`00_总案` 并入规范层后，两处 `§1` 仍按简称引用，链接断在标题层而不是文件层——上一条"链接指向的文件存在"看得见路径，看不见锚点 |
| 探测器自检（**条数别抄**，现算 `python3 -m pytest tests/test_doc_facts.py -q --collect-only \| grep -c -e survives -e hollowed -e _flags_`）：命令切片扛得住代码围栏、读现场探测器同时认得反例与接线、索引探测器认得嵌套子树、游离文档探测器认得根层 `doc/` 也认得下游样板布局、路径点名探测器认得占位写法与"现场前缀不进清单"、表格探测器认得转义竖线也认得围栏里的 `\|` 起头图、CLI 探测器认得外部入口与续行、章节锚点探测器认得链式 `§1/§3` 也把简称引用判成不可解析 | 探测器被改坏时上面每条断言都会变成"永远绿"——空跑比没有门禁更坏 |
| 未跟踪的 md 不进应扫清单，也不进索引断言 | 两个 agent 并行写文档时，对方刚落地的草稿会把共享工作区判成假红 |

单独复算这一层：

```bash
python3 -m pytest tests/test_doc_facts.py -q
python3 -m agentops.memory.check --file agentops/memory/lessons.example.yaml   # LESSONS_OK
```

> 上面各步的**当前实测值**就是本目录写作时（2026-11-04）的基线，干净克隆上
> `bash scripts/all_gate.sh` → `ALL_GATE_OK`。数字变了先信命令输出，再回来更正本文——不要反过来。
> 内嵌 YAML 片段**不要**拿 `gate/fileops_gate.sh yaml` 去扫，那个子命令只吃卡库与配置文件。
> 记录层 `docs/NN_中文.md` 描述的是下游项目，故**不参与**「本仓脚本存在性」断言；
> 这个排除是有意的，取根按引用所属 repo 走，别把它当豁免条款滥用。

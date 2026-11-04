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
词表只能跳号）；记录层已用到 `09_`。所以**编号不承载层级信息，前缀 `-` 还是 `_` 才承载**。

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
| 某个设计为什么这样定？ | [`adr/README.md`](adr/README.md) | 决策记录 |
| 现在仗打到哪一步了？ | `02_作战状态快照_Phase1.md` → `04_军团台账.md` → `05_待批卡方案简报.md` | 记录 |
| 这场战役最初是怎么规划的（v2.1 已降级为记录层） | `00_科学管理方案v2_DDD_TDD军团总案.md` | 记录（总纲，规则均已迁至规范层） |
| 三个目标项目的真实现状事实 | `08_四项目勘察事实清单_Phase2.md` | 记录（事实底座） |
| 同类错误会不会再犯？ | `03_自我学习日志.md`（候选轨） | 记录 |
| 军团怎么被 cron 驱动的（实例，非规则原文） | `01_军团调度协议.md` | 记录 |
| 并发改造（治本 C）批不批？ | `09_治本C_lane并发改造卡.md` | 记录（**待批**，结论=暂缓） |

## 3. 真源优先级（冲突时的裁定顺序）

完整推导与配套规则在规范层 [`01-architecture.md`](01-architecture.md) §4；这里只给可执行的一句话：

```
安全红线 > policies/*.yaml + projects.yaml + schemas/ > 项目自身 AGENTS.md
        > 规范层文档（01~07、09-glossary、adr/） > 记录层文档（00_~09_） > 任何会话里的口头约定
```

推论两条：

- **记录层永远不能推翻规范层**。记录层写的是"当时观察到什么"，规范层写的是"以后按什么做"。
  二者数字不一致时，以规范层的复算命令实测为准，然后把记录层的错值标注更正（不删原文）。
- **实测压过宣称**。记录层 `08_四项目勘察事实清单_Phase2.md` §0 已经用实测纠正过
  `00_总案`/`02_快照`/`03_日志` 的三处前提；那类纠正一律**就地加 ⚠ 注记 + 指向实测证据**，
  不改写历史正文。

## 4. 更新纪律（这三条是本目录自己的门禁）

1. **文档里出现的每个数字，旁边必须跟它的复算命令**。做不到就别写数字，写口径。
   反例已立案：`HC-02`（宣称 33 个脚本硬编码，实测 5 个）、`HC-05`（宣称"样板冻结✅"，
   实测 HEAD 不可编译）。
2. **同一事实只允许一个真源**。规则正文只在规范层出现一份；记录层要引用就写链接，
   不复述表格。`gate/AGENT_GATE_RULES.md` 与 `docs/03-gate-rules.md` 曾经各写一份 R1~R11
   并已经漂移，现在前者是指针。
3. **改文档必须同步改模板与示例**。工单口径写在 `templates/`、`examples/`、`schemas/` 里，
   只改散文等于没改（`01-architecture.md` §4）。

## 5. 复算本目录的健康度

```bash
bash scripts/all_gate.sh                               # ALL_GATE_OK（干净克隆即通，承诺以此为准）
python3 -m agentops_hub.evals                          # EVALS_OK total=12 deny=9
python3 -m agentops.evals.run                          # AGENT_EVAL_OK cases=14 deny=10
python3 scripts/legion_check.py                        # LEGION_OK divisions=3 drift=0
python3 scripts/legion_preflight.py                    # PREFLIGHT_OK divisions=3（逐战线 BACKLOG_OK）
```

文档自身的判据**已经进门禁**了，不再靠人肉复算——`tests/test_doc_facts.py`（教训 `HC-11`/`HC-12` 的钉住用例）
十一条断言逐条机判，`bash scripts/all_gate.sh` 的 pytest 阶段就会跑到：

| 断言 | 钉住的漂移 |
|---|---|
| 所有 markdown 相对链接指向的文件存在 | 文档重构后链接指空 |
| 规范层口径文件（`NOTICE`/`.gitignore`/`README.md`/`docs/NN-*.md`/`gate/AGENT_GATE_RULES.md`）里写的 `scripts/*` 必须存在 | `HC-11`：NOTICE 与 .gitignore 各点名一个从未入库的打包脚本 |
| 记录层引用的**外部**脚本名不得出现在规范层 | 勘察记录里的下游 repo 命令被当成本仓入口 |
| `lessons.example.yaml` 每条 `case`/`evidence_path` 在同一份克隆里存在 | `HC-12`：模板从下游实例拷贝，`case` 指向本仓没有的 `tests/static/` |
| `memory.check --file <模板>` 输出 `LESSONS_OK` | 新环境"教训巡检"逻辑上不可能变绿 |
| 每份 `docs/NN*.md` 都在 `docs/README.md` 索引里、每份 ADR 都在 `docs/adr/README.md` 里 | 孤儿文档（写今天才发现总案与治本C 两份游离在索引外） |
| 入库的 markdown 只有 `docs/` 一个家：根层不得另开 `doc`/`documentation`/`wiki`/`notes` 目录（`examples/**` 的下游样板布局除外） | 根层 `doc/` 一旦成形，两层划分就悄悄变成三处，而上一条索引断言看不见它——`_top_docs()` 只扫 `docs/`。只判入库文件，未跟踪的在制品不判红 |
| `R1~R11` 编号连续且正文只在 `03-gate-rules.md` 一份，实现侧只能是指针 | 两份 R1~R11 各自漂移（ADR-0005） |
| README 写的每条判据基线此刻仍可复算 | `HC-02`：宣称 33 个脚本、实测 5 个 |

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

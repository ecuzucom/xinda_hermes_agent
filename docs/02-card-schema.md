# 02 · 任务卡 schema：字段语义与铁律

> 机器真源：[`../schemas/backlog.json`](../schemas/backlog.json)（v2 中枢方言）与
> [`../agentops/schemas/backlog.json`](../agentops/schemas/backlog.json)（v1 战役方言）。
> 本文解释**为什么这么设计**，字段名和枚举值以对应 schema 为准。
> 校验：v2 `python3 -m agentops_hub.plan --file <backlog.yaml> --check`；
> v1 `python3 -m agentops.loop.plan --check`。

## 0. 先选方言：两种 schema 同时在册

写卡之前必须先回答"这张卡进哪个卡库"，因为**两种方言的必填集、ID 正则、
`owner` 是否受枚举约束都不相同**（复算：
`python3 -c "import json;print(len(json.load(open('schemas/backlog.json'))['properties']['tasks']['items']['required']))"`
= 13；同法读 `agentops/schemas/backlog.json` = 12）。

| 维度 | v2 中枢方言 | v1 战役方言 |
|---|---|---|
| schema 文件 | `schemas/backlog.json` | `agentops/schemas/backlog.json` |
| 卡库位置 | `projects/<id>/backlog.yaml` | 各战线仓内 `agentops/loop/backlog.yaml`；框架自身的跨项目卡在入库的 [`../agentops/loop/legion-backlog.yaml`](../agentops/loop/legion-backlog.yaml)（`FC-06`：不写在本机运行现场里，否则换台机器就丢） |
| 必填字段 | **13**（含 `priority`） | **12**（`priority` 可选） |
| `id` 正则 | `^T-[A-Za-z0-9_-]+$` | `^[A-Z]{2,4}-[0-9]{2,3}(\.[0-9])?$` |
| 现网实例 | `T-YIYE-DOC-001`、`T-LC-UNTRACKED-GATE-01` | `AG-17`、`XD-01`、`YY-01.5`、`FC-02` |
| `owner` | 自由字符串（取值见 `04` §1） | **枚举 5 值**：`coordinator`/`architect`/`engineer`/`reviewer`/`documenter` |
| `lane` | 有枚举（`local`/`complex`），事实必填 | **无此字段**（分派由 hermes profile 承担） |
| 文件级必填 | 无 | `version` + `scope` + `tasks` |
| `additionalProperties` | `false` | `false`（两种一致：拼错字段名必被拒） |

四条口径：

1. **ID 前缀不是装饰**。`^[A-Z]{2,4}-` 这条泛化（commit `f92539f`）是为了让多战线台账
   能过同一份 schema——此前硬编码 `^AG-` 单前缀，导致 `XD`/`YY` 台账 100% 过不了
   `plan --check`（教训 `HC-08`）。子卡用 `.N`（`YY-01.5`）。
2. **一份卡库只能用一种方言**，混在一份 YAML 里会让 `--check` 报出无法归因的失败。
3. **v1 卡要升到 v2 中枢跑**时，补齐 `priority` 与 `lane` 再换校验命令；不要指望
   `schemas/backlog.json` 放行 `AG-17` 这种少位数 ID。
4. **文件级也会互斥，不只是卡级**：v2 顶层 `additionalProperties: false` 且只认
   `version/updated/project/tasks`，于是 v1 必填的 `scope` 在 v2 里是**多余属性即拒**。
   实爆形态：`python3 -m agentops_hub.loop --check` 对写着 `scope:` 的战线台账报
   `FAIL <pid> backlog: backlog 契约校验失败 @ <root>: Additional properties are not
   allowed ('scope' was unexpected)`（2026-11-04 本机三条战线台账**全部**命中，
   即中枢体检对项目台账的实际覆盖率为 0/3；教训 `HC-14`）。
   改法是把文件头改成 v2 的 `project: <id>`，不是删字段了事——v1 侧 `scope` 仍是必填。
   「三份台账换文件头 vs 放宽 v2 顶层」是方言裁定，属 `risk=human`，未裁定前不要动
   `schemas/backlog.json`。

下面 §1~§7 以 **v2 方言**为主叙述（字段语义两种方言基本同名），v1 差异只在表里列出。

## 1. 必填字段

`required` 里 **13 个**是 schema 强制的；`lane` 在 schema 层可选，但路由层事实必填
（缺省即 local，批量操作的卡不写 `lane: complex` 会被小模型接走），所以按 **14 个必写字段**对待。

| 字段 | 类型 | 语义 | 为什么强制 |
|---|---|---|---|
| `id` | `^T-[A-Za-z0-9_-]+$` | 卡号，同时是分支名与证据目录名 | 一切对账（worktree / runs / done 判定）都以它为键 |
| `objective` | string ≥8 | 一句话目标 | agent 会照字面执行，含糊的目标产出含糊的 diff |
| `status` | 枚举 6 值 | 状态机位置 | 见 §3 |
| `risk_level` | `auto/confirm/human` | 这次改动的不可逆程度 | 决定机器有没有资格自动合 |
| `owner` | string | 谁对这张卡负责（角色名，见 04） | 没有 owner 的卡等于没人对被驳回负责 |
| `approval` | string | 签字口径 | `human` 级卡此项为空直接校验失败（见 §5） |
| `priority` | 域见 §4.1（两方言不同尺） | 数字越大越急（两侧 `plan.select_next` 都按降序取卡） | 见 §4 的依赖约束；方向由 `test_priority_direction_docs_templates_and_code_agree` 钉住，**域**由 §4.1 的表与 `test_priority_domain_table_matches_both_dialect_schemas` 钉住 |
| `depends_on` | array | 前置卡 id | 前置未 done 就不许开工；引用不存在的 id 报错；成环报错 |
| `inputs` | array ≥1 | 开工前要读的东西（只读） | 缺这条 agent 会自己去满仓库翻，容易碰到凭据 |
| `constraints` | array ≥1 | 禁止事项 + 只能做的事 | 白名单动作枚举（见 03-R3），不写"别乱改" |
| `acceptance` | array ≥1 | 门禁判 PASS 的口径 | 没有它，"自称完成"无法反驳 |
| `evidence` | array ≥1 | 产出物路径（必须可复算） | 见 §6 铁律 |
| `allowed_paths` | array ≥1 | 允许改动的 glob | 越出即 `denied`，且不会污染主工作区 |
| `lane` | `local/complex` | 派发档位 | 事实必填，见 §2 |

可选字段：`version` / `updated` / `project`（文件级）、`skill`、`origin`、`script`、`note`。
`additionalProperties: false` —— 拼错字段名会被拒，不会静默忽略（这是刻意的：
`allowed_path` 少一个 s 就等于没有边界）。

## 2. `lane`：路由含义

| lane | 走哪条命令 | 适用 | 失败口径 |
|---|---|---|---|
| `local`（缺省） | `projects.yaml` 的 `agent_cmd` | 单文件/双文件小改、只读分析 + 单文档产出、机械 git 分类 | agent 非零退出即 `error` |
| `complex` | `complex_agent_cmd`（外派高能力档，cwd 落隔离 worktree） | **>50 文件的批量操作**、跨模块迁移、大范围重构 | 项目未配 `complex_agent_cmd` → **直接 `error` 拒跑** |

关键设计：**复杂卡绝不静默退回本地档**。本地小模型承接批量文件操作的既往结果是
删掉数百个源文件并自创一个重构模块，所以"降级"比"拒跑"危险得多。
日志头写 `# lane:`、runs 台账 note 写 `lane=complex`，复盘时能查出是哪个档干的。

## 3. `status`：状态机

```
backlog → planned → in_progress → review → done
   ╲          ╲          ╲            ╲
     ╲          ╲          ╲            ╲ → in_progress（评审要求返工）
     ▼          ▼          ▼
   blocked ◄──────────────────（任意态可达，必须带 note 写清解除条件）
   blocked → backlog（唯一出口，回到待办重新排队）
   done → ∅（终态，不许回退；错了就开新卡并在 note 引用旧卡）
```

- 选卡只看 `backlog`/`planned`；`select_next(max_risk="confirm")` 永不选 `human` 卡
  （机器没有签字资格，选了也只会白烧一轮推理）。
- 改状态是**行级替换**（只改那一行 `status:`），整份重写会丢掉 backlog.yaml 的注释，
  而注释里写着这张卡的边界为什么这样划。

## 4. `priority` 与 `depends_on` 的相容约束

约定：**前置卡必须比后卡更急**，即 `priority(dep) > priority(卡)`（数字越大越急）。
`plan.select_next` 的排序是「风险升序 → 优先级降序 → id」，两侧实现同键（v1
`agentops/loop/plan.py`、v2 `agentops_hub/plan.py` 都是 `-int(priority)`）；
如果不满足该约束，会出现"前置还没做完但排在后面"的假象，排查代价高。
首批卡建议直接用 `priority: 9`（地基）、`5`（边界显形）、`1`（补测/沉淀）三档。

方向不是笔误之争，是有过实弹的：本节曾写「越小越急」、v2 模板注释写
「依赖更紧急、数值更小」，而两条链的代码与三条战线的现网台账（100/95/90/85 递减排急迫度）
都是「越大越先取」。裁定取代码与数据为准、改文档与模板 —— 反过来改代码会把已入库
上百张卡的取卡顺序静默反转。三方对齐由
`tests/test_doc_facts.py::test_priority_direction_docs_templates_and_code_agree` 钉住，
任何一头单独回退即判红（框架卡 `FC-12`）。

### 4.1 两个方言各自的优先级域（FR-P1 唯一真源）

方向之外还有**尺子**：两侧 schema 放行的整数区间从来不是同一个域，
§4 那句「越大越急」只说方向、不说量纲。真源就是下表，字段表（§1）与模板注释都指到这里，
不再各自写一遍数字。

| 方言 | schema 文件 | 优先级域 | 现网实测取值 | 派单侧口径 |
|---|---|---|---|---|
| v2 中枢 | `schemas/backlog.json` | `0..9` | 首批卡按 9/5/1 三档 | 直接作为卡面急迫度 |
| v1 战役 | `agentops/schemas/backlog.json` | `0..100` | 20..97（台账按 100/95/90/85 递减排） | 同上，但**不许当成 0..9 读** |
| hermes 看板 | `tasks.priority`（看板库，不是卡库） | `0/1/2` | 全厂四张板只用这三档 | 卡面值先经 `hermes_dispatch.cli.card_priority_tier` 压档再透传 |

三条必须一起成立的推论：

1. **同一数字在两方言不是同一急迫度**。v1 的 5 与 v2 的 5 谁更急没有答案，所以跨方言
   比较优先级是未定义行为；要对比就先按 §2 的升级路径补齐成同一方言。
2. **映射只声明同方言内单调**。`card_priority_tier` 把 0..9 原样看、10..100 去掉末位
   量级（50→5、97→9），再压三档；于是 v1 的 10..39 压出来比 v2 的 5..9 低一档 ——
   这是上面那条域不一致的直接后果，用例把它写成名而不是藏起来。
3. **看板那一侧不是「卡的优先级」，是取卡顺序的 tiebreaker**。卡面写 90 的卡到了看板上
   是 2 档，与 `18` §0 那条「急迫度也是声明」同一形状：观察面必须把声明与看板读数并排
   给出，不一致单列漂移，不许自动仲裁改写。

收拢两侧 schema 的界（比如把 v2 也放到 0..100）会静默改变已入库卡的相对取卡顺序，
属行为变更，落在人类档；本表只把现状钉准，供派单与观察面对账。
机判：`tests/test_doc_facts.py::test_priority_domain_table_matches_both_dialect_schemas`。

## 5. `risk_level` 三档

| 档 | 含义 | 机器行为 | 判据来源 |
|---|---|---|---|
| `auto` | 纯文档、遥测、台账 | 允许自动闭环直接迭代 | `policies.tiers.auto` |
| `confirm` | 会改变行为，但门禁能完整覆盖 | 需要评审结论才合入（自动闭环仍会跑，产物进 review） | `policies.tiers.confirm` |
| `human` | 改错会波及门禁自身 / 运行时安全 / 部署 / 凭据 / 真实数据 | **自动闭环一律 deny**，机器没有人签字资格 | `policies.tiers.human` + `redlines` |

两条硬规定：

1. `risk_level: human` 且 `approval` 为空 → schema 之外的 `plan.validate` 直接报错。
2. 卡面写 `auto` **不等于**产出是 auto。守卫按实际 diff 重判：
   删测试、放宽断言（少函数/少断言/多 skip）、命中内容红线，任一成立即升为 human。

## 6. 铁律：`evidence` 必须可复算

`evidence` 只写路径或可重放命令，**不接受"已完成"式文字**。理由：
一个曾经挂着 `done` 的卡，其证据路径在工作树和所有主干树里都查不到，
实际根本没开工（见 03-R8）。

合规写法与禁止写法：

| ✅ 合规 | ❌ 禁止 |
|---|---|
| `tests/static/test_lesson_xxx.py`（文件存在性可查） | "测试已通过" |
| `gate-results.md`（含原样失败输出） | "门禁绿" |
| `bash ci/static.sh` 的输出行数 ≥ 基线 529（数字可复算） | "大概 500 多" |
| `git log --oneline` 里包含 `agent/<卡号>` 的短 SHA | "已经合了" |

三态记录：**PASS / FAIL / NOT_RUN**。禁止把 NOT_RUN 写成 PASS，禁止"自称通过"；
门禁输出原样落盘，失败的 stderr 要保留（复盘全靠它，见 `extract.py` 的启发式兜底）。

## 7. `script`：dry-run 假执行器

```yaml
script:
  - op: write
    path: doc/ARCHITECTURE.md
    content: |
      # 占位（真执行时由 agent 填充）
  - op: delete
    path: doc/old.md
```

`--dry-run` 时编排器**不 spawn 任何 agent**，只按 `script` 在 worktree 里重放这些操作，
然后照样跑门禁与守卫。它证明的是"闭环与边界判定成立"，不是"改动做完了"。
因此：**只有带 `script` 的卡能被 dry-run 选中**；真执行时该字段被忽略。
runs 台账里这条记录会带 `dry_run: true`，且永不回流为教训候选（防止演练自喂闭环）。

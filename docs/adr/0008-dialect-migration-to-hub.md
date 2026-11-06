# 0008 · 卡库方言迁 v2：换台账，不放宽中枢契约

- 状态：Accepted（2026-11-06 人类裁定「授权 FC-07 方言裁定为 hub 方言迁移」）
- 日期：2026-11-06
- 实现：`FC-07.1`/`FC-07.2`/`FC-07.3`（三条战线台账逐条迁 v2）；
  报错归因提示已先行落地在 `agentops_hub/plan.py::_dialect_hint`
- 相关：`0001-dual-license-v1-v2.md`（双许可 = 双方言的历史来源）、
  `0005-doc-layering-single-source-for-rules.md`（真源分层）、教训 `HC-14`

## 背景

两套卡库方言在文件级互斥，而不是字段级兼容：

| 维度 | v1 战役档（`agentops/schemas/backlog.json`） | v2 中枢档（`schemas/backlog.json`） |
|---|---|---|
| 顶层根键 | 必填 `scope` | 只有 `version/updated/project/tasks`，`additionalProperties: false` |
| 卡 ID | `^[A-Z]{2,4}-[0-9]{2,3}(\.[0-9])?$` | `^T-[A-Za-z0-9_-]+$` |
| 必填数 | 12 | 13（多 `priority` 0..9 与 `lane`） |
| `priority` 值域 | 0..100 | 0..9 |

后果实测（2026-11-05 复算，`python3 -m agentops_hub.loop --check`）：把三条战线的台账
（`AG-*`/`XD-*`/`YY-*` 那些，根键是 `scope`）喂给 v2 中枢校验，**在顶层就被拒**，
报 `('scope' was unexpected)` —— 中枢对**项目侧台账的覆盖率是 0/3**。
也就是说：正在运行的控制系统对它声称管辖的三份台账一个字都读不到，
而这条缺口在 `--check` 里只表现为三行同文 FAIL，很容易被读成"项目没配好"。

## 决策

**迁台账，不放宽契约**：三条战线的项目内卡库逐条换成 v2 形态——

1. 根键 `scope: <范围串>` → `project: <战线 id>`（与 `projects.yaml` 的登记 id 对齐）；
2. 卡 ID `AG-/XD-/YY-*` → `T-*` 前缀；
3. 补齐 v2 多出的必填：`priority`（0..9）与 `lane`（`local`/`complex`）；
4. 旧号**不删除**，写进被迁移那张卡的 `constraints` 里作为 alias，保持可回溯。

三条不许动的红线（本 ADR 的约束半边，缺一即判该次迁移无效）：

- **不放宽** `schemas/backlog.json` 的顶层 `additionalProperties: false`；
- **不动** v1 侧（`agentops/schemas/backlog.json` 的 `scope` 仍必填）——v1 战役档继续存在且继续可校验，
  本 ADR 只裁「项目内台账住哪个方言」，不裁「v1 该消失」；
- **不因迁移而调低**任何 guard 档位或 human 阈值（迁的是载体口径，不是权限）。

## 放弃的方案与代价（写给半年后会重新提的人）

| 放弃项 | 为什么放弃 | 代价如果不放弃 |
|---|---|---|
| A. 放宽 v2 顶层、让它也接受 `scope` | 中枢契约出现两套根键 = 「两边都对」= 没人对；`scope` 的语义是**跨项目卡库的范围标签**，与 v2 `project`（单一管辖对象）不同源，压在同一层会让 `select_next` 的风险档判定产生歧义 | 契约不再可判定，后续每张卡都要先问「这次该按哪套根键写」 |
| B. 双 loader 各读各方言（自动探测） | 探测是**隐式**方言选择，出错时静默（`HC-22` 同族：断言看起来在跑，实际跑在另一套东西上） | 覆盖率仍是 0/3 的变体——读得到但按错口径判，且没人能复算它按哪套判的 |
| C. 删掉三份台账、按 v2 重建 | 历史卡的 done 对账（R8/`0004`）与 lessons 的 `case:` 锚点全断 | 已收口的卡变成无主文本，`DONE_NO_EVIDENCE` 全线亮起 |

**迁移的真实代价（本 ADR 认下来的一条）**：旧 ID 在外部引用面（看板 task、commit message、
`lessons.yaml` 的 `case:` 字段）里会与新号失配。缓解措施是第 4 条的 alias 约定 ——
它让「按旧号 grep 到新卡」成为可能，但**不**保证任何工具能自动解析旧号，人工检索仍需带 alias 查。

## 执行边界

- 逐战线一张卡、一次一个写者：迁移是纯机械写，但写的是**卡库本身**，
  中枢 timer 或某条战线 tick 在跑时禁止动（双写会把台账写半截；`FC-11` 的跨链锁落地前靠停表保证）。
- 每战线迁完必须留两个读数：迁前 `python3 -m agentops.loop.plan --file <台账> --check` 绿（v1 口径），
  迁后 `PYTHONPATH=. python3 -m agentops_hub.plan --file <台账> --check` 绿（v2 口径）；两读数进卡 evidence。
- `enabled:false→true` 不属本 ADR 的效果范围：方言迁完不等于开工，
  开启仍要过 `docs/11` §2.1 的 Q1–Q7 与 `FC-11`/`FC-09`（人类提交）。

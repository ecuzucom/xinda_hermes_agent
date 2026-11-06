# 决策记录（ADR）

> 格式：`NNNN-短标题.md`，状态为 `Proposed / Accepted / Superseded by NNNN`。
> 只记**为什么这样定 + 代价**，不记实现步骤（实现步骤在规范层 `NN-kebab.md` 与卡库里，
> 层级判据见 [`../README.md`](../README.md) §1）。
> 翻案必须新开一条 ADR 并写 `Supersedes`，不许就地改老 ADR 的结论。

编号从 `0001` 起，与三个目标项目自己的 ADR 序列**互不占用**
（例如 xinda_zy 的 `ADR-0001 双套领域模型收敛总纲` 在那一侧仓的 `docs/adr/`，
本表 `0001` 讲的是本仓许可，两者同号不同义——引用时务必带上仓名）。

| # | 标题 | 状态 | 日期 |
|---|---|---|---|
| [0001](0001-dual-license-v1-v2.md) | v1 历史快照保留 MIT、新工程用 Apache-2.0 | Accepted | 2026-11 |
| [0002](0002-card-id-generalization.md) | 卡 ID schema 从 `^AG-` 泛化为 `^[A-Z]{2,4}-…` | Accepted | 2026-11-04 |
| [0003](0003-complex-lane-refuses-instead-of-degrading.md) | `lane: complex` 缺通道时拒跑，不静默降级本地档 | Accepted | 2026-11-02 |
| [0004](0004-done-reconciliation-over-all-mainlines.md) | done 对账覆盖全部在册主干 + `DONE_NO_EVIDENCE` 阻断 | Accepted | 2026-11-02 |
| [0005](0005-doc-layering-single-source-for-rules.md) | 文档分规范层/记录层，R1~R11 收口为单一真源 | Accepted | 2026-11-04 |
| [0006](0006-doc-facts-in-gate.md) | 文档事实对账做成 pytest 用例进 all_gate，不写"请手动跑" | Accepted | 2026-11-04 |
| [0007](0007-runtime-state-example-fallback.md) | 运行现场不入库，加载器统一回退同目录模板 | Accepted | 2026-11-04 |
| [0008](0008-dialect-migration-to-hub.md) | 卡库方言迁 v2：换台账，不放宽中枢契约 | Accepted | 2026-11-06 |

## 什么该写成 ADR

- 会被后来者问"为什么不干脆……"的决定（许可、schema 契约、拒跑策略、对账口径）。
- **放弃过某个方案**的决定：被放弃方案的名字与代价要写清楚，否则半年后会有人重新提。
- 涉及门禁自身、风险分级、真源归属的决定——这三类一旦改动，影响以后所有卡的判据。

一次普通的字段改名、一条措辞优化，不值得开 ADR；它们留在卡的历史里就够了。

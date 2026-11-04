# Agent 派单与合入门禁规则 —— 实现侧指针

> **规则真源已迁走。** R1~R11 的正文、事故依据与判据口径只在
> [`../docs/03-gate-rules.md`](../docs/03-gate-rules.md) 维护。本目录只留与脚本实现绑定的口径。
> 曾与 docs/03 各写一份 R1~R11 并已经漂移（本文件 R11 逐个点名 `~/.codex/config.toml`、
> `~/.hermes/config.yaml`、`~/.openclaw/openclaw.json`，docs/03 已通用化为 `~/<cli>/…`；
> 本文件 R8/R9 还写着只存在于某个被指挥项目里的 `analysis/check_*.py` 路径）。
> 两份各修一半，最后谁也不知道该信谁——所以收掉一份。

## 本目录里有什么

| 文件 | 是什么 | 怎么调 |
|---|---|---|
| `fileops_gate.sh` | R2/R4/R5 的可执行门禁（对账、tracked 前置、YAML 解析） | 见下 |
| `../docs/03-gate-rules.md` | R1~R11 唯一真源 | 读它 |
| `../agentops_hub/guard.py` | v2 守卫：路径分级 + 内容红线 + trailer 判定 | 由 `executor.py` 调用 |
| `../agentops/guard/guard.py` | v1 战役方言的同职责守卫 | 由 tick 脚本调用 |

## `fileops_gate.sh` 三个子命令

```bash
gate/fileops_gate.sh reconcile <worktree> <dest_dir>   # R2：D 清单与目标目录 comm 差集为 0，且无非根层删除
gate/fileops_gate.sh tracked   <repo> <file...>        # R4：目标文件不在 HEAD → 该卡不许走 worktree 隔离
gate/fileops_gate.sh yaml      <file...>               # R5：配置类 YAML 产出必过 safe_load_all
```

三条实现约束（散文里最容易丢、必须在脚本侧留档的东西）：

1. **`reconcile` 的失败动作是整单拒收 + `git checkout -- .` 回退**，不做部分放行；
   它比对的是"搬齐"而不是"删干净"——R2 那次事故正是只看了后者。
2. **`tracked` 必须在目标仓当前所在的 worktree 内判定**。同一个 `.git` 下有多个兄弟
   worktree 时，跨 worktree 推断文件状态会假阳/假阴（勘察记录：`inspect_robot_ws`
   单仓 15 个 worktree 共用一个 `.git`）。
3. **`yaml` 子命令用 `safe_load_all`**。多文档文件用 `safe_load` 会静默只取第一段，
   后面的文档根本不参与校验。

## 教训卡编号（历史锚点；每条的「事故」正文见 docs/03 对应规则行）

`T-LC-FILEOPS-ESCALATE-01`（R1 批量外派）、`T-LC-UNTRACKED-GATE-01`（R4）、
`T-LC-YOLO-HEADLESS-BLOCK-01`（R7 无头写模式被安全分类器拦）、
`T-LC-DONE-VS-MERGED-01`（R8）、`T-LC-PREMISE-RERUN-01` / `T-LC-PATH-SCOPE-01`（R9）、
`T-LC-ORCHESTRATOR-CLAIM-01`（R9 并发认领同卡）。

> 文中提到的 `check_*.py` / `check_card_*.sh` 一类脚本由**被指挥的项目仓**提供
> （hub 不复制仓内工具），本目录只固化口径与上面三个子命令。
> R7 的 CLI 适用性结论是实测口径、季度重排（见 docs/06 §4），规则文本在 docs/03。

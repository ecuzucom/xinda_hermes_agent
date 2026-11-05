# 示例项目 `robot-belt`（虚构）

> **这是一个虚构项目**：一条仓储分拣传送带上的分拣机器人。仓库、模块、事故全部为示例目的编造，
> 与任何真实业务、真实主机、真实凭据无关。它的唯一用途是让人**照着抄一遍完整链路**。
>
> 想从零接入自己的项目请看 [`../new-project/`](../new-project/) 与
> [`../../docs/07-adoption-guide.md`](../../docs/07-adoption-guide.md)；
> 本目录比那边多两样东西：**跑过门禁的仓库夹具**与**已晋升的经验库条目**。

## 这个虚构项目长什么样

| 维度 | 设定 |
|---|---|
| 代码 | Python，4 个包：`domain`（纯核）/ `hardware`（阈值与驱动适配）/ `control`（规划）/ `tests` |
| 门禁 | `gate/gates.sh`：`compileall` + `pytest` + `layering`（分层静态契约）+ `gate-integrity`（门禁脚本自己不许写跳过） |
| 危险面 | 速度上限常量、急停联锁、实机台架脚本、部署编排 |
| 病根 | `control` 里三处直接 import `hardware` 拿阈值（双写），`domain` 曾经被 `hardware` 反向依赖 |

## 目录

```
examples/robot-belt/
├── README.md                  ← 本文件
├── backlog.yaml               ← 5 张卡：risk_level 三档(auto/confirm/human)与 lane 两档都有实例
├── lessons.yaml               ← 2 条已晋升经验（被用例钉住 + 带复核期限）
├── gate/
│   ├── policies.yaml          ← 三档分级 + 内容红线 + safety_paths + trailers
│   └── gates.sh               ← 门禁脚本（无人值守可复算，退出码即结论）
└── repo/                      ← 最小可跑夹具：装进一个临时 git 仓就能演练
    ├── doc/architecture.md
    ├── src/belt/{domain,hardware,control}/…
    ├── tests/{static,unit}/…
    └── data/logs/agent_runs.jsonl
```

上面那行「三档都有实例」的复算口径：以目录为当前路径跑
`python3 -c "import yaml;print(sorted({(t['risk_level'],t['lane']) for t in yaml.safe_load(open('backlog.yaml'))['tasks']}))"`，
得到 4 个组合 `(auto,local)`/`(confirm,complex)`/`(confirm,local)`/`(human,local)`（按打印顺序）。
**不是六格全覆盖**：`(auto,complex)` 与 `(human,complex)` 夹具里没有实例——别拿这份样例反推
「复杂档也能挂 auto」（R1 的整条理由见 [`../../docs/03-gate-rules.md`](../../docs/03-gate-rules.md)）。

## 五分钟演练（不碰任何真实仓库）

```bash
cd <HUB>
python3 scripts/demo_bootstrap.py            # 把 repo/ 复制到 .demo/robot-belt，git init + 基线提交
python3 -m agentops_hub.loop --check         # 体检：登记/仓库/卡库/经验库/评测集
python3 -m agentops_hub.loop --project robot-belt --dry-run --no-llm --max-cards 1
```

`--dry-run` 只会选中带 `script` 字段的卡（本例是 `T-BELT-GATE-001`），在**独立 worktree**
里按 `write/delete` 序列重放，然后照样跑门禁与守卫；结论只说明"闭环成立"，
它不会合并、不会推进卡状态，主分支一个字节不动。看到：

```
{"project": "robot-belt", "cards": [{"task": "T-BELT-GATE-001", "status": "ok(dry-run)", ...}]}
```

即演练成功。想验证守卫真的会挡人，跑：

```bash
python3 scripts/demo_bootstrap.py --tamper     # 在夹具里造一个"删测试 + 抬阈值"的 diff
python3 -m agentops_hub.guard --repo .demo/robot-belt --policy policies/robot-belt.yaml \
        --staged --json | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['verdict'], d['tier'])"
```

期望输出 `deny human`。演练完清理：`python3 scripts/demo_bootstrap.py --clean`。

> ⚠ **如果你的 `projects.yaml` 已经存在且不是本脚本写的**（你按
> [`../../docs/07-adoption-guide.md`](../../docs/07-adoption-guide.md) 接过真实项目），
> 第一步会打一行 `SKIP projects.yaml 已存在且不是你从本脚本拿到的接线` 并**不登记 robot-belt**
> ——`projects.yaml` 是 gitignore 的本机接线现场（口径见
> [`../../docs/adr/0007-runtime-state-example-fallback.md`](../../docs/adr/0007-runtime-state-example-fallback.md)），
> 脚本不许覆盖它。于是第三步实测打印 `SKIP robot-belt: 未登记或已停用`，**这不是夹具坏了**。
> 两条干净出路：把脚本打印那段手工并进自己的 `projects.yaml`（真实战线与演练项目可以并存），
> 或者先 `cp projects.yaml /tmp/projects.bak.yaml` 再 `--force`，演练完
> `python3 scripts/demo_bootstrap.py --clean` 然后 **把备份 `mv` 回来**——`--clean` 是
> `REMOVED … projects.yaml`，它把现场整个删掉而不是还原，所以这一步不能省。
> 别用 `--force` 且不备份：那会盖掉你带绝对路径的接线，而它不在 git 里，**没有历史可恢复**。

## 读这份样例时该注意的三处刻意设计

1. `backlog.yaml` 里 `T-BELT-ARCH-001` 的 `acceptance` 明确写了"首版产出是违规清单，
   不是绿灯"——这是 ArchUnit-First 的 RED 卡（docs/05 §1）。
2. `T-BELT-MOVE-001` 标了 `lane: complex` 且 `constraints` 里写死"未配复杂档命令就让它拒跑"，
   这是 R1 的落地形态。
3. `gate/policies.yaml` 把 `ci/**`、`gate/**`、`.pre-commit-config.yaml` 全放在 `human` 档：
   **被迭代者不许改自己的约束**。

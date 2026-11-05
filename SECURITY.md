# Security

本框架的目标是**让 agent 长期接管研发而不越界**，所以它有真实的安全语义，
不是装饰性的免责声明。这一页说清楚：边界在哪里、发现问题的报告方式、
以及**不承诺**什么。

## 1. 报告漏洞

- 优先走仓库的私有安全通告渠道；拿不到就开普通 issue，但**只写现象与复现命令，不写任何真值**。
- 响应窗口：工作日 3 个工作日内给出 triage 结论；无 SLA，本项目没有商业支持合同。
- **凭据/密钥绝不进 issue、聊天、提交或 PR**。需要指代时只写变量名
  （如 `FEISHU_APP_SECRET`）或文件路径，绝不粘贴值。这条与贡献者的本机纪律同源：
  值一旦进了对话历史，轮换也擦不掉它。
- 报告里请带上 `bash scripts/all_gate.sh` 的原样输出与复算命令——
  本仓的口径是「实测压过宣称」，没有复算命令的描述不作为定级依据。

## 2. 三条不可协商的边界

这三条在代码里，不是文档里：

| 边界 | 落点 | 复算 |
|---|---|---|
| 未登记的项目一律拒绝迭代（不把整个工作根大仓卷进来） | `agentops_hub/config.py` 的边界声明，`assert_repo()` | `PYTHONPATH=. python3 -m agentops_hub.loop --check` |
| 主工作区脏 ⇒ 自动闭环拒绝开工（先由人工提交或暂存） | `agentops_hub/executor.py::_tracked_clean` 分支，返回 `error` 而非继续 | 见 `tests/` 内对应拒绝用例 |
| `risk_level: human` 的 diff 在自动闭环里一律 denied | 守卫评测集的 must-deny 用例 + profile ACL | `python3 -m agentops.evals.run` → `AGENT_EVAL_OK cases=14 deny=10` |

## 3. 明确不承诺的部分

- **`guard/` 与 `evals/` 是纵深防御，不是沙箱。** 它们收窄 agent 的能力面，
  不提供进程隔离、不提供文件系统强隔离、不抵御蓄意绕过。
  真正要收窄能力面请用 profile ACL：`hermes_dispatch/profiles/`
  （`engineer` / `reviewer` / `readonly` 三档）。
  当前缺口如实写明：这三档只覆盖 owner 枚举 5 个值中的 3 个，
  缺口清单见 [`docs/04-legion-roles.md`](docs/04-legion-roles.md) §1.1。
- **不承诺上游依赖的安全**。本仓运行期只用 Python 标准库；
  `agentops/` v1 是无第三方依赖的历史快照（[`docs/adr/0001-dual-license-v1-v2.md`](docs/adr/0001-dual-license-v1-v2.md)）。
- **不代替被迭代项目自己的安全机制。** 下游项目里的联锁、阈值、
  急停判据由该项目自己维护，本框架只负责「越界即红」和把证据留在盘上，
  不在框架侧复制或重设那些阈值——那会让真源跑到错误的层里去。

## 4. 受支持版本

| 版本 | 状态 | 说明 |
|---|---|---|
| `0.1.0`（`pyproject.toml` 的 `version`） | 唯一发布线 | 无 LTS；安全修复随 `main` 发布，不 backport |

如实说明：目前没有独立的安全发布通道，也没有私有镜像。若某次修复涉及
本仓守卫规则本身，它按 [`CONTRIBUTING.md`](CONTRIBUTING.md) §4 走 human 档评审，
不适用「先发再补评审」。

## 5. 相关真源

- 门禁规则 R1~R11 原文：[`docs/03-gate-rules.md`](docs/03-gate-rules.md)（唯一真源）
- 任务卡的写边界语义：[`docs/02-card-schema.md`](docs/02-card-schema.md)
- 脱敏与发布口径：[`docs/11_开源就绪_Phase3.md`](docs/11_开源就绪_Phase3.md) §1、§5

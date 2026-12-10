# 施工单 T-GROK-AB-002

> 来源：`projects/grok-migration/backlog.yaml` · 风险等级：`confirm` · 动手前先回报计划，等人确认。
> 这份施工单是任务卡的投影，字段一字未改。**卡与施工单冲突时，以卡为准。**

## 任务

同批三张等价卡在 qwen 与 Grok 上各跑一次，量化协议类失败率与成本差

## 先看什么（只读输入）

- agentops/runs/（001 已产出的取证目录）
- PYTHONPATH=. python3 -m hermes_board kpi 的当前读数

## 硬边界

- 两组的卡必须等价（同 objective / 同 allowed_paths / 同 acceptance），否则数据不可比
- 只记录四项：协议类失败次数、allowed_paths 拦截命中数、单卡墙钟时间、token 成本
- 结论不成立就写进教训库并结案，不为了"支持新模型"重开

**可写路径**（除这些之外一律不许写，越界即作废）：

- agentops/runs/
- agentops/memory/

## 完成判据（逐条给证据，不许自述「已完成」）

- 六次运行（3 卡 × 2 后端）的读数全部落盘，缺一次即未完成
- 给出一句话结论：协议类失败率是升、是降、还是无差别
- 结论与四项原始读数一起写进 agentops/memory/lessons.example.yaml 的同构条目（候选态）

## 回报格式（缺一项按未完成处理）

```
CARD: T-GROK-AB-002
STATUS: done | blocked
EVIDENCE:
- <判据原文> → <证据路径或命令输出摘要>
CHANGED:
- <改动的文件，逐行列全路径>
BLOCKED_REASON: <仅 blocked 时填，写清卡在哪一步、缺什么>
```

回报里不要贴凭据、内网地址或与判据无关的日志；证据要能被别人照着复算。

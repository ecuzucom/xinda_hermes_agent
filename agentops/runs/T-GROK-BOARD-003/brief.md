# 施工单 T-GROK-BOARD-003

> 来源：`projects/grok-migration/backlog.yaml` · 风险等级：`confirm` · 动手前先回报计划，等人确认。
> 这份施工单是任务卡的投影，字段一字未改。**卡与施工单冲突时，以卡为准。**

## 任务

新增 hermes_board 的 Grok Build 适配器，把会话归一成 Event/SessionDoc

## 先看什么（只读输入）

- hermes_board/adapters/base.py（Event / SessionDoc / tool_kind 契约）
- PYTHONPATH=. python3 -m hermes_board sources 的盘点输出

## 硬边界

- 只新增 adapters/grok.py 与登记项，派生层（states / errors / kpi）不得改动
- 解析器只读，不创建/改写/删除源文件；符号链接逃逸一律拒绝
- 没有真实样本前不写假样本冒充实测

**可写路径**（除这些之外一律不许写，越界即作废）：

- hermes_board/adapters/
- hermes_board/sources.py
- tests/

## 完成判据（逐条给证据，不许自述「已完成」）

- 新 adapter 的用例与既有五类源同构（allow/deny 两类都要有）
- PYTHONPATH=. python3 -m hermes_board ingest --cli grok 在真实目录上跑通且不吞异常
- bash scripts/all_gate.sh 仍输出 ALL_GATE_OK

## 回报格式（缺一项按未完成处理）

```
CARD: T-GROK-BOARD-003
STATUS: done | blocked
EVIDENCE:
- <判据原文> → <证据路径或命令输出摘要>
CHANGED:
- <改动的文件，逐行列全路径>
BLOCKED_REASON: <仅 blocked 时填，写清卡在哪一步、缺什么>
```

回报里不要贴凭据、内网地址或与判据无关的日志；证据要能被别人照着复算。

# 施工单 T-GROK-MODEL-001

> 来源：`projects/grok-migration/backlog.yaml` · 风险等级：`human` · 只出报告与分析，不许改动被写路径。
> 这份施工单是任务卡的投影，字段一字未改。**卡与施工单冲突时，以卡为准。**

## 任务

用一张 human 级卡跑通 Grok 后端，确认产物落盘且状态与运行事实一致

## 先看什么（只读输入）

- scripts/hermes_config.example.yaml（model 段：provider / base_url / context_length）
- docs/14-task-dispatch-and-execution-view.md（status / verify 的读数口径）

## 硬边界

- 只改本机 ~/.hermes/config.yaml，不改仓内任何文件；凭据零入库
- 仅出报告，不动业务代码；risk_level 保持 human
- base_url 与 api_key 只从环境注入，禁止写进任何提交

**可写路径**（除这些之外一律不许写，越界即作废）：

- agentops/runs/

## 完成判据（逐条给证据，不许自述「已完成」）

- python3 -m hermes_dispatch status --board <slug> --card <task_id> 能读到运行中的卡
- python3 scripts/verify_card_execution.py --board <slug> 退出码 0（无漂移）
- 产物落在 agentops/runs/<CARD>/ 下且可复算

## 回报格式（缺一项按未完成处理）

```
CARD: T-GROK-MODEL-001
STATUS: done | blocked
EVIDENCE:
- <判据原文> → <证据路径或命令输出摘要>
CHANGED:
- <改动的文件，逐行列全路径>
BLOCKED_REASON: <仅 blocked 时填，写清卡在哪一步、缺什么>
```

回报里不要贴凭据、内网地址或与判据无关的日志；证据要能被别人照着复算。

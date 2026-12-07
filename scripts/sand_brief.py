#!/usr/bin/env python3
"""任务卡 → 施工单：把卡渲染成一份能贴给「没有 CLI 的执行端」的作业书。

为什么需要这一步（2026-12-07）：
`hermes_dispatch` 能派的执行端都是有命令行的 CLI（hermes / codex / qoder / oagent），
卡通过 `submit` 直接进对方的队列。Grok Bot 这类「自带一台电脑」的 agent 没有可编程入口——
它只能读一段自然语言，然后在**自己的环境**里干活。于是出现一个口径缺口：

  * 人在对话里口述任务 → 边界靠记性，验收靠印象，回头无法对账；
  * 把它当 CLI 硬接 → 就得解析它私有的会话存储，那是反编译别人的客户端，不是集成。

本工具选第三条：**卡是唯一真源，施工单是卡的投影**。同一张卡的 objective /
constraints / allowed_paths / acceptance 一字不改地进施工单，并要求它按固定格式回报
证据路径；回来之后仍然由 `scripts/verify_card_execution.py` 与卡上的 acceptance 判通过，
不靠对话里的自述。这样「换个执行端」不改治理口径——这正是 README 承诺的那条。

只读为本：不写卡库、不调上游、不联网；输出到 stdout（或 --out），由人决定贴给谁。

用法：
    python3 scripts/sand_brief.py --backlog projects/demo/backlog.yaml --card T-DEMO-001
    python3 scripts/sand_brief.py --backlog ... --card ... --out agentops/runs/T-DEMO-001/brief.md
    python3 scripts/sand_brief.py --backlog ... --list          # 只列可用卡
退出码：0 正常 · 2 卡库不存在 · 3 找不到指定卡
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

RISK_HINT = {
    "auto": "可直接动手；越界写入仍会被 guard 拒收。",
    "confirm": "动手前先回报计划，等人确认。",
    "human": "只出报告与分析，不许改动被写路径。",
}


def load_cards(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        raise SystemExit(f"卡库格式不对：{path} 顶层没有 tasks 列表")
    return tasks


def pick(cards: list[dict], cid: str) -> dict:
    for card in cards:
        if card.get("id") == cid:
            return card
    raise SystemExit(3)


def _bullets(items) -> str:
    rows = [f"- {str(x).strip()}" for x in (items or [])]
    return "\n".join(rows) if rows else "- （空）"


def render(card: dict, source: str) -> str:
    cid = card.get("id", "<no-id>")
    risk = str(card.get("risk_level", "confirm"))
    lines = [
        f"# 施工单 {cid}",
        "",
        f"> 来源：`{source}` · 风险等级：`{risk}` · {RISK_HINT.get(risk, RISK_HINT['confirm'])}",
        "> 这份施工单是任务卡的投影，字段一字未改。**卡与施工单冲突时，以卡为准。**",
        "",
        "## 任务",
        "",
        str(card.get("objective", "")).strip(),
        "",
        "## 先看什么（只读输入）",
        "",
        _bullets(card.get("inputs")),
        "",
        "## 硬边界",
        "",
        _bullets(card.get("constraints")),
        "",
        f"**可写路径**（除这些之外一律不许写，越界即作废）：",
        "",
        _bullets(card.get("allowed_paths")),
        "",
        "## 完成判据（逐条给证据，不许自述「已完成」）",
        "",
        _bullets(card.get("acceptance")),
        "",
        "## 回报格式（缺一项按未完成处理）",
        "",
        "```",
        f"CARD: {cid}",
        "STATUS: done | blocked",
        "EVIDENCE:",
        "- <判据原文> → <证据路径或命令输出摘要>",
        "CHANGED:",
        "- <改动的文件，逐行列全路径>",
        "BLOCKED_REASON: <仅 blocked 时填，写清卡在哪一步、缺什么>",
        "```",
        "",
        "回报里不要贴凭据、内网地址或与判据无关的日志；证据要能被别人照着复算。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="把任务卡渲染成给外部执行端的施工单")
    p.add_argument("--backlog", required=True, help="卡库 YAML（v1 或 v2 方言均可）")
    p.add_argument("--card", help="卡 ID，例如 T-GROK-MODEL-001")
    p.add_argument("--out", help="写到文件而不是 stdout")
    p.add_argument("--list", action="store_true", help="只列出卡库里的卡")
    p.add_argument("--check-report", metavar="PATH",
                   help="拿这份回报回来对账：证据不许是施工单的回声（委托 evidence_lint）")
    args = p.parse_args(argv)

    path = Path(args.backlog)
    if not path.is_file():
        print(f"卡库不存在：{path}", file=sys.stderr)
        return 2
    cards = load_cards(path)

    if args.list:
        for card in cards:
            print(f"{card.get('id')}\t{card.get('status', '?')}\t{card.get('risk_level', '?')}")
        return 0
    if not args.card:
        p.error("要么给 --card，要么给 --list")

    text = render(pick(cards, args.card), args.backlog)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"WROTE {out}")
    else:
        sys.stdout.write(text)
    if not args.check_report:
        return 0

    # 回报对账：施工单是刚渲染出来的这份 text，回报来自执行端。
    # 退出码沿用 evidence_lint 的口径（0 通过 / 1 伪证 / 2 无法体检），
    # 不与 sand_brief 自己的 0/2/3 混用：调用方要能分清"施工单出错"和"回报不干净"。
    try:
        from evidence_lint import lint
    except ImportError:  # 直接跑脚本时 scripts/ 不在 sys.path
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from evidence_lint import lint
    try:
        report = Path(args.check_report).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"回报读不到：{exc}", file=sys.stderr)
        return 2
    rc, lines = lint(text, report)
    stream = sys.stdout if rc == 0 else sys.stderr
    for line in lines:
        print(line, file=stream)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
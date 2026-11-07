"""命令行入口：python3 -m hermes_board <subcommand>

子命令（全部只读观察/统计/建议，不执行任何危险操作）：
  sources   数据源只读盘点
  ingest    采集：解析各套 CLI 会话/事件流/任务清单 → 落库（增量）
  analyze   状态收口 + 归因 + 经验提炼（基于已落库数据）
  check-attribution  机判门：每条终态失败行都要有可核对依据（FC-31 裁定 B）
  kpi       终端打印核心指标
  trend     终端打印失败趋势可视化（按天×错误类型）
  report    生成 Markdown/JSON 报告
  export    导出表数据为 CSV
  serve     启动本地只读 Web 看板
  kanban    统筹卡分派与执行进度（读 hermes 看板库，另一套状态机，只读/可监听）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from . import sources as sources_mod
from .errors import MISSING_ATTRIBUTION
from .filters import clean_filters
from .ingest import run_ingest
from .kpi import kpi
from .report import generate, refresh, to_csv
from .store import DEFAULT_DB, connect, init_db
from .util import dumps


def _split_clis(value: str) -> list[str]:
    return [c.strip() for c in value.split(",") if c.strip()]


def _add_filter_args(p) -> None:
    """给子命令挂上与 FILTER_KEYS 同名的筛选参数（连字符写法）。"""
    p.add_argument("--cli", default="")
    p.add_argument("--status", default="")
    p.add_argument("--model", default="")
    p.add_argument("--tool", default="", help="匹配工具名或类别（如 Bash / shell）")
    p.add_argument("--task-type", default="", dest="task_type")
    p.add_argument("--prompt-profile", default="", dest="prompt_profile")
    p.add_argument("--project", default="")
    p.add_argument("--since", default="", help="YYYY-MM-DD（含）")
    p.add_argument("--until", default="", help="YYYY-MM-DD（含当天）")


def _filters_from(args) -> dict:
    return clean_filters({k: getattr(args, k, "") for k in
                          ("cli", "status", "model", "tool", "task_type",
                           "prompt_profile", "project", "since", "until")})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-board",
                                 description="agent CLI 会话与任务执行看板（只读）")
    ap.add_argument("--version", action="version", version=f"hermes_board {__version__}")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="看板 SQLite 路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("sources", help="数据源只读盘点")
    p.add_argument("--cli", default="", help="逗号分隔过滤")
    p = sub.add_parser("ingest", help="采集会话数据入库")
    p.add_argument("--cli", default="", help="逗号分隔，如 codex,hermes")
    p.add_argument("--since-days", type=int, default=0, help="只采最近 N 天修改的源")
    p.add_argument("--force", action="store_true", help="忽略增量指纹全量重采")
    p.add_argument("--full", action="store_true", help="忽略文件数上限")
    p.add_argument("--replace", action="store_true",
                   help="重采前先删掉该源上一轮的派生行（会写库：tasks/events/tool_calls/model_calls），"
                        "用于适配器口径变更之后清掉幽灵任务")
    p.add_argument("--no-analyze", action="store_true", help="采集后不跑归因/经验")
    p = sub.add_parser("analyze", help="归因 + 经验提炼")
    p = sub.add_parser("check-attribution",
                      help="机判门：终态失败行必须带可核对依据；有「连依据都没有」的行即退出码 1")
    p.add_argument("--label", action="store_true",
                   help="先把「status_reason 与 error_type 全空」的行打上 MISSING_ATTRIBUTION"
                        "（只填空、不覆盖已有依据），再检查")
    p = sub.add_parser("kpi", help="打印核心指标")
    _add_filter_args(p)
    p = sub.add_parser("trend", help="打印失败趋势可视化")
    _add_filter_args(p)
    p.add_argument("--days", type=int, default=14, help="统计最近 N 天（默认 14）")
    p = sub.add_parser("report", help="生成报告")
    _add_filter_args(p)
    p.add_argument("--out", default=str(Path(DEFAULT_DB).parent / "reports"))
    p.add_argument("--format", default="md,json", help="逗号分隔 md/json")
    p = sub.add_parser("export", help="导出 CSV 到 stdout")
    p.add_argument("--table", required=True,
                   choices=["sessions", "tasks", "tool_calls", "model_calls",
                            "events", "issues", "lessons", "trend"])
    p.add_argument("--days", type=int, default=14, help="仅 --table trend：统计最近 N 天")
    _add_filter_args(p)
    p = sub.add_parser("serve", help="本地只读 Web 看板")
    p.add_argument("--port", type=int, default=8788)
    p.add_argument("--host", default="127.0.0.1")
    p = sub.add_parser("kanban", help="统筹卡分派与执行进度（读 hermes 看板库，只读）")
    p.add_argument("--board", default="", help="只读这一张看板（slug），缺省全部")
    p.add_argument("--hours", type=float, default=0, help="只看最近 N 小时新建的卡")
    p.add_argument("--stall-minutes", type=int, default=5, dest="stall_minutes",
                   help="运行中卡心跳超过 N 分钟判停滞（默认 5）")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON 而非文本")
    p.add_argument("--watch", type=int, default=0, metavar="SEC",
                   help="按 N 秒轮询，只在进度指纹变化时打印（Ctrl+C 退出）")
    p.add_argument("--full-paths", action="store_true", dest="full_paths",
                   help="工作树读数出全路径（默认只出末段，不外带本机绝对前缀）")

    args = ap.parse_args(argv)

    # serve 是纯只读观察：不建库、不 init_db，缺失库交给 server.serve 如实报错
    if args.cmd == "serve":
        from .server import serve
        serve(args.db, host=args.host, port=args.port)
        return 0

    # kanban 读的是 hermes 看板库（另一套库、另一套状态机），同样不许顺手建中枢库
    if args.cmd == "kanban":
        from . import kanban as kanban_mod
        from .util import dumps as _dumps
        if args.watch:
            kanban_mod.watch(args.watch, lambda text: print(text, flush=True))
            return 0
        snaps = kanban_mod.snapshot_all(now=None, stall_minutes=args.stall_minutes,
                                        hours=args.hours, slug=args.board,
                                        full_paths=args.full_paths)
        print(_dumps(snaps) if args.json else kanban_mod.render(snaps))
        return 0

    conn = connect(args.db)
    init_db(conn)
    rc = 0

    if args.cmd == "sources":
        inv = sources_mod.inventory(_split_clis(args.cli) or None)
        print(dumps(inv))
    elif args.cmd == "ingest":
        stats = run_ingest(conn, clis=_split_clis(args.cli) or None,
                           since_days=args.since_days, force=args.force, full=args.full,
                           replace=args.replace,
                           log=lambda s: print(s, file=sys.stderr))
        if not args.no_analyze:
            stats.update(refresh(conn))
        print(dumps(stats))
    elif args.cmd == "analyze":
        print(dumps(refresh(conn)))
    elif args.cmd == "check-attribution":
        from . import states as states_mod
        if args.label:
            n = states_mod.label_unattributed(conn)
            conn.commit()
            print(f"labelled={n}", file=sys.stderr)
        gaps = states_mod.attribution_gaps(conn)
        print(dumps({
            "failure_rate": kpi(conn)["failure_rate"],
            "unlabelled": gaps["unlabelled"],
            "marked": gaps["marked"],
            "by_cli": gaps["by_cli"],
            "basis_marker": MISSING_ATTRIBUTION,
            "remedy": "重采 python3 -m hermes_board ingest --cli <cli> --full --force "
                      "--replace（FC-29），或按 FC-30 换存储；不许由 agent 代填原因",
        }))
        if gaps["unlabelled"]:
            rc = 1
    elif args.cmd == "kpi":
        print(dumps(kpi(conn, _filters_from(args))))
    elif args.cmd == "trend":
        from .kpi import failure_trend
        from .report import render_trend_chart
        print(render_trend_chart(
            failure_trend(conn, args.days, _filters_from(args))))
    elif args.cmd == "report":
        refresh(conn)
        paths = generate(conn, Path(args.out), tuple(_split_clis(args.format)),
                         filters=_filters_from(args))
        print(dumps([str(p) for p in paths]))
    elif args.cmd == "export":
        if args.table == "trend":
            from .kpi import failure_trend
            from .report import trend_csv
            sys.stdout.write(trend_csv(
                failure_trend(conn, args.days, _filters_from(args))))
        else:
            sys.stdout.write(to_csv(conn, args.table))
    conn.close()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

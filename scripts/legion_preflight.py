"""军团预检：registry 驱动逐战线跑 backlog 契约校验 + 暂存压力读数（2026-11-04 tick 预演固化）。

预演实爆过的问题——三线台账在无人改动期间自行腐化到 100% 过不了 plan --check
（risk_level 野值 / depends_on 塞散文 / 缺 evidence / YAML 裸冒号）。本脚本把
「明晨 tick 会不会第一步就挂」变成开工前一条命令。

用法: python3 scripts/legion_preflight.py [registry.legion.yaml]
WS_ROOT 环境变量（默认 /tools/workspace）展开 <ws> 占位。
退出码: 0 = PREFLIGHT_OK；2 = 有战线红；3 = registry 本身读不了
"""
import os
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agentops.loop import plan  # noqa: E402


def _expand(value, ws):
    return str(value).replace("<ws>", ws).split("（")[0].strip()


def _check_division(div, ws):
    did = div.get("id", "?")
    ledger = _expand(div.get("ledger", ""), ws)
    if not ledger:
        return did, "ledger 字段缺失", None
    if not os.path.exists(ledger):
        return did, f"台账不存在: {ledger}", None
    try:
        plan.load(ledger)
    except (ValueError, OSError) as exc:
        return did, str(exc), ledger
    count = None
    repo = _expand(div.get("repo", ""), ws)
    if repo and os.path.isdir(repo):
        from agentops.checks import staged_load
        try:
            count = staged_load.staged_entries(repo)
        except RuntimeError:
            pass
    return did, "OK", {"ledger": ledger, "staged": count}


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = args[0] if args else os.path.join(ROOT, "registry.legion.yaml")
    ws = os.environ.get("WS_ROOT", "/tools/workspace")
    try:
        data = yaml.safe_load(open(path, encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(f"PREFLIGHT_ENV_ERR: {exc}", file=sys.stderr)
        return 3
    fails = 0
    divisions = (data or {}).get("divisions") or []
    for div in divisions:
        did, msg, info = _check_division(div, ws)
        if msg == "OK":
            extra = f" staged={info['staged']}" if info["staged"] is not None else ""
            print(f"  [{did}] BACKLOG_OK{extra}")
        else:
            fails += 1
            print(f"  [{did}] RED: {msg}", file=sys.stderr)
    if fails:
        print(f"PREFLIGHT_FAIL red={fails}/{len(divisions)}（tick 首跑必挂，先修台账）",
              file=sys.stderr)
        return 2
    print(f"PREFLIGHT_OK divisions={len(divisions)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

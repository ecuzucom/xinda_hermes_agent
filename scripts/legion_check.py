"""军团 division registry 对账（FC-02 acceptance）。

用法: python3 scripts/legion_check.py [registry.legion.yaml]
WS_ROOT 环境变量（默认 /tools/workspace）展开 <ws> 占位。
退出码: 0 = LEGION_OK drift=0；2 = 有 drift；3 = 用法/解析错误
"""
import os
import sys

import yaml

REQUIRED = ("id", "repo", "stack", "ledger", "gate",
            "owner_profile", "risk_policy", "source_of_truth")


def expand(value: str, ws: str) -> str:
    return value.replace("<ws>", ws).split("（")[0].strip()


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = args[0] if args else "registry.legion.yaml"
    ws = os.environ.get("WS_ROOT", "/tools/workspace")
    try:
        data = yaml.safe_load(open(path, encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(f"LEGION_ENV_ERR: {exc}", file=sys.stderr)
        return 3
    drift = []
    divisions = data.get("divisions") or []
    for div in divisions:
        did = div.get("id", "?")
        for field in REQUIRED:
            if not div.get(field):
                drift.append(f"{did}.{field}: 缺失")
        for field in ("repo", "source_of_truth"):
            value = expand(str(div.get(field, "")), ws)
            if value and not os.path.exists(value):
                drift.append(f"{did}.{field}: 路径不存在 {value}")
    if drift:
        print("LEGION_DRIFT " + f"divisions={len(divisions)}")
        print("\n".join(drift))
        return 2
    print(f"LEGION_OK divisions={len(divisions)} drift=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())

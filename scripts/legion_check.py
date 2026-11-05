"""军团 division registry 对账（FC-02 acceptance）。

用法: python3 scripts/legion_check.py [registry.legion.yaml]
WS_ROOT 环境变量（默认 /tools/workspace）展开 <ws> 占位。
projects.yaml（本地接线，真源模板 templates/projects.example.yaml）默认取
registry 同目录那一份，可用 AGENTOPS_PROJECTS 指定；没有就跳过对账。
退出码: 0 = LEGION_OK drift=0；2 = 有 drift；3 = 用法/解析错误
"""
import os
import sys

import yaml

REQUIRED = ("id", "repo", "stack", "ledger", "gate",
            "owner_profile", "risk_policy", "source_of_truth")


def expand(value: str, ws: str) -> str:
    return value.replace("<ws>", ws).split("（")[0].strip()


def _norm(value: str, ws: str) -> str:
    return os.path.normpath(os.path.abspath(expand(str(value or ""), ws)))


def cross_check(registry_data: dict, projects_data: dict,
                ws_root: str = None) -> tuple:
    """registry.legion.yaml（入库战线表）↔ projects.yaml（本地中枢接线）对账。

    为什么要对账
        两张表都写着「这个项目的卡库在哪」。它们一旦分叉，中枢执行的是 A 卡库、
        人读台账引的是 B 卡库，同一个事实就有两个真源（`HC-10` 第 2 条）。
    判据
        启用位（enabled）分叉 = drift，门禁直接红；停用位/未登记 = warn，
        出声但不阻断——projects.yaml 是本机配置，换台机器少接一条战线很正常。
    """
    ws = ws_root or os.environ.get("WS_ROOT", "/tools/workspace")
    projects = {p.get("id"): p for p in (projects_data.get("projects") or [])}
    drift, warns = [], []
    for div in registry_data.get("divisions") or []:
        did = div.get("id", "?")
        proj = projects.get(did)
        if proj is None:
            warns.append(f"{did}: registry 有这条战线，projects.yaml 未登记（未接线）")
            continue
        ledger = _norm(div.get("ledger"), ws)
        registered = _norm(proj.get("backlog"), ws)
        if ledger == registered:
            continue
        line = f"{did}: 卡库双真源——registry={ledger} / projects.yaml={registered}"
        (drift if proj.get("enabled", True) else warns).append(line)
    return drift, warns


def _load_projects(default_dir: str) -> tuple:
    """读 projects.yaml；缺文件返回 None（跳过对账），坏 YAML 由调用方判环境错误。"""
    path = os.environ.get("AGENTOPS_PROJECTS") or os.path.join(default_dir,
                                                               "projects.yaml")
    if not os.path.exists(path):
        return None, path
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh), path


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = args[0] if args else "registry.legion.yaml"
    ws = os.environ.get("WS_ROOT", "/tools/workspace")
    try:
        data = yaml.safe_load(open(path, encoding="utf-8"))
        projects_data, projects_path = _load_projects(
            os.path.dirname(os.path.abspath(path)))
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
    warns = []
    if projects_data:
        drift_, warns = cross_check(data, projects_data, ws_root=ws)
        drift += drift_
    else:
        warns.append(f"未找到 projects.yaml（{projects_path}）：registry↔中枢对账跳过")
    for warning in warns:
        print(f"LEGION_WARN {warning}")
    if drift:
        print("LEGION_DRIFT " + f"divisions={len(divisions)}")
        print("\n".join(drift))
        return 2
    print(f"LEGION_OK divisions={len(divisions)} drift=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())

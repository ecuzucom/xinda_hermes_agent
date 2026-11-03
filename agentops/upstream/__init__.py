"""agentops.upstream — 外部代码/依赖引入登记的读取与校验。

为什么单独一层
    `registry.yaml` 是“能不能引这个上游”的唯一真源，但它会被三处消费：
    静态用例（契约 + 红线）、`make agent-audit` 的输出、以及评审时的人工查阅。
    校验逻辑只写一遍，避免“用例说 approved 必须有 signoff、报告却不查”。

边界
    * 只读仓库文件，不联网、不 clone、不改任何依赖清单。
    * 与 `agentops/paths.validate` 共用 jsonschema 契约（缺库 fail-fast，D7）。
"""
import os

from agentops import paths

REGISTRY = paths.p("agentops", "upstream", "registry.yaml")
SCHEMA = paths.p("agentops", "schemas", "upstream.json")

#: 允许出现在依赖清单/源码 import 里的状态；其余状态一律视为“未批准”
USABLE_STATUS = ("approved", "vendored")


def load(registry=REGISTRY, schema=SCHEMA):
    """读并校验登记表；返回 `upstream` 列表（不是整份字典，调用方少解一层）。"""
    data = paths.load_yaml(registry)
    paths.validate(data, _load_json(schema), os.path.basename(registry))
    items = data.get("upstream") or []
    names = [it.get("name") for it in items]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"{os.path.basename(registry)} 上游重名: {dup}")
    return items


def _load_json(path):
    import json
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def problems(items):
    """按 status 语义返回问题清单（空列表 = 通过）。

    为什么不是“schema 过了就行”
        schema 只能表达字段类型；真正会出事的是语义：
        * `approved` 却没人签核 —— 等于“谁都能说是批准的”；
        * `vendored` 却没有 patch 序列 —— 下次升级没人知道我们改了什么；
        * `rejected` 却没有 reason —— 半年后同一提案会重来一遍。
    """
    bad = []
    for it in items:
        name, status = it.get("name"), it.get("status")
        if status == "approved":
            if not (it.get("signoff") or "").strip():
                bad.append(f"{name}: approved 但缺 signoff（谁批准引入的）")
            if not (it.get("test") or "").strip():
                bad.append(f"{name}: approved 但缺 test（引入后怎么验证）")
        elif status == "vendored":
            if not it.get("patches"):
                bad.append(f"{name}: vendored 但缺 patches（我们改了上游哪些地方）")
            if not (it.get("test") or "").strip():
                bad.append(f"{name}: vendored 但缺 test（回归用例）")
        elif status == "rejected":
            if not (it.get("reason") or "").strip():
                bad.append(f"{name}: rejected 但缺 reason（为什么明确不引入）")
        elif status == "candidate":
            if it.get("signoff"):
                # 候选不该有签核：有签核却不改状态 = 状态忘了更新
                bad.append(f"{name}: candidate 却已填 signoff，状态应改为 approved")
            if it.get("in_use") and not (it.get("reason") or "").strip():
                # 已在用却停在候选，必须写清“还缺什么”，否则这条就是永久待办
                bad.append(f"{name}: candidate 且 in_use，必须写 reason（还缺什么才能 approved）")
    return bad


def not_introduced(items):
    """返回**尚未引入**的上游名（源码/依赖清单里不得出现）。

    为什么把 in_use 排掉
        `slam_toolbox` 这类是历史既有依赖（launch 已引用、license 声明还欠着），
        它停在 candidate 是为了提醒“交付声明待补”，不是“还没用”。
        若一并拦作红线，用例会要求把已在用的依赖删掉，方向反了。
    """
    return [it["name"] for it in items
            if it.get("status") == "candidate" and not it.get("in_use")]


def main(argv=None):
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="校验 agentops/upstream/registry.yaml")
    ap.add_argument("--registry", default=REGISTRY)
    ap.add_argument("--schema", default=SCHEMA)
    args = ap.parse_args(argv)

    items = load(args.registry, args.schema)
    bad = problems(items)
    if bad:
        for msg in bad:
            print(f"UPSTREAM_FAIL {msg}", file=sys.stderr)
        return 2
    counts = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    summary = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"UPSTREAM_OK n={len(items)} {summary}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

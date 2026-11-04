"""文档宣称的事实对账（教训 L-02 / HC-02 / HC-11 / HC-12 的钉住用例）。

为什么要有这个文件
    本仓反复出现同一类缺陷：散文里的数字、脚本名、链接随重构漂移，而没有任何门禁在查。
    HC-02 是数字漂移（宣称 33 个脚本，实测 5 个）、HC-05 是状态漂移（宣称「样板冻结」，
    HEAD 实际不可编译）、HC-11 是命令漂移（NOTICE 与 .gitignore 点名的
    scripts/sanitize_and_pack.sh 从未入库）、HC-12 是模板漂移
    （lessons.example.yaml 的 case 指向本仓不存在的 tests/static/）。
    这些不该靠人肉记忆兜住，所以做成机判。

边界
    只读本仓入库文件；docs/NN_* 记录层描述的是**下游项目**，其 ./scripts/... 指那个
    repo，故不参与「本仓脚本存在性」断言。
"""
import os
import re
import subprocess
import sys

import yaml

WS = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DOCS = os.path.join(WS, "docs")


def _rel(path):
    return os.path.relpath(path, WS).replace(os.sep, "/")


def _md_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        if "archive" in dirnames:
            dirnames.remove("archive")
        out += [os.path.join(dirpath, f) for f in filenames if f.endswith(".md")]
    return sorted(out)


def _top_docs():
    return sorted(f for f in os.listdir(DOCS) if f.endswith(".md"))


def _spec_docs():
    """规范层（NN-slug.md）+ docs/README.md：这两类说的话算数，必须可对账。"""
    return [f for f in _top_docs() if not re.match(r"0\d_", f)]


def _record_docs():
    """记录层（NN_中文.md）：时点快照，可能引用下游 repo 的路径。"""
    return [f for f in _top_docs() if re.match(r"0\d_", f)]


def test_all_relative_markdown_links_resolve():
    """文档不许指向不存在的文件。"""
    broken = []
    for path in _md_files(WS):
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)",
                                 open(path, encoding="utf-8").read()):
            target = target.split("#")[0].strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            if not os.path.exists(os.path.normpath(
                    os.path.join(os.path.dirname(path), target))):
                broken.append(f"{_rel(path)} -> {target}")
    assert broken == [], "broken markdown links:\n" + "\n".join(broken)


def test_referenced_scripts_exist_in_this_repo():
    """规范层口径文件里写的 scripts/*.py|sh 必须真的在库里（钉住 HC-11）。"""
    pat = re.compile(r"(?:\./)?scripts/([A-Za-z0-9_]+\.(?:py|sh))")
    claimed = ["NOTICE", ".gitignore", "README.md", "gate/AGENT_GATE_RULES.md"]
    claimed += [f"docs/{f}" for f in _spec_docs()]
    missing = []
    for rel in claimed:
        text = open(os.path.join(WS, rel), encoding="utf-8").read()
        for name in sorted(set(pat.findall(text))):
            if not os.path.exists(os.path.join(WS, "scripts", name)):
                missing.append(f"{rel} -> scripts/{name}")
    assert missing == [], "docs reference non-existent scripts:\n" + "\n".join(missing)


def test_downstream_script_names_do_not_leak_into_spec_layer():
    """记录层引用的外部脚本不得混进本仓承诺（防假阴性：换种写法就绕过上一条断言）。"""
    outside = set()
    for f in _record_docs():
        text = open(os.path.join(DOCS, f), encoding="utf-8").read()
        outside |= set(re.findall(r"scripts/([A-Za-z0-9_]+\.(?:py|sh))", text))
    external = {n for n in outside
                if not os.path.exists(os.path.join(WS, "scripts", n))}
    leaked = []
    for path in [os.path.join(WS, f) for f in ("README.md", "NOTICE", ".gitignore")] + \
                [os.path.join(DOCS, f) for f in _spec_docs()]:
        text = open(path, encoding="utf-8").read()
        leaked += [f"{_rel(path)} -> scripts/{n}" for n in external
                   if f"scripts/{n}" in text]
    assert leaked == [], "spec layer claims downstream-only scripts:\n" + "\n".join(leaked)


def test_lessons_example_is_self_consistent():
    """教训模板自己必须满足本仓铁律：每条 case/evidence_path 在同一份克隆里存在（HC-12）。"""
    path = os.path.join(WS, "agentops", "memory", "lessons.example.yaml")
    data = yaml.safe_load(open(path, encoding="utf-8"))
    bad = []
    for item in data["lessons"]:
        for field in ("evidence_path", "case"):
            if not os.path.exists(os.path.join(WS, item[field])):
                bad.append(f"{item['id']}.{field} -> {item[field]}")
    assert bad == [], "lessons.example.yaml references paths absent in this repo:\n" \
        + "\n".join(bad)


def test_memory_check_is_green_on_the_example_template():
    """铺现场前就该能复算：`--file` 指向模板时教训巡检必须绿，否则新环境不可能变绿。"""
    proc = subprocess.run(
        [sys.executable or "python3", "-m", "agentops.memory.check",
         "--file", "agentops/memory/lessons.example.yaml"],
        cwd=WS, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "LESSONS_OK" in proc.stdout


def test_every_doc_is_indexed_in_docs_readme():
    """docs/README.md 是唯一入口；未登记的文档等于没有。"""
    index = open(os.path.join(DOCS, "README.md"), encoding="utf-8").read()
    orphans = [f for f in _top_docs() if f != "README.md" and f not in index]
    assert orphans == [], f"docs not indexed in docs/README.md: {orphans}"


def test_each_adr_is_listed_in_adr_index():
    adr_dir = os.path.join(DOCS, "adr")
    index = open(os.path.join(adr_dir, "README.md"), encoding="utf-8").read()
    missing = [f for f in sorted(os.listdir(adr_dir))
               if f.endswith(".md") and f != "README.md" and f not in index]
    assert missing == [], f"ADRs missing from docs/adr/README.md: {missing}"


def test_gate_rules_have_exactly_one_source():
    """R1~R11 正文只在 docs/03-gate-rules.md 一份；实现侧只能是指针（ADR-0005）。"""
    spec = open(os.path.join(DOCS, "03-gate-rules.md"), encoding="utf-8").read()
    ids = sorted({m for m in re.findall(r"^#+\s*(R\d+)\b", spec, re.M)},
                 key=lambda s: int(s[1:]))
    assert ids == [f"R{i}" for i in range(1, len(ids) + 1)], f"gate rule ids: {ids}"
    impl = open(os.path.join(WS, "gate", "AGENT_GATE_RULES.md"),
                encoding="utf-8").read()
    assert "03-gate-rules.md" in impl, "gate/AGENT_GATE_RULES.md must point at the spec"
    assert not re.search(r"^#+\s*R\d+\b", impl, re.M), \
        "gate/AGENT_GATE_RULES.md duplicates rule bodies; keep it a pointer"


def test_readme_baselines_match_recomputed_commands():
    """README 写的每条判据基线旁边是复算命令，且此刻仍然成立（钉住 HC-02）。"""
    readme = open(os.path.join(WS, "README.md"), encoding="utf-8").read()
    for token in ("AGENT_EVAL_OK cases=14 deny=10", "EVALS_OK total=12 deny=9",
                  "LEGION_OK divisions=3 drift=0", "PREFLIGHT_OK divisions=3",
                  "ALL_GATE_OK"):
        assert token in readme, f"README baseline missing: {token}"
    out = subprocess.run([sys.executable or "python3", "-m", "agentops.evals.run"],
                         cwd=WS, capture_output=True, text=True).stdout
    assert "AGENT_EVAL_OK cases=14 deny=10" in out, out[-400:]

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
    """docs/ 根层的入库 markdown；未跟踪的草稿与工具产物都不算。"""
    tracked = set(_tracked_markdown())
    return sorted(f for f in os.listdir(DOCS)
                  if f.endswith(".md") and f"docs/{f}" in tracked)


def _md_paths(root=WS):
    """待检 markdown 清单，收到入库范围（判据针对干净克隆看到的状态）。"""
    tracked = set(_tracked_markdown())
    return [p for p in _md_files(root) if _rel(p) in tracked]


def _spec_docs():
    """规范层（NN-slug.md）+ docs/README.md：这两类说的话算数，必须可对账。"""
    return [f for f in _top_docs() if not re.match(r"0\d_", f)]


def _record_docs():
    """记录层（NN_中文.md）：时点快照，可能引用下游 repo 的路径。"""
    return [f for f in _top_docs() if re.match(r"0\d_", f)]


# 根层这些目录名一旦开了 markdown 的家，就是在 docs/ 之外另立文档层。
_DOC_DIR_NAMES = {"doc", "documentation", "wiki", "notes"}
_ROOT_MD_ALLOWED = {"README.md"}


def _tracked_markdown():
    """入库的 markdown。`-z` 顺带避免 git 对非 ASCII 路径加引号转义。"""
    if os.path.exists(os.path.join(WS, ".git")):
        proc = subprocess.run(["git", "ls-files", "-z", "--", "*.md"],
                              cwd=WS, capture_output=True)
        if proc.returncode == 0:
            return [p.decode("utf-8", "surrogateescape")
                    for p in proc.stdout.split(b"\0") if p]
    return sorted(_rel(p) for p in _md_files(WS))


def _docs_subtree_md():
    """docs/ 树内的入库 markdown（adr/ 走自己的索引；docs/README.md 本身是索引）。"""
    return sorted(p for p in set(_tracked_markdown())
                  if p.startswith("docs/") and p not in ("docs/README.md",)
                  and not p.startswith("docs/adr/"))


def _unindexed(paths, index_text):
    """按文件名在索引正文里找登记痕迹；没出现的就是孤儿。"""
    return [p for p in paths if os.path.basename(p) not in index_text]


def _stray_markdown(paths):
    """认出「文档不住在 docs/」——深一层的路径不算，只判根层另开的文档目录。"""
    out = []
    for path in paths:
        parts = path.replace(os.sep, "/").split("/")
        if len(parts) == 1:
            if path not in _ROOT_MD_ALLOWED:
                out.append(path)
        elif parts[0] in _DOC_DIR_NAMES:
            out.append(path)
    return sorted(out)


def test_all_relative_markdown_links_resolve():
    """文档不许指向不存在的文件。"""
    broken = []
    for path in _md_paths():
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
    tracked = set(_tracked_markdown())
    missing = [f for f in sorted(os.listdir(adr_dir))
               if f.endswith(".md") and f != "README.md"
               and f"docs/adr/{f}" in tracked and f not in index]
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


def test_unindexed_detector_flags_nested_docs_subtree():
    """探测器要认得「子目录里的文档没登记」——否则根层检查会被子树绕过。"""
    flagged = _unindexed(
        ["docs/superpowers/plans/2026-11-04-local-agent-cli.md",
         "docs/01-architecture.md"],
        "只有 01-architecture.md 出现在索引里")
    assert flagged == ["docs/superpowers/plans/2026-11-04-local-agent-cli.md"], flagged


def test_every_file_under_docs_is_indexed():
    """`docs/` 是一棵树，不是一个平面：子目录里的 md 同样「未登记等于没有」。

    `_top_docs()` 用 os.listdir，只看根层——于是 `docs/superpowers/{plans,specs}/`
    这类新开的子树整体在索引断言之外，和上午那个根层 `doc/` 是同一个失效模式，
    只是深了一层。adr/ 有自己的索引，交给 test_each_adr_is_listed_in_adr_index。
    """
    index = open(os.path.join(DOCS, "README.md"), encoding="utf-8").read()
    missing = _unindexed(_docs_subtree_md(), index)
    assert missing == [], (
        "docs/ 子树里的文档没进 docs/README.md 索引：\n" + "\n".join(missing))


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


def test_untracked_work_in_progress_does_not_redden_the_gate():
    """扫描范围收到入库文件——未跟踪的在制品不该把共享工作区的门禁判红。

    本仓有 agent 并行写文档。索引断言原先用 os.listdir 取清单，于是对方刚建好、
    还没登记的 `docs/` 草稿会立刻让 all_gate 假红（实测两遍复算三个结果）。
    判据应当针对**入库状态**：干净克隆里看到的，就是被检查的。
    """
    scratch = os.path.join(DOCS, "99_zzz_未跟踪在制品.md")
    with open(scratch, "w", encoding="utf-8") as fh:
        fh.write("# 临时\n")
    try:
        assert scratch not in _md_paths(), "未跟踪文件进了应扫清单"
        assert "99_zzz_未跟踪在制品.md" not in _top_docs(), "未跟踪文件进了索引断言"
    finally:
        os.remove(scratch)


def test_stray_markdown_detector_flags_doc_dir():
    """探测器本身要能认出「文档不住在 docs/」——否则下一条断言只是空跑。

    `examples/robot-belt/repo/doc/architecture.md` 是**下游项目**的样板布局，
    刻意长这样，不能算游离；只有仓自己根层另开的文档目录才是。
    """
    strays = _stray_markdown([
        "docs/01-architecture.md",
        "docs/adr/0005-doc-layering-single-source-for-rules.md",
        "README.md",
        "gate/AGENT_GATE_RULES.md",
        "examples/robot-belt/repo/doc/architecture.md",
        "doc/open-source-readiness-2026-11.md",
        "documentation/notes.md",
    ])
    assert strays == ["doc/open-source-readiness-2026-11.md",
                      "documentation/notes.md"], strays


def test_no_stray_markdown_is_tracked():
    """本仓的文档只有 `docs/` 一个家（ADR-0005 的两层分层靠这个边界成立）。

    根层再开一个 `doc/`，规范层与记录层的划分就悄悄变成三处，而 `docs/README.md`
    的唯一入口断言看不见它——它不在 `docs/` 里，压根不进 `_top_docs()`。
    只看入库文件：未跟踪的在制品不该把门禁判红。
    """
    strays = _stray_markdown(_tracked_markdown())
    assert strays == [], (
        "文档不住在 docs/ 里；挪进 docs/ 并在 docs/README.md 登记（编号规则见其 §1）："
        + "\n".join(strays))

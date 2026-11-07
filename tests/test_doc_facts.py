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


_RECORD_DOC_NAME = re.compile(r"\d\d_")


def _spec_docs():
    """规范层（NN-slug.md）+ docs/README.md：这两类说的话算数，必须可对账。

    记录层的判据是「下划线前缀」而不是「以 0 开头的编号」：编号不承载层级信息
    （docs/README.md §1），记录层续号滚进 1x_ 之后仍要用 `_` 认层。
    """
    return [f for f in _top_docs() if not _RECORD_DOC_NAME.match(f)]


def _record_docs():
    """记录层（NN_中文.md）：时点快照，可能引用下游 repo 的路径。"""
    return [f for f in _top_docs() if _RECORD_DOC_NAME.match(f)]


def test_layer_classifier_recognizes_double_digit_record_docs():
    r"""认层靠前缀 `-`/`_`，不靠编号首位是不是 0（docs/README.md §1 的铁律）。

    记录层续号滚到 `10_`/`11_` 时，旧判据 `0\d_` 会把它们错认成规范层，于是
    「散文里写的 scripts/* 必须存在」这类只该管规范层的断言开始判红记录层快照
    （2026-11-05 实弹：docs/11 引用未来要落的记录层文档名即红）。
    """
    spec = _spec_docs()
    record = _record_docs()
    assert not [f for f in spec if "_" in f.split(".")[0]], spec
    for name in ("00_总案.md", "09_治本C.md", "10_治本D.md", "11_开源就绪.md"):
        assert _RECORD_DOC_NAME.match(name), name
    for name in ("01-architecture.md", "09-glossary.md", "README.md"):
        assert not _RECORD_DOC_NAME.match(name), name


# 根层这些目录名一旦开了 markdown 的家，就是在 docs/ 之外另立文档层。
_DOC_DIR_NAMES = {"doc", "documentation", "wiki", "notes"}
# 根层的「对外门面」文件：它们不是文档层，是仓与社区/发行渠道的接口（git 也是这么摆的：
# README/COPYING/RELNOTES/SubmittingPatches 都在顶层）。按**文件名**放行，目录禁令不变。
_ROOT_COMMUNITY_MD = {"README.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md",
                      "CODE_OF_CONDUCT.md", "SUPPORT.md", "GOVERNANCE.md"}
_ROOT_MD_ALLOWED = set(_ROOT_COMMUNITY_MD)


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


# 规范层文档里出现的「中枢自己那批入库源码目录」下的路径必须存在。
# 前缀集合刻意不含 `agentops/`（v1 的现场文件按 `.gitignore` 只存在于本机，
# 干净克隆上必然"不存在"）、不含 `tests/`（记录层与夹具沿用被迭代仓的
# `tests/static/` 命名）、不含 `docs/NN-*` 与 `projects/<id>/` 这类占位写法。
_HUB_SOURCE_PREFIXES = ("agentops_hub/", "schemas/", "templates/", "policies/",
                        "scripts/", "evals/", "hermes_dispatch/", "examples/",
                        "gate/", "bin/")
_HUB_PATH_TOKEN = re.compile(r"[A-Za-z0-9_.\-/]+\.(?:py|sh|json|ya?ml|md|txt|patch)")
_HUB_PLACEHOLDER = re.compile(r"NN|xxx|\*|<|\.\.\.")


def _claimed_hub_paths(text):
    out = set()
    for span in set(_command_spans(text) + re.findall(r"`([^`]+)`", text)):
        for token in _HUB_PATH_TOKEN.findall(span):
            token = token.lstrip("./")
            if not token.startswith(_HUB_SOURCE_PREFIXES):
                continue
            if _HUB_PLACEHOLDER.search(token):
                continue
            out.add(token)
    return sorted(out)


def test_hub_path_detector_is_not_hollowed_out():
    """探测器要真的在查存在性，同时放过占位写法与不属于中枢的前缀——否则这条断言只是空跑。"""
    paths = _claimed_hub_paths(
        "`agentops_hub/no_such_module.py` 与 `templates/backlog.example.yaml`；"
        "占位的 `docs/NN-slug.md`、下游命名的 `tests/static/test_layering.py`、"
        "本机现场的 `agentops/loop/backlog.yaml` 都不该进清单。")
    assert paths == ["agentops_hub/no_such_module.py",
                     "templates/backlog.example.yaml"], paths


def test_hub_source_paths_named_in_spec_layer_exist():
    """规范层点名的中枢源码/配置路径必须在这份克隆里存在（`HC-11` 的同类：点名一个不存在的入口）。"""
    claimed = ["NOTICE", "README.md", "docs/README.md", "gate/AGENT_GATE_RULES.md"]
    claimed += [f"docs/{f}" for f in _spec_docs()]
    missing = []
    for rel in claimed:
        text = open(os.path.join(WS, rel), encoding="utf-8").read()
        missing += [f"{rel} -> {p}" for p in _claimed_hub_paths(text)
                    if not os.path.exists(os.path.join(WS, p))]
    assert missing == [], "spec layer names hub paths that do not exist:\n" + "\n".join(missing)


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


# ── HC-16：规范层不许教人去读「不入库的文件」 ─────────────────────
# 「取该读的那个文件」的命令形状：只有读动词算数。`cp templates/… projects.yaml`
# 是**接线**（造出现场），不是把它当真源，所以不在禁止之列。
_READ_VERB = re.compile(r"\b(?:cat|head|tail|less|grep|rg)\b")
_PATHISH = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")
_IGNORED_CACHE = {}


def _git_ignored(rel_path):
    """`git check-ignore` 判定（按路径缓存）；无 git 时一律放行，不假红。"""
    if not os.path.exists(os.path.join(WS, ".git")):
        return False
    if rel_path not in _IGNORED_CACHE:
        _IGNORED_CACHE[rel_path] = subprocess.run(
            ["git", "check-ignore", "-q", "--", rel_path], cwd=WS).returncode == 0
    return _IGNORED_CACHE[rel_path]


def _command_spans(text):
    """正文里的「命令候选」：围栏代码块的每一行 + 围栏外的行内反引号。

    必须先按行拆并跟踪围栏：整篇正文一起喂给 `` `([^`]+)` `` 会因为围栏里的
    ``` 与 ASCII 架构图把配对整体错位，真正的缺陷反而看不见——门禁空跑比没有门禁更坏。
    """
    spans, in_fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            spans.append(line.strip())
        else:
            spans += re.findall(r"`([^`]+)`", line)
    return spans


def _ignored_read_targets(text):
    """从 markdown 正文里认出「读取某个被 .gitignore 命中路径」的复算命令。"""
    hits = []
    for span in _command_spans(text):
        if not _READ_VERB.search(span):
            continue
        for token in span.replace("|", " ").split():
            token = token.strip("'\"(),;")
            if token.startswith(("/", "-")) or not _PATHISH.match(token):
                continue
            if _git_ignored(token):
                hits.append(token)
    return sorted(set(hits))


def test_command_span_splitter_survives_code_fences():
    """拆行+围栏跟踪本身要能用：围栏让配对错位时，这条先红，而不是让 HC-16 静默漏判。"""
    spans = _command_spans(
        "行内 `cat projects.yaml` 与\n```\n图 │ 里不该被当成一条命令\n"
        "cat agentops/memory/lessons.yaml\n```\n再来一个 `grep gates schemas/projects.json`\n")
    assert "cat projects.yaml" in spans
    assert "cat agentops/memory/lessons.yaml" in spans
    assert "grep gates schemas/projects.json" in spans
    assert "图 │ 里不该被当成一条命令" in spans  # 围栏内逐行，verb 过滤在后面
    hits = _ignored_read_targets(
        "```\ncat agentops/memory/lessons.yaml\n```\n正文 `cat projects.yaml`")
    assert hits == ["agentops/memory/lessons.yaml", "projects.yaml"], hits


def test_ignored_read_detector_is_not_hollowed_out():
    """探测器得同时认得「读现场」和「接线」——否则下一条断言只是空跑。"""
    probes = _ignored_read_targets(
        "复算 `cat projects.yaml`；"
        "对照 `grep -c gates agentops/memory/lessons.yaml`；"
        "接线 `cp templates/projects.example.yaml projects.yaml`；"
        "入库口径 `cat schemas/projects.json`。")
    assert probes == ["agentops/memory/lessons.yaml", "projects.yaml"], probes


def test_spec_layer_does_not_read_runtime_state_as_truth():
    """规范层（含 docs/README.md、根 README.md）里不许出现「读某个不入库文件」的复算命令（HC-16）。

    `projects.yaml`/`agentops/**/backlog.yaml`/`agentops/memory/lessons.yaml` 被
    `.gitignore` 命中：它们是**本机接线现场**，字段口径的真源在 `schemas/` +
    `templates/`。文档一旦给出「`cat` 那个现场文件」的可复制形态，新克隆上必然落空——
    而「声明了却没机器在跑」正是 `06` §5 模式库里的老缺陷。

    反例要用**文字**描述，别写成可复制的命令串：那正是读者会抄走的形状。
    门禁因此不需要「否定句豁免」——加一条豁免就等于允许任何真指令藏在同一个词后面。
    """
    bad = []
    for rel in ["README.md", "docs/README.md"] + [f"docs/{f}" for f in _spec_docs()]:
        text = open(os.path.join(WS, rel), encoding="utf-8").read()
        bad += [f"{rel} -> {tok}" for tok in _ignored_read_targets(text)]
    assert bad == [], (
        "规范层把不入库的现场文件当复算真源；改成引用 schemas/ + templates/，"
        "并说明现场要自己接线：\n" + "\n".join(bad))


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


def test_readme_does_not_pass_off_a_stale_test_count():
    r"""README 不许写死的 `N passed` 基线；要么跟着命令走，要么别报数（钉住 HC-02）。

    这条断言本来是「拿 `--collect-only` 的条数与 README 那个数当场对账」
    （docs/11 §4.1 第 68 行推荐的②）。实测两条否掉它：

    1. **成本**：嵌套一次 pytest 收集要把 `tests/` 全量 import，
       `python3 -m pytest tests/test_doc_facts.py -q` 从 ~30s 涨到 **459s**——
       门禁第一原则是每次发布前都重跑得起，慢到没人跑的门禁等于没有门禁。
    2. **口径**：并发 agent 在同一棵工作树上写用例时，工作树收集数与入库收集数不同
       （实测定量：入库 `git ls-files 'tests/*.py'` 收集 415，整树 425，
       差的 10 条来自两个尚未入库的新文件）。README 承诺的是**干净克隆**上的行为，
       所以任何"当场对账"都必须只数入库文件，否则改一行 README 就把门禁判红。

    于是走 docs/11 §4.1 的①：README 只留复算命令，不留具体数。
    判据本身仍然可机判——散文里出现 `N passed` 而没有紧跟的命令，就是这条用例的红。
    """
    readme = open(os.path.join(WS, "README.md"), encoding="utf-8").read()
    assert not re.findall(r"\d+ passed", readme), (
        "README 又写死了用例条数。门禁的对外承诺是 ALL_GATE_OK 这个符号，"
        "条数请写命令：python3 -m pytest -q --collect-only "
        "$(git ls-files 'tests/*.py') | tail -1")
    assert "ALL_GATE_OK" in readme, "README 丢了唯一的对外承诺符号"
    assert re.search(r"pytest .*-q", readme), \
        "README 必须留下用例联的复算命令，不许只留结论"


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
    """探测器本身要能认出「文档不住在 docs/」，也要认得「根层门面文件不算文档层」。

    `examples/robot-belt/repo/doc/architecture.md` 是**下游项目**的样板布局，
    刻意长这样，不能算游离；只有仓自己根层另开的文档目录才是。
    `CONTRIBUTING.md`/`SECURITY.md` 这类根层门面文件按名字放行（否则开源就绪那一
    步一入库就把门禁判红），但同层任意命名的 `ROADMAP.md` 仍然算游离。
    """
    strays = _stray_markdown([
        "docs/01-architecture.md",
        "docs/adr/0005-doc-layering-single-source-for-rules.md",
        "README.md",
        "gate/AGENT_GATE_RULES.md",
        "examples/robot-belt/repo/doc/architecture.md",
        "doc/open-source-readiness-2026-11.md",
        "documentation/notes.md",
        "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md", "CODE_OF_CONDUCT.md",
        "SUPPORT.md", "GOVERNANCE.md", "ROADMAP.md",
    ])
    assert strays == ["ROADMAP.md",
                      "doc/open-source-readiness-2026-11.md",
                      "documentation/notes.md"], strays


def test_no_stray_markdown_is_tracked():
    """本仓的文档只有 `docs/` 一个家（ADR-0005 的两层分层靠这个边界成立）。

    根层再开一个 `doc/`，规范层与记录层的划分就悄悄变成三处，而 `docs/README.md`
    的唯一入口断言看不见它——它不在 `docs/` 里，压根不进 `_top_docs()`。
    只看入库文件：未跟踪的在制品不该把门禁判红。
    例外只有 `_ROOT_COMMUNITY_MD` 那批**按名字**放行的门面文件：门面不是文档层，
    新增门面要改那个集合（并在 `docs/README.md` §1 说明），别把目录禁令改成按后缀放行。
    """
    strays = _stray_markdown(_tracked_markdown())
    assert strays == [], (
        "文档不住在 docs/ 里；技术文档挪进 docs/ 并在 docs/README.md 登记（编号规则见其 §1），"
        "仓的门面文件则加进 _ROOT_COMMUNITY_MD：" + "\n".join(strays))


_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


def _is_separator(line):
    body = line.replace("|", "").strip()
    return bool(body) and set(body) <= set("-: ")


def _table_blocks(text):
    """返回 GFM 表格块 `[(起始行号, 该块各行)]`。

    只认第二行是 `|---|` 分隔行的块，并且整块不能落在代码围栏里——ASCII 架构图也常用
    `|` 起头，那种行的竖线数本来就该不齐，把它们当表格判会一路假红。
    """
    blocks, cur, start, in_fence = [], [], 0, False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            if cur:
                blocks.append((start, cur))
                cur = []
            continue
        if in_fence:
            if cur:
                blocks.append((start, cur))
                cur = []
            continue
        if line.startswith("|"):
            if not cur:
                start = n
            cur.append(line)
        elif cur:
            blocks.append((start, cur))
            cur = []
    if cur:
        blocks.append((start, cur))
    return [(s, rows) for s, rows in blocks
            if len(rows) >= 2 and _is_separator(rows[1])]


def _ragged_tables(text):
    """返回竖线数对不上的表格块：`[(起始行号, 各行的未转义竖线数)]`。

    代码串里的裸 `|`（如 `` `--collect-only | grep -c` ``）在表格单元里会把一行切成
    多一列，渲染器不报错、只是把后面几列挪出去，人眼扫过去看不出来——所以要机判。
    """
    ragged = []
    for start, rows in _table_blocks(text):
        counts = [len(_UNESCAPED_PIPE.findall(r)) for r in rows]
        if len(set(counts)) > 1:
            ragged.append((start, counts))
    return ragged


def test_table_row_detector_is_not_hollowed_out():
    """探测器要同时认得「裸竖线算违规」和「转义/围栏里的竖线不算」。

    少了这条自检，`(?<!\\\\)` 被改成 `\\|?` 之类就把断言掏空了——它会永远绿，
    而掏空的代价（表格悄悄错位渲染）恰恰是这条断言存在的理由。
    """
    good = "| a | b |\n|---|---|\n| `x \\| y` | 1 |\n"
    fenced = "```\n| ┌───┬───┐ |\n| 左 |\n```\n"
    bad = "| a | b |\n|---|---|\n| `x | y` | 1 |\n"
    assert _ragged_tables(good) == [], _ragged_tables(good)
    assert _ragged_tables(fenced) == [], _ragged_tables(fenced)
    hits = _ragged_tables(bad)
    assert len(hits) == 1 and hits[0][1] == [3, 3, 4], hits
    # 断句之间夹一段正文，不能让上一块的列数被下一块继承
    assert _ragged_tables(good + "\n散文\n" + good) == []


def test_markdown_tables_have_equal_columns():
    """每张入库 markdown 表格的每行列数一致（`HC-18` 当天由 `HC-16` 实爆一次）。

    教训账本是「收编状态」的唯一真源，一行被裸竖线切歪就等于那一行的
    `状态` 列在渲染后消失——读者看到的是一个不存在的结论。
    """
    bad = []
    checked = 0
    for rel in _tracked_markdown():
        path = os.path.join(WS, rel)
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        blocks = _table_blocks(text)
        checked += len(blocks)
        for start, counts in _ragged_tables(text):
            bad.append(f"{rel}:{start} 列数={counts}")
    assert checked > 0, "一张表都没扫到——过滤器被改坏了，这条断言已在空跑"
    assert bad == [], "表格行被裸 `|` 切歪（单元内的竖线要写成 `\\|`）：\n" + "\n".join(bad)


# ---------------------------------------------------------------- CLI 承诺面
# 只有"本仓源码目录打头"的入口才参与断言：解析不到就是文档点错了入口名。
_OWN_ENTRY_ROOTS = {"agentops_hub", "agentops", "hermes_board", "hermes_dispatch",
                    "oagent",
                    "scripts", "gate", "bin", "evals", "examples"}
_CLI_CMD = re.compile(
    r"python3\s+(-m\s+[\w.]+|[\w./\-]+\.py)"
    r"|bash\s+([\w./\-]+\.sh)"
    r"|(?<![\w./-])([\w./]+_gate\.sh)")
_FLAG = re.compile(r"--[a-z][a-z0-9-]+")
_ADD_ARG = re.compile(r"""add_argument\(\s*["'](--[a-z0-9-]+)["']""")


def _join_continuations(text):
    """把 shell 续行（行尾反斜杠）并成一行再扫。

    不并行的话，`--staged --json` 这种落在第二行的 flag 会被整条跳过——实测
    `07-adoption-guide.md` 第 2 步那段守卫命令就有两个 flag 在续行之后，
    而断言照样绿。这与 `HC-16` 的围栏错位是同一个失效模式：覆盖率悄悄缺一半。
    """
    out, buf = [], ""
    for line in text.splitlines():
        stripped = line.rstrip()
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        out.append((buf + stripped) if buf else line)
        buf = ""
    if buf:
        out.append(buf)
    return "\n".join(out)


def _entry_sources(head):
    """把文档里的入口写法解析到本仓源文件；解析不到返回空列表。"""
    head = head.strip()
    if head.startswith("-m "):
        parts = head[3:].split()[0].split(".")
        pkgdir = os.path.join(WS, *parts)
        if os.path.isdir(pkgdir):
            found = [os.path.join(dp, fn) for dp, _, fs in os.walk(pkgdir)
                     for fn in fs if fn.endswith(".py")]
            return found
        single = os.path.join(WS, *parts) + ".py"
        return [single] if os.path.exists(single) else []
    path = head.split()[-1]
    for cand in (os.path.join(WS, path), os.path.join(WS, "scripts", os.path.basename(path)),
                 os.path.join(WS, "gate", os.path.basename(path)),
                 os.path.join(WS, "bin", os.path.basename(path))):
        if os.path.isfile(cand):
            return [cand]
    return []


def _declared_flags(paths):
    """Python 入口取 `add_argument` 声明的 flag；shell 入口取脚本里出现过的 flag 串。"""
    out = set()
    for p in paths:
        try:
            src = open(p, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        if p.endswith(".py"):
            out |= set(_ADD_ARG.findall(src))
        else:
            out |= {"--" + m for m in re.findall(r"--([a-z][a-z0-9-]*)", src)}
    return out


def _bare_entry_sources(span):
    """裸写法（`` `loop --max-cards 2` `` / `` `plan --check` ``）解析到中枢与工具目录。

    只认「单段入口名 + flag」的写法，解析根限制在 `agentops_hub`/`scripts`/`gate`/`bin`：
    同名 basename 在 v1 `agentops/` 里另有一份（`plan`、`loop` 都是），把两份并起来核
    等于给自己发豁免。v1 的写法必须写全 `-m agentops.xxx`，那条走完整入口解析。
    一个名字在本仓解析出多份时，flag 必须在**每一份**里都声明才算通过——从严，不设豁免。
    """
    toks = span.split()
    if len(toks) < 2 or not any(t.startswith("--") for t in toks):
        return []
    name = toks[0]
    if "/" in name or "." in name or name.startswith("-"):
        return []
    hit = []
    for root in ("agentops_hub", "scripts", "gate", "bin"):
        d = os.path.join(WS, root)
        if not os.path.isdir(d):
            continue
        for dp, _, fs in os.walk(d):
            if "__pycache__" in dp:
                continue
            for fn in fs:
                if fn[:-3] == name and fn.endswith((".py", ".sh")):
                    hit.append(os.path.join(dp, fn))
    return hit


def _documented_cli_flags(text):
    """返回文档点名的每条本仓命令：`(入口写法, [flag], [源文件], 是否从严核)`。

    源文件为空 = 解析不到本仓入口。`strict` 只在裸写法时为真：同名 basename 在两套方言
    里各有一份时，flag 必须在每一份里都声明才算通过（不设豁免）；完整写法（`-m pkg`）
    按包内所有模块的并集核，因为子命令的 parser 分散在 `pkg/cli.py` 这类文件里。
    """
    rows = []
    joined = _join_continuations(text)
    for m in _CLI_CMD.finditer(joined):
        head = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        parts = head.split()
        first = parts[0] if parts else ""
        if first.startswith("-m"):
            root = parts[1].split(".")[0] if len(parts) > 1 else ""
        else:
            root = first.split("/")[0]
        if root not in _OWN_ENTRY_ROOTS:
            continue                      # 外部工具（pytest/git）与下游 repo 入口不参与
        tail = joined[m.end():].split("`")[0].split("\n")[0]
        flags = sorted(set(_FLAG.findall(head + " " + tail)))
        rows.append((head, flags, _entry_sources(head), False))
    for span in _command_spans(text):
        srcs = _bare_entry_sources(span)
        if srcs:
            rows.append((span.split()[0], sorted(set(_FLAG.findall(span))), srcs, True))
    return rows


def test_cli_flag_detector_is_not_hollowed_out():
    """探测器要认得「真 flag 放行 / 编造 flag 报错 / 外部入口不算 / 续行要并」。

    少了这条自检，`_OWN_ENTRY_ROOTS` 少一项或 `_ADD_ARG` 被改宽，断言就变成空跑。
    文档承诺一条不存在的 flag 是 `HC-11`（幽灵脚本）的同族最后一个变体：命令能抄，
    跑到 argparse 才炸，而新克隆的读者只会以为是自己接错了。
    """
    text = ("```bash\npython3 -m agentops_hub.loop --project x --check\n"
            "python3 -m agentops_hub.loop --frobnicate\n```")
    rows = _documented_cli_flags(text)
    assert len(rows) == 2, rows
    sources = _entry_sources("-m agentops_hub.loop")
    assert sources, "agentops_hub.loop 解析不到源码——探测器已经在空跑"
    real = _declared_flags(sources)
    assert {"--project", "--check"} <= real, sorted(real)
    assert "--frobnicate" not in real
    assert rows[0][1] == ["--check", "--project"], rows[0]
    # 外部入口不判，否则 pytest 的 --collect-only 会被算成本仓 flag 漂移
    assert _documented_cli_flags("python3 -m pytest tests -q --collect-only") == []
    # 续行必须并进同一条命令
    cont = _documented_cli_flags("python3 -m agentops_hub.guard \\\n  --repo r --staged")
    assert cont and "--staged" in cont[0][1] and "--repo" in cont[0][1], cont
    # 长行的 flag 不许被读数窗口切成半截：窗口若在 `--timeout` 中间断开，
    # 探测出的就是 `--tim` 这种 parser 里根本不存在、文档也没承诺的幽灵 flag
    #（2026-11-07 干净克隆实测命中，docs/14 §3 那条 submit 行）。
    long_line = "python3 -m hermes_dispatch submit " + "--board b " * 30 + "--timeout 60"
    flags = _documented_cli_flags(long_line)[0][1]
    assert "--timeout" in flags, flags
    assert not [f for f in flags if f.startswith("--tim") and f != "--timeout"], flags
    # 裸写法要进清单，且按 strict（多份同名实现取交集）核
    bare = _documented_cli_flags("先跑 `plan --check`，配额见 `loop --max-cards 2`")
    assert [(h, f, st) for h, f, s, st in bare] == [
        ("plan", ["--check"], True), ("loop", ["--max-cards"], True)], bare
    assert all(b[2] for b in bare), bare          # 裸写法解析到的源文件不能是空
    # 散文里恰好以入口名开头但没有 flag 的片段不算命令
    assert _documented_cli_flags("`plan` 是台账工具") == []


def test_documented_cli_flags_match_the_parser():
    """规范层承诺的每条本仓命令：入口能解析到源码，flag 真被 `argparse`/脚本声明。

    判据只覆盖**能解析到本仓入口**的命令。`ci/static.sh` 这类下游 repo 脚本名
    不该由本仓 parser 判——`ADR-0006` 背景第 4 条同一个坑：取错根就逼出白名单。
    散文里的裸写法（`plan --check`）按 v2 中枢面核，v1 面必须写全 `-m agentops.xxx`。
    """
    texts = ["README.md", "docs/README.md", "gate/AGENT_GATE_RULES.md"]
    texts += [f"docs/{f}" for f in _spec_docs()]
    bad, verified, cmds = [], 0, 0
    for rel in texts:
        path = os.path.join(WS, rel)
        if not os.path.exists(path):
            continue
        for head, flags, sources, strict in _documented_cli_flags(
                open(path, encoding="utf-8").read()):
            cmds += 1
            if not flags:
                continue
            if not sources:
                bad.append(f"{rel}: 入口 {head} 解析不到源码文件（模块/脚本名写错）")
                continue
            declared = [_declared_flags([s]) for s in sources]
            known = set.intersection(*declared) if strict else set.union(*declared)
            for fl in flags:
                if fl in known:
                    verified += 1
                else:
                    bad.append(f"{rel}: `{head}` 承诺 flag {fl}，parser 里没有")
    assert verified >= 10, (
        f"只核到 {verified} 个 flag（命令 {cmds} 条）——解析面被改窄，这条断言已在空跑")
    assert bad == [], "文档承诺的命令行面与实现不符：\n" + "\n".join(sorted(set(bad)))


# --------------------------------------------------------------- 章节引用
# 只认两种可解析写法：`NN` §K（编号，规范层优先、记录层兜底）与 文件名（含 .md）§K。
# `00_总案` §1 这种**简称**解析不到 → 判违规，正文要改成能解析的形式：简称会随改名失效。
_SEC_BT = re.compile(
    r"`([^`\n]*?\d\d[^`\n]*?|(?:docs/)?README\.md)`\s*§\s*"
    r"(\d+(?:\.\d+)*)((?:\s*/+\s*§?\s*\d+(?:\.\d+)*)*)")
_SEC_PLAIN = re.compile(
    r"((?:docs/)?[\w./\-]*\d\d[\w./\-]*\.md)\s*§\s*"
    r"(\d+(?:\.\d+)*)((?:\s*/+\s*§?\s*\d+(?:\.\d+)*)*)")
_SECTION_HEAD = re.compile(r"^#{1,6}\s+(\d+(?:\.\d+)*)(?=[\s\.、·:：]|$)", re.M)


def _numbered_sections(text):
    """文档里带编号的章节号（`## 3.` / `### 2.1`），以及各一级号的裸形式。"""
    out = set()
    for m in _SECTION_HEAD.finditer(text):
        num = m.group(1).rstrip(".")
        out.add(num)
        out.add(num.split(".")[0])
    return out


def _resolve_doc_ref(ref):
    """把引用写法解析到 docs/ 里的文件；解析不到返回 None（= 该写法不可对账）。"""
    ref = ref.strip()
    if ref in ("README.md", "docs/README.md"):
        return ref
    stem = ref.split("/")[-1]
    if stem.endswith(".md"):
        cand = os.path.join(DOCS, stem)
        return cand if os.path.exists(cand) else (ref if os.path.exists(ref) else None)
    if re.fullmatch(r"\d\d", stem):
        for prefix in ("-", "_"):        # 规范层优先，记录层兜底（ADR-0005：同号两份是既成事实）
            for f in sorted(os.listdir(DOCS)):
                if f.startswith(stem + prefix) and f.endswith(".md"):
                    return os.path.join(DOCS, f)
    return None


def _section_refs(text):
    """返回 `(引用写法, [章节号])`，含 `§1/§2/§4` 这种链式写法。"""
    rows = []
    for rx in (_SEC_BT, _SEC_PLAIN):
        for m in rx.finditer(text):
            ref, first, chain = m.group(1), m.group(2), m.group(3)
            nums = [first] + re.findall(r"\d+(?:\.\d+)*", chain)
            rows.append((ref.strip(), nums))
    return rows


def _sec_ref_scope():
    """规范层 + 两份索引 + ADR 树。记录层不参与：它引用的是**下游项目**的 AGENTS.md 章节。"""
    paths = ["README.md", "docs/README.md", "gate/AGENT_GATE_RULES.md"]
    paths += [os.path.join(DOCS, f) for f in _spec_docs()]
    paths += [p for p in _tracked_markdown()
              if p.startswith("docs/adr/") and p.endswith(".md")]
    return sorted(set(paths))


def test_section_ref_resolver_is_not_hollowed_out():
    """解析器要认得规范层优先/记录层兜底/链式章节，也要认得"解析不到"。

    没有这条自检，`_resolve_doc_ref` 一旦被改成"总能返回个文件"，断言就永久绿：
    章节漂移（本日照 `ADR-0005` 那样把 `01` §2 改了标题、把总案 §2.5 改成指针）
    留下的悬空引用看不见——`HC-01`/`HC-14` 那两行记的就是这种引用曾经指向已不存在的内容。
    """
    assert _resolve_doc_ref("01") == os.path.join(DOCS, "01-architecture.md")
    assert _resolve_doc_ref("08").endswith("08_四项目勘察事实清单_Phase2.md")   # 记录层兜底
    assert _resolve_doc_ref("docs/README.md") == "docs/README.md"
    assert _resolve_doc_ref("00_总案") is None                 # 简称不可对账，正是要抓的
    assert _resolve_doc_ref("99") is None                      # 没有这个编号
    rows = _section_refs("口径见 `01` §4 与 `docs/02-card-schema.md` §1/§3。")
    assert rows == [("01", ["4"]), ("docs/02-card-schema.md", ["1", "3"])], rows
    # 标题号带点号后缀（`## 3. 模块地图`）也要能认
    assert "3" in _numbered_sections("## 3. 模块地图\n")
    assert "2.1" in _numbered_sections("### 2.1 v1 与 v2\n")


def test_section_references_point_at_existing_headings():
    """规范层与 ADR 里每处 `§N` 引用，指向的文件存在且那一节真的在。

    改名与重排是文档整理的常态（今天就把 `01` §2 的标题改了、总案 §2.5 换成了指针），
    而散文里的章节号不会跟着动——读者按引用翻过去只找到空白。
    """
    bad, checked = [], 0
    cache = {}
    for rel in _sec_ref_scope():
        if not os.path.exists(rel):
            continue
        text = open(rel, encoding="utf-8").read()
        for ref, nums in _section_refs(text):
            target = _resolve_doc_ref(ref)
            if target is None:
                bad.append(f"{rel}: 引用 `{ref}` §{'/'.join(nums)} 解析不到 docs/ 里的文件"
                           f"（简称要写成能解析的形式）")
                continue
            if target not in cache:
                tp = target if os.path.isabs(target) else os.path.join(WS, target)
                cache[target] = _numbered_sections(
                    open(tp, encoding="utf-8").read())
            checked += 1
            for num in nums:
                if num not in cache[target]:
                    bad.append(f"{rel}: `{ref}` §{num} 在目标里找不到该编号章节")
    assert checked >= 10, (
        f"只核到 {checked} 处章节引用——解析面被改窄，这条断言已在空跑")
    assert bad == [], "章节引用悬空：\n" + "\n".join(sorted(set(bad)))


# --------------------------------------------------------------- priority 方向
def test_priority_direction_docs_templates_and_code_agree():
    r"""`priority` 的方向只准有一处口径：数字越大越急（钉住 FC-12 的裁定）。

    实测形状：两侧 `select_next` 的排序键都是 `-int(priority)`（降序取卡），
    三条战线台账也按 100/95/90/85 排急迫度；而规范层的字段表曾写「数字越小越急」、
    v2 模板注释跟着写「依赖更紧急、数值更小」。文档与模板是 outlier，所以改它们：
    改代码会把已入库上百张卡的取卡顺序静默反转，那是更大的事故。
    这条用例把三方对齐钉在位，任何一头单独回退都判红。
    """
    from agentops.loop import plan as v1
    from agentops_hub import plan as v2

    def _card(cid, priority, deps=None, risk="auto"):
        return {"id": cid, "objective": "t", "inputs": ["i"], "constraints": ["c"],
                "acceptance": ["a"], "evidence": ["e"], "risk_level": risk,
                "owner": "engineer", "status": "planned", "approval": "none",
                "allowed_paths": ["docs/"], "depends_on": deps or [],
                "priority": priority}

    cards = [_card("T-A", 90), _card("T-B", 10)]
    assert v1.select_next({"tasks": cards})["id"] == "T-A", "v1 排序方向变了"
    assert v2.select_next({"tasks": cards})["id"] == "T-A", "v2 排序方向变了"

    schema = open(os.path.join(DOCS, "02-card-schema.md"), encoding="utf-8").read()
    assert "数字越小越急" not in schema, "规范层又写回「越小越急」——与两侧 plan.py 相反"
    assert "数字越大越急" in schema, "规范层没写清方向，口径就没有唯一真源"
    assert "priority(dep) > priority(卡)" in schema, \
        "§4 的相容约束必须是「前置卡数字严格大于后卡」"

    for rel in ("templates/backlog.example.yaml", "agentops/loop/backlog.example.yaml",
                "agentops/loop/legion-backlog.yaml"):
        # 方言别混：templates/ 是 v2 顶层（project:，无 scope），另两份是 v1 顶层
        # （scope: 必填）。用错加载器会得到 "'scope' is a required property"，
        # 那是取证姿势错而不是数据错——2026-11-05 实弹踩过。
        loader = v2 if rel.startswith("templates/") else v1
        data = loader.load(os.path.join(WS, rel))
        by_id = {t["id"]: int(t.get("priority", 0)) for t in data["tasks"]}
        broken = [f"{rel}: {t['id']}(priority={by_id[t['id']]}) 的前置 "
                  f"{dep}(priority={by_id.get(dep)}) 不比它更急"
                  for t in data["tasks"] for dep in t.get("depends_on", [])
                  if by_id.get(dep, 10 ** 6) <= by_id[t["id"]]]
        assert broken == [], "\n".join(broken)


def test_priority_domain_table_matches_both_dialect_schemas():
    r"""`priority` 的**域**只准有一处口径：`02` §4.1 的表，逐方言与 schema 的界对账。

    动机是 §0 那处三处不一致（docs/18 FR-P1）：字段表曾单写 `int 0..9`，v1 方言
    schema 放行 0..100，v1 现网卡真用 20..97。方向（越大越急）早有 FC-12 的用例钉住，
    但**域**没有任何门禁在查——于是「按 0..9 写的卡」在 v1 里合法、在 v2 里违规，
    同一个数字在两侧不是同一个急迫度，派单侧的映射就没有可对账的输入。

    这条用例把三件事钉在一起：§4.1 声明的域 == 该方言 schema 的 `minimum`/`maximum`；
    §4.1 的 tiebreaker 档 == 看板实测用的那一组（`0/1/2`，与 docs/18 §0 同一条复算）；
    派单侧 `card_priority_tier` 的像 == §4.1 承诺的那三档。
    """
    import json

    from hermes_dispatch.cli import BOARD_PRIORITY_TIERS, card_priority_tier

    text = open(os.path.join(DOCS, "02-card-schema.md"), encoding="utf-8").read()
    m = re.search(r"### 4\.1[^\n]*\n(.+?)\n## ", text, re.S)
    assert m, "02-card-schema.md 缺 §4.1 的优先级域表——FR-P1 的唯一真源不在位"
    block = m.group(1)
    rows = re.findall(r"^\|\s*([^|]*?)\s*\|\s*`([^`]+\.json)`\s*\|\s*`(\d+)\.\.(\d+)`\s*\|",
                      block, re.M)
    assert len(rows) == 2, f"§4.1 应有两行方言各自的域，读到 {len(rows)} 行"

    for _label, schema_rel, lo, hi in rows:
        schema = json.load(open(os.path.join(WS, schema_rel), encoding="utf-8"))
        bound = schema["properties"]["tasks"]["items"]["properties"]["priority"]
        assert (bound.get("minimum"), bound.get("maximum")) == (int(lo), int(hi)), (
            f"{schema_rel} 的 priority 界是 {bound.get('minimum')}.."
            f"{bound.get('maximum')}，§4.1 却写 {lo}..{hi}——两侧又开始不同尺")
        assert lo == "0", "§4.1 声明的下界必须与 schema 一致（今天两侧都是 0）"

    tier_row = re.search(r"看板\s*\|[^|]*\|\s*`(\d)/(\d)/(\d+)`", block)
    assert tier_row, "§4.1 缺看板 tiebreaker 那一行，映射的实测依据没有落点"
    board_vals = {int(x) for x in tier_row.groups()}
    assert board_vals == {t for _, t in BOARD_PRIORITY_TIERS}, (
        f"§4.1 写的是 {sorted(board_vals)}，映射表给出 {sorted(t for _, t in BOARD_PRIORITY_TIERS)}")
    # 映射的像必须恰好是那一组档，且只声明同方言内单调（跨方言是已知冲突）
    assert {card_priority_tier(v) for v in range(0, 101)} == board_vals
    for lo_, hi_ in ((0, 9), (10, 100)):
        assert all(card_priority_tier(a) <= card_priority_tier(a + 1)
                   for a in range(lo_, hi_)), f"{lo_}..{hi_} 段内映射不单调"


def test_worktree_reading_surfaces_are_named_in_the_specs():
    """工作树读数的出数面必须在规范层点名，代码改了文档没跟上就是红（HC-05 同族）。

    docs/18 是本需求的判据真源；它未入库时本用例只核已入库的那几页，避免拿草稿
    当基准。核三件事：观察层字段名、隐私默认位的开关名、分面计数的唯一出数函数。
    """
    from hermes_board import kanban

    doc = ""
    rel = "docs/18-worktree-priority-and-card-sets.md"
    if rel in set(_tracked_markdown()):
        doc = open(os.path.join(WS, rel), encoding="utf-8").read()
        for field in kanban.WORKSPACE_COLUMNS:
            assert field in doc, f"§1 FR-W1 点名的读数列 {field} 在规范层里找不到"
        assert "workspace_counts" in doc or "分面统计" in doc

    for name in ("--full-paths",):
        rel14 = "docs/14-task-dispatch-and-execution-view.md"
        if rel14 not in _tracked_text_set():    # 未入库的规范页不拿它当基准
            continue
        d14 = open(os.path.join(WS, rel14), encoding="utf-8").read()
        assert name in d14, f"隐私开关 {name} 的实现有、规范层没写"


def _tracked_text_set():
    """已入库文本文件的仓内相对路径集合（规范层引用基准只认这些，草稿不算真源）。"""
    return set(_tracked_markdown())

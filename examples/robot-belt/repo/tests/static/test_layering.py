"""分层契约用例（ArchUnit 的 Python 形态：RED 先行 → 白名单冻结存量 → 只减不增）。

运行：python3 -m pytest tests/static/test_layering.py -q
设计要点：
  * 首版**不该**为了让它绿而放宽规则；把存量违规登记进 WHITELIST，让它此刻绿；
  * 新增违规 = 立刻红 = 门禁失败；
  * test_self_validation_* 证明"这条用例真的能红"——永不红的架构用例比没有更糟。
"""
from __future__ import annotations

import ast
import os

SRC = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src"))
DOMAIN = "belt/domain"

#: 禁止 domain 依赖的层（纯核必须能脱离框架与运行时单测）
FORBIDDEN_FOR_DOMAIN = ("belt.hardware", "belt.control")
#: 非 hardware 层不许直读阈值模块（只能经 capacity() 查询）
THRESHOLD_MODULE = "belt.hardware.limits"
THRESHOLD_OK = (os.path.join("belt", "hardware"),)

#: 存量违规白名单：(相对 src 的文件, 被引用的模块)。**只许删除条目，不许新增。**
WHITELIST = {
    (os.path.join("belt", "control", "planner.py"), THRESHOLD_MODULE),
}


def _iter_sources():
    for root, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if name.endswith(".py"):
                full = os.path.join(root, name)
                yield os.path.relpath(full, SRC), full


def _imports(path: str):
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.lineno, node.module


def collect_violations(sources=None):
    """返回 [(相对路径, 行号, 违规说明)]；空列表 = 边界成立。"""
    found = []
    for rel, full in (sources or list(_iter_sources())):
        for lineno, module in _imports(full):
            if rel.startswith(DOMAIN) and module.startswith(FORBIDDEN_FOR_DOMAIN):
                found.append((rel, lineno, f"纯核 domain 依赖了 {module}"))
            elif (module.startswith(THRESHOLD_MODULE)
                  and not rel.startswith(THRESHOLD_OK)
                  and (rel, module) not in WHITELIST):
                found.append((rel, lineno, f"直读阈值真源 {module}，应经 capacity() 查询"))
    return found


def test_domain_has_no_runtime_dependency():
    violations = [v for v in collect_violations() if v[0].startswith(DOMAIN)]
    assert not violations, "domain 纯核破边: %s" % violations


def test_whitelist_covers_all_known_threshold_reads():
    """边界不许长回来：白名单之外的阈值直读即红（只减不增）。"""
    violations = [v for v in collect_violations()
                  if not v[0].startswith(DOMAIN)]
    assert not violations, "新增未登记的跨层依赖: %s" % violations


def test_self_validation_detects_violation():
    """这条用例必须能红：给一个假的破边文件，检查器要抓到。"""
    fake = os.path.join(SRC, "belt", "domain", "_injected_probe.py")
    source = "from belt.hardware import limits\n"
    with open(fake, "w", encoding="utf-8") as fh:
        fh.write(source)
    try:
        probe = [(os.path.join("belt", "domain", "_injected_probe.py"), fake)]
        hits = collect_violations(probe)
    finally:
        os.remove(fake)
    assert hits, "注入了一条 domain→hardware 的依赖却没抓到，这条用例是摆设"

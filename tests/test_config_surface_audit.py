"""`scripts/config_surface_audit.py` 的判据：输出面锁死名字/路径、悬空须两级证据、生成器是强制面。

为什么钉在 subprocess 级
    这张卡的动机是一次真实泄漏（2026-11-05 HC-27：一条裸 `grep -r` 把两行凭据值刷进会话）
    和一次真实错判（L-13：把 `models.mode=merge` 读成白名单，判 `minimax-cn/*` 悬空）。
    两者都不是「函数返回值对不对」的问题，而是**哪些字节离开工具进入人的视野**——
    所以断言全部打在真实 stdout、`--json` 输出、落盘报告三个汇上，而不是内部对象。

边界
    全部跑在 tmp_path 造的假 home 里；不读 `~/.hermes`、不读 `~/.openclaw`、不联网。
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys

import pytest

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPT = os.path.join(HUB, "scripts", "config_surface_audit.py")

FAKE_KIMI_KEY = "sk-" + "KIMIAAAAAAAAAAAAAAAAAAAAAAA"
FAKE_MINIMAX_KEY = "sk-" + "MMXXXXXXXXXXXXXXXXXXXXXXXX"
FAKE_SECRET_MARKER = "MARKER-NEVER-LEAVES-TOOL-" + "9e3f7a"


def load_module():
    spec = importlib.util.spec_from_file_location("config_surface_audit", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def assign(name, value, quote=""):
    """夹具里写「变量名=值」的唯一姿势：源码里不出现凭据形态的字面量。"""
    return "%s=%s%s%s\n" % (name, quote, value, quote)


@pytest.fixture
def home(tmp_path):
    """一个最小但形状真实的 home：路由/凭据/生成器/目录噪声四类面各一份。"""
    root = tmp_path / "home"
    oc = root / ".openclaw"
    (oc / "config").mkdir(parents=True)
    scripts = oc / "scripts"
    scripts.mkdir()
    nvm = root / ".nvm/versions/node/v26.0.0/lib/node_modules/openclaw/dist"
    nvm.mkdir(parents=True)

    # 路由面：models.mode=merge，providers 只增量声明 ollama
    (oc / "openclaw.json").write_text(json.dumps({
        "models": {"mode": "merge"},
        "providers": {"ollama": {"type": "local"}},
        "agents": {"defaults": {"model": {
            "primary": "minimax-cn/MiniMax-M2.7",
            "fallbacks": ["bailian/qwen3.5-plus"],
        }}},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # 凭据面：变量名与值同行（这正是裸 grep 会带出值的那一类文件）
    (root / ".hermes").mkdir(parents=True)
    (root / ".hermes/.env").write_text(
        assign("KIMI_API_KEY", FAKE_KIMI_KEY)
        + "# DISABLED 2026-11-05 " + assign("KIMI_API_KEY", FAKE_SECRET_MARKER),
        encoding="utf-8")
    (scripts / "load-env-vars.sh").write_text(
        'export ' + assign("MINIMAX_API_KEY", FAKE_MINIMAX_KEY, quote='"')
        + 'export ' + assign("DEEPSEEK_API_KEY", "PLACEHOLDER-ONLY", quote='"'),
        encoding="utf-8")

    # 内置 provider 目录（安装目录反查的证据源）
    (nvm / "provider-env-vars-a1b2c3.mjs").write_text(
        'const envVars = {\n  "minimax-cn": ["MINIMAX_API_KEY"],\n'
        '  "bailian": ["BAILIAN_API_KEY"],\n};\nexport default envVars;\n',
        encoding="utf-8")

    # ghost writer：会把已裁定摘除的档写回配置文件的生成器
    (scripts / "reset-agents-minimax.sh").write_text(
        "#!/bin/bash\n"
        'cat > "$HOME/.openclaw/config/agents.yaml" <<EOF\n'
        "model:\n"
        '  fallbacks: ["bailian/qwen3.5-plus", "bailian/kimi-k2.5"]\n'
        "EOF\n", encoding="utf-8")

    # 目录/上游噪声：上游模型清单缓存 + vendored 依赖里的同名子串
    (oc / "config/models_dev_cache.json").write_text(json.dumps({
        "models": [{"id": "kimi-k2.5"}, {"id": "minimax-cn/MiniMax-M2.7"}]
    }), encoding="utf-8")
    vendored = root / ".hermes/profiles/engineer/lsp/node_modules/pyright/dist"
    vendored.mkdir(parents=True)
    (vendored / "graphical.pyi").write_text("# def f(kimi: int) -> int: ...\n",
                                            encoding="utf-8")

    # 别名面：已裁定摘除的档留在别名表里 = 一条可被敲中的入口
    (root / ".hermes/config.yaml").write_text(
        "model:\n  default: qwen3.5:9b-64k\n"
        "model_aliases:\n  - local\n  - kimi\n"
        "fallback_providers: []\n", encoding="utf-8")

    # 记录面：留痕用的 markdown
    docs = root / ".openclaw/docs"
    docs.mkdir()
    (docs / "note.md").write_text("2026-11-05 kimi 全厂摘除留痕\n", encoding="utf-8")
    return root


def run(home, *args, expect_rc=0):
    proc = subprocess.run(
        [sys.executable, SCRIPT, "--home", str(home), *args],
        capture_output=True, text=True, check=False)
    assert proc.returncode == expect_rc, proc.stdout + proc.stderr
    return proc


def test_credential_values_never_reach_any_sink(home):
    """RED 主判据：三个汇（stdout / --json / 落盘报告）都不许出现值。"""
    report = home / "out.json"
    sinks = [
        run(home, "--channel", "kimi", "--channel", "minimax").stdout,
        run(home, "--channel", "kimi", "--json").stdout,
        run(home, "--channel", "minimax", "--out", str(report)).stdout
        + report.read_text(encoding="utf-8"),
    ]
    for blob in sinks:
        for secret in (FAKE_KIMI_KEY, FAKE_MINIMAX_KEY, FAKE_SECRET_MARKER):
            assert secret not in blob, "值离开了工具，扫描器本身成了泄漏源"


def test_credential_surface_reports_names_and_state_only(home):
    proc = run(home, "--channel", "kimi", "--json")
    data = json.loads(proc.stdout)
    entries = [e for s in data["surfaces"] if s["surface"] == "credential"
               for e in s["entries"]]
    assert entries, "凭据面必须被盘点到（停用也是一种状态）"
    for e in entries:
        assert set(e) <= {"path", "line", "variable", "state"}
        assert e["variable"] in ("KIMI_API_KEY",)
        assert e["state"] in ("active", "disabled")


def test_merge_mode_with_catalog_evidence_is_valid_not_dangling(home):
    """L-13 的机判化：mode=merge + 安装目录反查到映射 ⇒ 有效引用，不得判悬空。"""
    data = json.loads(run(home, "--channel", "minimax-cn", "--json").stdout)
    refs = [r for s in data["surfaces"] if s["surface"] == "route"
            for r in s["entries"] if r.get("ref")]
    target = [r for r in refs if r["provider"] == "minimax-cn"]
    assert target and target[0]["verdict"] == "valid"
    assert target[0]["evidence"]["models_mode"] == "merge"
    assert target[0]["evidence"]["catalog_env_var"] == "MINIMAX_API_KEY"


def test_catalog_discovery_survives_real_hash_filename(home):
    """真机内置表的文件名带短横，漏掉它就等价于「查过、不存在」。

    fixture 原本用 `provider-env-vars-a1b2c3.mjs`（无短横）于是全绿，而 openclaw 实际
    发布的是 `provider-env-vars-B-QpGHAE.mjs` —— 2026-11-05 真机首跑因此把每一条
    merge 语义下的路由都判成 missing=provider_catalog。
    """
    dist = home / ".nvm/versions/node/v26.0.0/lib/node_modules/openclaw/dist"
    old = dist / "provider-env-vars-a1b2c3.mjs"
    real = dist / "provider-env-vars-B-QpGHAE.mjs"
    real.write_text(old.read_text(encoding="utf-8"), encoding="utf-8")
    old.unlink()
    data = json.loads(run(home, "--channel", "minimax-cn", "--json").stdout)
    refs = [r for s in data["surfaces"] if s["surface"] == "route"
            for r in s["entries"] if r.get("ref")]
    assert refs and all("provider_catalog" not in r["missing_evidence"] for r in refs), refs


def test_mode_inherited_from_app_root_config(home):
    """旁路文件（cli-priority.json 这类）不重复声明 mode：证据要从同根主配置继承并注明来源。"""
    (home / ".openclaw/cli-priority.json").write_text(json.dumps({
        "model_config": {"fallback_chain": ["minimax-cn/MiniMax-M2.7"]},
    }), encoding="utf-8")
    data = json.loads(run(home, "--channel", "minimax-cn", "--json").stdout)
    entry = next(r for s in data["surfaces"] if s["surface"] == "route"
                 for r in s["entries"]
                 if r.get("ref") and r["path"].endswith("cli-priority.json"))
    assert entry["verdict"] == "valid"
    assert entry["evidence"]["mode_source"] == ".openclaw/openclaw.json"
    assert "models_mode" not in entry["missing_evidence"]


def test_report_writer_script_is_not_a_ghost_writer(home):
    """「注释里提到已摘除的档 + cat 一份报告」不是生成器：别把留痕算成要把坏路由写回来。"""
    (home / ".openclaw/scripts/inspect.sh").write_text(
        "#!/bin/bash\n# kimi 已于 2026-11-05 全厂摘除，不再探测\n"
        'cat > "$report_file" <<EOF\nplain\nEOF\n', encoding="utf-8")
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    gen = [e for s in data["surfaces"] if s["surface"] == "generator"
           for e in s["entries"] if e["path"].endswith("inspect.sh")]
    assert not gen
    rec = [e for s in data["surfaces"] if s["surface"] == "record"
           for e in s["entries"] if e["path"].endswith("inspect.sh")]
    assert rec and rec[0]["note"] == "comment-only"


def test_browser_wordlist_is_not_evidence(home):
    """浏览器词库里 "kimi" 是人名/密码词条，命中它只会稀释信号。"""
    words = home / ".config/google-chrome/ZxcvbnData/3"
    words.mkdir(parents=True)
    (words / "female_names.txt").write_text("Kimi\nkimi\n", encoding="utf-8")
    proc = run(home, "--channel", "kimi", "--json")
    data = json.loads(proc.stdout)
    hits = [e for s in data["surfaces"] for e in s["entries"]
            if "ZxcvbnData" in e.get("path", "")]
    assert not hits
    # 目录级剪枝（不进词库目录），所以它连 ignored 都不必出现——判定不依赖它
    assert not any("ZxcvbnData" in e["path"] for e in data["ignored"])


def test_disable_comment_in_config_is_not_a_route(home):
    """停用留痕不是路由：判决面必须干净，留痕进记录面。

    真机首跑把 `.hermes/config.yaml` 里 `fallback_providers:` 下面那行
    `# kimi/kimi31`（人类裁定摘除时写的注释）当成了一条 `unknown` 路由。
    """
    cfg = home / ".hermes/config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8")
                   + "providers:\n  # kimi/kimi31 已按 2026-11-05 裁定摘除\n",
                   encoding="utf-8")
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    routes = [e for s in data["surfaces"] if s["surface"] == "route" for e in s["entries"]]
    assert not [e for e in routes if e["path"].endswith(".hermes/config.yaml")]
    rec = [e for s in data["surfaces"] if s["surface"] == "record"
           for e in s["entries"] if e["path"].endswith("config.yaml")]
    assert rec and rec[0]["note"] == "disabled-comment-in-config"
    assert "kimi" in rec[0]["token"]


def test_missing_catalog_evidence_degrades_to_unknown_not_dangling(tmp_path):
    """两级证据不齐只能 `unknown`——这是「不许再靠猜说它坏」的那条线。"""
    home = tmp_path / "home"
    (home / ".openclaw").mkdir(parents=True)
    (home / ".openclaw/openclaw.json").write_text(json.dumps({
        "models": {"mode": "merge"},
        "providers": {"ollama": {}},
        "agents": {"defaults": {"model": {"primary": "minimax-cn/MiniMax-M2.7"}}},
    }), encoding="utf-8")
    data = json.loads(run(home, "--channel", "minimax-cn", "--json").stdout)
    refs = [r for s in data["surfaces"] if s["surface"] == "route"
            for r in s["entries"] if r.get("ref")]
    assert refs[0]["verdict"] == "unknown"
    assert any("catalog" in x for x in refs[0]["missing_evidence"])


def test_allowlist_mode_without_provider_is_dangling(tmp_path):
    home = tmp_path / "home"
    (home / ".openclaw").mkdir(parents=True)
    nvm = home / ".nvm/versions/node/v1/lib/node_modules/openclaw/dist"
    nvm.mkdir(parents=True)
    (nvm / "provider-env-vars-x.mjs").write_text(
        'const envVars = {"bailian": ["BAILIAN_API_KEY"]};\n', encoding="utf-8")
    (home / ".openclaw/openclaw.json").write_text(json.dumps({
        "models": {"mode": "replace"},
        "providers": {"ollama": {}},
        "agents": {"defaults": {"model": {"primary": "minimax-cn/MiniMax-M2.7"}}},
    }), encoding="utf-8")
    data = json.loads(run(home, "--channel", "minimax-cn", "--json").stdout)
    refs = [r for s in data["surfaces"] if s["surface"] == "route"
            for r in s["entries"] if r.get("ref")]
    assert refs[0]["verdict"] == "dangling"


def test_ghost_writer_is_a_mandatory_surface(home):
    """只报路由不报生成器 = 漏检（R11 新增项，事故实例见 `12` §10）。"""
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    gen = next(s for s in data["surfaces"] if s["surface"] == "generator")
    hits = [e for e in gen["entries"] if "kimi" in json.dumps(e)]
    assert hits, "生成器把已摘除的档写回，必须报出来"
    assert any(h["path"].endswith("reset-agents-minimax.sh") for h in hits)
    assert all("line" in h for h in hits)


def test_catalog_and_vendored_noise_are_not_counted_as_routes(home):
    """命中面 ≠ 意图面：上游清单缓存与 vendored 依赖里的同名子串不是路由。"""
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    route_paths = [e["path"] for s in data["surfaces"] if s["surface"] == "route"
                   for e in s["entries"]]
    assert not any("models_dev_cache" in p for p in route_paths)
    assert not any("node_modules" in p for p in route_paths)
    noise = json.dumps(data["ignored"])
    assert "models_dev_cache.json" in noise


def test_cross_source_refs_are_not_merged_into_one_conclusion(home):
    """`minimax/MiniMax-M2.5` 与 `minimax-cn/*` 是两个 provider id，不得并成一条。"""
    (home / ".config/opencode").mkdir(parents=True, exist_ok=True)
    (home / ".config/opencode/opencode.json").write_text(json.dumps({
        "provider": {"minimax": {"options": {"model": "MiniMax-M2.5"}}},
        "model": "minimax/MiniMax-M2.5",
    }), encoding="utf-8")
    data = json.loads(run(home, "--channel", "minimax", "--json").stdout)
    pairs = {(r["provider"], r["ref"])
             for s in data["surfaces"] if s["surface"] == "route"
             for r in s["entries"] if r.get("ref")}
    providers = {p for p, _ in pairs}
    assert "minimax-cn" in providers
    assert "minimax" in providers


def test_disable_flag_is_print_only(home):
    before = {str(p): (p.stat().st_size,
                        p.read_bytes() if p.stat().st_size < 4096 else b"")
              for p in home.rglob("*") if p.is_file()}
    proc = run(home, "--channel", "kimi", "--disable")
    assert "PRINT ONLY" in proc.stdout
    after = {str(p): (p.stat().st_size,
                       p.read_bytes() if p.stat().st_size < 4096 else b"")
             for p in home.rglob("*") if p.is_file()}
    assert before == after, "--disable 不得改任何文件"


def test_self_gate_fires_when_a_value_would_escape(home):
    """自门禁要有牙齿：绕过脱敏直接渲染值，必须被拦下并非零退出。"""
    mod = load_module()
    leaks = mod.self_gate(f"x = {FAKE_MINIMAX_KEY}")
    assert leaks, "自门禁对凭据形态必须命中"
    assert FAKE_MINIMAX_KEY not in json.dumps(leaks)


def test_alias_surface_pins_leftover_names(home):
    """别名是第二条入口：路由删干净了但别名还在，照样能敲到失效档。"""
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    alias = next(s for s in data["surfaces"] if s["surface"] == "alias")
    hits = [e for e in alias["entries"] if e["token"] == "kimi"]
    assert hits and hits[0]["path"].endswith(".hermes/config.yaml")
    assert "line" in hits[0]


def test_record_surface_is_informational_not_a_route(home):
    data = json.loads(run(home, "--channel", "kimi", "--json").stdout)
    rec = next(s for s in data["surfaces"] if s["surface"] == "record")
    assert any(e["path"].endswith("note.md") for e in rec["entries"])
    route_paths = json.dumps([e["path"] for s in data["surfaces"]
                              if s["surface"] == "route" for e in s["entries"]])
    assert "note.md" not in route_paths

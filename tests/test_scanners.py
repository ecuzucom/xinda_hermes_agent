"""发布前两道闸的自证用例：扫描器既不能是摆设，也不能把命中值打印出来。

为什么要钉这两条（scripts/check_secrets.py 顶部写的就是同一口径）：
  * **不是摆设**：规则写错的扫描器永远输出 "0 命中"，比没跑还让人安心；
  * **不回显值**：报告会贴进 PR / 聊天 / CI 日志，一条真值出现在报告里就完成了一次泄露。

夹具里的凭据与私有路径形态都是**拼出来的**（前缀 + 分段后缀），所以这个仓库
自己扫不出自己 —— 最后两组用例拿本仓真目录跑两道闸来证明这点。
"""
from __future__ import annotations

import importlib.util
import json
import os

import pytest

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
# 本仓自己该过闸的目录（不含运行现场 state/.demo，也不含别人的实验产物）
OWN_DIRS = ("agentops_hub", "bin", "docs", "evals", "examples", "gate",
            "policies", "schemas", "scripts", "systemd", "templates", "tests")
OWN_FILES = ("LICENSE", "NOTICE", "README.md", "CONTRIBUTING.md",
             "pyproject.toml", ".gitignore", "selfupdate.yaml")


def _load_script(name: str):
    path = os.path.join(HUB, "scripts", name + ".py")
    spec = importlib.util.spec_from_file_location("sc_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def secrets():
    return _load_script("check_secrets")


@pytest.fixture(scope="module")
def secret_scan():
    return _load_script("secret_scan")


@pytest.fixture(scope="module")
def privacy():
    return _load_script("check_privacy")


@pytest.fixture
def clean_dir(tmp_path):
    """一个刻意"干净"的目录：通用占位路径 + 散文，没有任何凭据形态。"""
    d = tmp_path / "clean"
    d.mkdir()
    (d / "README.md").write_text(
        "# 演示\n\n运行 `make gate`，日志在 /var/log/agent.log，"
        "配置在 /srv/work/demo/app/config.yaml。\n", encoding="utf-8")
    return str(d)


# ── 拼出来的夹具形态（源码里不出现任何连续可被正则吃掉的串）───────────
def aws_like() -> str:
    return "AKIA" + "Q7EX" + "AMP" + "LE5K" + "3NVPZ"     # AKIA + 16 位大写


def github_like() -> str:
    return "ghp_" + "Ab1" * 8                             # 24 位随机后缀


def key_block() -> str:
    return "-----BEGIN " + "RSA " + "PRIVATE KEY-----"


def url_creds() -> str:
    return "postgres" + "://" + "svc_admin" + ":" + "Passw0rd123" + "@db-01"


# ── 1. 不是摆设：每一类形态都得被吃掉 ──────────────────────────────
@pytest.mark.parametrize("build,rule", [
    (lambda: "aws_key = '" + aws_like() + "'", "aws-access-key-id"),
    (lambda: "token: " + github_like(), "github-token"),
    (lambda: key_block(), "private-key-block"),
    (lambda: "uri = '" + url_creds() + "/app'", "credentials-in-url"),
    (lambda: "api_key = \"SuperSecret123\"", "secret-assignment"),
])
def test_scanner_detects_each_shape(tmp_path, secrets, capsys, build, rule):
    (tmp_path / "config.yaml").write_text(build() + "\n", encoding="utf-8")
    code = secrets.main([str(tmp_path), "--json"])
    assert code == 1, "有命中必须返回 1（发布阻断）"
    payload = json.loads(capsys.readouterr().out)
    assert rule in payload["by_rule"], payload["by_rule"]
    assert payload["count"] >= 1


def test_scanner_reports_position_not_value(tmp_path, secrets, capsys):
    """掩码在打印之前执行：命中值不存在任何进入输出的路径。"""
    planted = aws_like()
    (tmp_path / "leaked.env").write_text(f"KEY={planted}\n", encoding="utf-8")
    assert secrets.main([str(tmp_path)]) == 1
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert planted not in blob
    assert "len=" in blob and planted[:2] in blob          # 只留前缀与长度


def test_scanner_high_only_drops_general_rules(tmp_path, secrets, capsys):
    (tmp_path / "a.py").write_text("api_key = \"SuperSecret123\"\n",
                                   encoding="utf-8")
    (tmp_path / "b.sh").write_text("export GITHUB=" + github_like() + "\n",
                                   encoding="utf-8")
    assert secrets.main([str(tmp_path), "--json"]) == 1
    all_rules = set(json.loads(capsys.readouterr().out)["by_rule"])
    assert "secret-assignment" in all_rules
    assert secrets.main([str(tmp_path), "--json", "--high-only"]) == 1
    high = set(json.loads(capsys.readouterr().out)["by_rule"])
    assert "secret-assignment" not in high and "github-token" in high


def test_scanner_fail_zero_proves_rules_run(clean_dir, secrets, capsys):
    """--fail-zero：干净目录也判失败，自检时用它证明规则真的在跑。"""
    assert secrets.main([clean_dir]) == 0
    capsys.readouterr()
    assert secrets.main([clean_dir, "--fail-zero"]) == 1


def test_scanner_skips_binary_and_respects_exclude(tmp_path, secrets, capsys):
    (tmp_path / "blob.bin").write_bytes(b"\x00" + aws_like().encode() + b"\x00")
    (tmp_path / "vendor.py").write_text("k = '" + aws_like() + "'",
                                        encoding="utf-8")
    assert secrets.main([str(tmp_path), "--exclude", "vendor"]) == 0
    capsys.readouterr()
    assert secrets.main([str(tmp_path)]) == 1
    assert "aws-access-key-id" in capsys.readouterr().out


def test_scanner_exit_codes(tmp_path, secrets, clean_dir):
    assert secrets.main([str(tmp_path / "nope")]) == 3            # 目录不存在
    with pytest.raises(SystemExit):
        secrets.main([clean_dir, "--max-file-kb", "abc"])         # 参数错误


# ── 1b. all_gate 第一联的 OpenAI 形态判据：误判与牙齿必须同时成立 ────
def openai_like() -> str:
    return "sk-" + "aZ3" + "Q7xR" + "9mKp" + "Ls2t" + "Vb4n"   # 无边界的 20 位随机体


def test_secret_scan_tooth_still_catches_a_key_shape(tmp_path, secret_scan, capsys):
    """收紧误判不许把牙拔掉：真 key 形状（`sk-` 紧跟随机体）必须仍判红。"""
    (tmp_path / "env.txt").write_text("OPENAI_KEY=" + openai_like() + "\n",
                                      encoding="utf-8")
    assert secret_scan.main(str(tmp_path)) == 1
    assert "OpenAI 形态 key" in capsys.readouterr().out


def test_secret_scan_skips_prefixed_key_shapes(tmp_path, secret_scan, capsys):
    """`sk-proj-…` 这类带段前缀的真实形态也在检出面内。"""
    (tmp_path / "env.txt").write_text("key: " + "sk-" + "proj-" +
                                      "aZ3Q7xR9mKpLs2tVb4nYw6" + "\n",
                                      encoding="utf-8")
    assert secret_scan.main(str(tmp_path)) == 1
    assert "OpenAI 形态 key" in capsys.readouterr().out


@pytest.mark.parametrize("prose", [
    "规范真源：docs/14-task" + "-dispatch-and-execution-view.md（FR-D 下发）。",
    "入口在 task" + "-scheduler 里，不是凭据。",
])
def test_secret_scan_not_fired_by_hyphenated_words(tmp_path, secret_scan, capsys,
                                                   prose):
    """连字符复合词里的 `sk-` 不是 key：散文引用文档名不得让第一联红（FC-46）。"""
    (tmp_path / "note.md").write_text(prose + "\n", encoding="utf-8")
    assert secret_scan.main(str(tmp_path)) == 0, capsys.readouterr().out



def test_privacy_detects_local_shapes(tmp_path, privacy, capsys):
    home = "/" + "home" + "/" + "qia" + "nli"
    host = "build-07" + "." + "corp"
    addr = "10" + "." + "42" + "." + "7" + "." + "19"
    lines = [f"cd {home}/proj/widget && make",
             f"ssh deploy@{host}",
             f"registry {addr}:5000/widget",
             url_creds()]
    (tmp_path / "notes.md").write_text("\n".join(lines) + "\n",
                                       encoding="utf-8")
    assert privacy.main([str(tmp_path), "--username", "qia" + "nli",
                         "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    fired = set(payload["by_rule"])
    assert {"local-home-path", "internal-hostname", "rfc1918-address",
            "datastore-uri", "ssh-target"} <= fired, payload["by_rule"]
    for leak in (home, host, addr, url_creds()):
        assert leak not in json.dumps(payload), "命中内容不许进报告"


def test_privacy_flags_username_only_when_told(tmp_path, privacy, capsys):
    name = "qi" + "anli"
    (tmp_path / "run.sh").write_text(f"ssh {name}@build\n", encoding="utf-8")
    privacy.main([str(tmp_path), "--json"])
    without = json.loads(capsys.readouterr().out)
    privacy.main([str(tmp_path), "--username", name, "--json"])
    withname = json.loads(capsys.readouterr().out)
    assert "ssh-target" in without["by_rule"]
    assert "local-username" not in without["by_rule"]
    assert "local-username" in withname["by_rule"]
    assert name not in json.dumps(withname)


def test_privacy_allows_generic_placeholders(tmp_path, privacy):
    """示例里本来就该出现的通用路径不算私有信息。"""
    ok = ("/" + "srv" + "/work/demo/app\n" + "/" + "var" + "/log/agent.log\n"
          + "/" + "tmp" + "/" + "agentops-demo/x\n")
    (tmp_path / "doc.md").write_text(ok, encoding="utf-8")
    assert privacy.main([str(tmp_path)]) == 0


def test_privacy_allow_rule_can_disable_a_rule(tmp_path, privacy, capsys):
    (tmp_path / "x.md").write_text("192" + "." + "168" + "." + "1" + "." + "9\n",
                                   encoding="utf-8")
    assert privacy.main([str(tmp_path)]) == 1
    capsys.readouterr()
    assert privacy.main([str(tmp_path), "--allow-rule", "rfc1918-address",
                         "--json"]) == 0


# ── 3. 本仓自证：自己的目录必须两道闸全绿 ─────────────────────────
@pytest.mark.parametrize("sub", OWN_DIRS + OWN_FILES)
def test_this_repo_passes_its_own_gates(sub, secrets, privacy, capsys):
    """文档与夹具里若混进本机路径 / 账号名 / 凭据形态，这里就会红。"""
    target = os.path.join(HUB, sub)
    if not os.path.exists(target):
        pytest.skip(f"{sub} 尚未落地")
    capsys.readouterr()
    assert secrets.main([target]) == 0, "位置与规则名见上方输出（值已掩码）"
    assert privacy.main([target]) == 0, "位置与类别见上方输出（内容已掩码）"


def test_rule_tables_are_not_hollowed_out(secrets, privacy):
    """规则表被清空/削弱时，扫描器会"永远绿"——这条用例把它钉在位。"""
    assert len(secrets.RULES) >= 10
    assert len(privacy.RULES) >= 8
    assert set(dict(privacy.RULES)) >= {"local-home-path", "internal-hostname",
                                        "rfc1918-address", "datastore-uri"}
    assert secrets.LOW_CONFIDENCE <= set(r[0] for r in secrets.RULES)

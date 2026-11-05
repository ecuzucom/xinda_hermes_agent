"""ollama 调优安装器的守卫用例（钉住 2026-11-05 那条"文档态调优从未生效"的教训）。

为什么要在 CI 里钉一个 bash 安装脚本
    <ws>/ollama-tuning.conf 写于 2026-10-31，但 /etc/systemd/system/ollama.service.d/
    一直不存在 —— 没有安装动作的调优等于没有调优。而安装动作里唯一有破坏性的一步是
    `systemctl restart ollama`：本机所有角色 profile 都指向 127.0.0.1:11434，
    重启会当场打断在飞推理，失败计入 failure-limit（连 2 次即自动 block 卡）。
    所以这个脚本的全部价值就是"什么时候不许 restart"，而这条判据必须可回归。

口径来源
    与 scripts/install_ollama_tuning.sh 顶部注释一致：默认有在飞泳道就拒绝重启；
    --force 才越过；--check 只报告；--no-restart 装完不重启。

边界
    全部在 tmp_path 里跑，hermes/systemctl/curl/id 都是桩；唯一碰 /etc 的用例
    拿非 root 的 id 桩触发前置失败，本机没有 root，路径也不可能被真写进去。
"""
from __future__ import annotations

import os
import subprocess

import pytest

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTALLER = os.path.join(HUB, "scripts", "install_ollama_tuning.sh")

NEED_VARS = [
    "OLLAMA_KEEP_ALIVE", "OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE",
    "OLLAMA_NUM_PARALLEL", "OLLAMA_MAX_LOADED_MODELS", "CUDA_VISIBLE_DEVICES",
    "OLLAMA_MAX_QUEUE",
]


def _stub(bin_dir, name, body):
    path = os.path.join(str(bin_dir), name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env bash\n" + body)
    os.chmod(path, 0o755)


@pytest.fixture()
def env(tmp_path):
    """把 hermes/systemctl/curl/id 换成可记账的桩，安装目标挪出 /etc。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    src = tmp_path / "tuning.conf"
    src.write_text(
        "[Service]\n" + "".join(f'Environment="{v}=stub"\n' for v in NEED_VARS),
        encoding="utf-8")
    target = tmp_path / "dropin"
    log = tmp_path / "calls.log"

    _stub(bin_dir, "hermes", """
case "$*" in
  *stats*) echo "  running  ${STUB_RUNNING:-0}" ;;
  *list*)  echo "* t_deadbeef  running   engineer   stub card" ;;
  *)       echo "Board: stub" ;;
esac
exit 0
""")
    _stub(bin_dir, "systemctl", """
echo "systemctl $*" >> "$STUB_CALLS"
case "$*" in
  *show*)
    printf 'Environment='
    sed -n 's/Environment="\\([^"]*\\)"/\\1/p' "$SRC_FILE" | tr '\\n' ' '
    echo
    ;;
esac
exit 0
""")
    _stub(bin_dir, "curl", 'echo "curl $*" >> "$STUB_CALLS"; exit 0')
    _stub(bin_dir, "id", 'echo 0')
    return {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": os.environ.get("HOME", "/root"),
        "OLLAMA_TUNING_SRC": str(src),
        "OLLAMA_TUNING_DIR": str(target),
        "OLLAMA_TUNING_BOARDS": "stub-board",
        "STUB_RUNNING": "1",
        "STUB_CALLS": str(log),
        "SRC_FILE": str(src),
        "_STUB_BIN": str(bin_dir),
    }


def _run(env, *args):
    return subprocess.run(["bash", INSTALLER, *args],
                          capture_output=True, text=True, timeout=60, env=env)


def _dst(env):
    return os.path.join(env["OLLAMA_TUNING_DIR"], "tuning.conf")


def _calls(env):
    path = env["STUB_CALLS"]
    return open(path, encoding="utf-8").read() if os.path.exists(path) else ""


# --------------------------------------------------------------- --check：只报告

def test_check_reports_and_writes_nothing(env):
    """--check 是决策入口，必须报出泳道数，且既不写文件也不碰 systemctl。"""
    result = _run(env, "--check")
    assert result.returncode == 0, result.stderr
    line = [ln for ln in result.stdout.splitlines()
            if ln.startswith("OLLAMA_TUNING_CHECK")]
    assert line, result.stdout
    assert "src_ok=1" in line[0]
    assert "unit_installed=0" in line[0]
    assert "running_lanes=1" in line[0]
    assert not os.path.exists(_dst(env))
    assert _calls(env) == ""


def test_check_flags_missing_env_var_in_source(env):
    """源文件缺任何一个 OLLAMA_* 就硬失败，并点名缺哪个（不许默默装半套）。"""
    src = env["OLLAMA_TUNING_SRC"]
    kept = [ln for ln in open(src, encoding="utf-8") if "OLLAMA_MAX_QUEUE" not in ln]
    open(src, "w", encoding="utf-8").write("".join(kept))
    result = _run(env, "--check")
    assert result.returncode == 2
    assert "OLLAMA_TUNING_FAIL" in result.stderr
    assert "OLLAMA_MAX_QUEUE" in result.stderr


# ----------------------------------------------------------- 守卫：在飞不许重启

def test_busy_lanes_block_restart_by_default(env):
    """有卡在飞时默认拒绝重启（退出码 3），并先把会被打断的卡打出来。"""
    result = _run(env)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "running=1" in result.stdout          # 泳道清单可见
    assert "restart" not in _calls(env)
    assert not os.path.exists(_dst(env))         # 拒绝时就一步都不该做


def test_force_overrides_the_guard(env):
    """--force 是人给的越权闸：装了、也重起了，且重启后有复算。"""
    result = _run(env, "--force")
    assert result.returncode == 0, result.stderr
    assert "systemctl restart ollama" in _calls(env)
    assert os.path.exists(_dst(env))
    assert "OLLAMA_TUNING_OK" in result.stdout


def test_no_restart_installs_while_lanes_are_busy(env):
    """--no-restart 不改运行时，打断不了任何泳道 —— 它不该被在飞守卫拦住。

    这条是 2026-11-05 实测踩出来的：默认 4 条泳道在飞时"想先把文件装上、
    等空闲再重启"是正当诉求，被守卫判成 3 就等于把安装窗口推到没人执行的下一次。
    """
    result = _run(env, "--no-restart")
    assert result.returncode == 0, result.stderr
    assert os.path.exists(_dst(env))
    assert "systemctl daemon-reload" in _calls(env)
    assert "restart" not in _calls(env)
    assert "restarted=0" in result.stdout


def test_idle_lanes_install_and_restart(env):
    env["STUB_RUNNING"] = "0"
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert "systemctl restart ollama" in _calls(env)
    assert "OLLAMA_TUNING_OK" in result.stdout


def test_existing_dropin_is_backed_up(env):
    """目标已存在时先备份：别覆盖别人手工调过的值（同 HC-07 的不静默口径）。"""
    os.makedirs(env["OLLAMA_TUNING_DIR"], exist_ok=True)
    with open(_dst(env), "w", encoding="utf-8") as fh:
        fh.write('[Service]\nEnvironment="OLLAMA_NUM_PARALLEL=8"\n')
    env["STUB_RUNNING"] = "0"
    result = _run(env, "--no-restart")
    assert result.returncode == 0, result.stderr
    assert "BACKUP" in result.stdout
    backups = [f for f in os.listdir(env["OLLAMA_TUNING_DIR"])
               if f.startswith("tuning.conf.bak-")]
    assert backups, result.stdout
    assert "OLLAMA_NUM_PARALLEL=8" in open(
        os.path.join(env["OLLAMA_TUNING_DIR"], backups[0]), encoding="utf-8").read()


def test_writing_to_etc_without_root_is_told_to_use_sudo(env):
    """目标在 /etc 下而非 root 时，要拿到一句可执行提示，而不是 Permission denied 栈。"""
    _stub(env["_STUB_BIN"], "id", 'echo 1000')
    env["OLLAMA_TUNING_DIR"] = "/etc/systemd/system/ollama.service.d"
    result = _run(env, "--no-restart")
    assert result.returncode == 2
    assert "sudo" in result.stderr

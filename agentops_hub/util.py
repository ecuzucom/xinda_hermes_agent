"""agentops_hub 公共助手：路径、YAML/JSON/JSONL 读写、git 子进程封装。

设计口径与 inspect_robot_ws_lessons/agentops/paths.py 一致：
    * 纯标准库 + pyyaml + jsonschema，缺依赖硬失败，不静默跳过；
    * 原子写（tmp + replace），半截文件会让消费方读成"没数据"；
    * 不 import 任何 ROS / MCP / LLM SDK —— 治理层必须能在无 GPU 机器上跑。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile


def hub_root() -> str:
    """hub 根：优先 AGENTOPS_HUB 环境变量（systemd/CI 注入），否则由本文件回推。"""
    env = os.environ.get("AGENTOPS_HUB")
    if env:
        return os.path.abspath(env)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def hub_source() -> str:
    """根是被**显式钉住**的（env）还是**猜出来的**（本文件位置）——写入口只认前者。

    空串按「没钉」处理：`AGENTOPS_HUB=` 在 shell 里太容易打出来，把它当显式指定
    等于给假显式留后门。
    """
    return "env" if os.environ.get("AGENTOPS_HUB") else "derived"


class HubRootUnpinned(RuntimeError):
    """hub 根只能由本文件位置回推 ⇒ 换一个检出就换一个控制面，此时拒绝写。"""


def require_explicit_hub(action: str) -> str:
    """写路径的前置：根必须显式。返回根，否则抛并说明本来会落到哪。

    为什么必须有这件闸（2026-11-06 实测，见 `docs/12` §12.3）：两份中枢的
    `hub_root()` 是同一段码，但各自回推出**自己**的根，而两个根的 `projects.yaml`
    一边三条战线 `enabled: false`、一边两条 `enabled: true`。同一条
    `python3 -m agentops_hub.loop …` 因此静默落到不同控制面，而 `plan.load()`
    只会「成功」——站错目录写台账不报错，只在事后发现卡进了一个不参与派发的哑仓。
    """
    root = hub_root()
    if hub_source() == "env":
        return root
    raise HubRootUnpinned(
        f"HUB_ROOT_UNPINNED: {action} 需要显式的 hub 根；当前 AGENTOPS_HUB 未设置，"
        f"只能由本文件位置回推出 {root}（换目录=换控制面）。"
        f"确认要写这棵树请先 export AGENTOPS_HUB={root} 再重跑。")


HUB = hub_root()
STATE = os.path.join(HUB, "state")


def p(*parts: str) -> str:
    return os.path.join(HUB, *parts)


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def load_yaml(path: str, required: bool = True) -> dict:
    """读 YAML；缺文件时 required=True 直接抛，不返回空字典假装"没配置"。"""
    import yaml
    if not os.path.exists(path):
        if required:
            raise FileNotFoundError(path)
        return {}
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return {} if data is None else data


def dump_yaml(path: str, data) -> None:
    import yaml

    class Dumper(yaml.SafeDumper):
        def increase_indent(self, flow=False, indentless=False):
            # 序列项必须缩进（"  - id:"），plan.set_status 的行级正则依赖它
            return super().increase_indent(flow, False)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.dump(data, fh, Dumper=Dumper, allow_unicode=True,
                      sort_keys=False, default_flow_style=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def validate(data, schema: dict, label: str) -> None:
    """jsonschema 校验；失败时把第一条错误位置写清楚。"""
    import jsonschema
    try:
        jsonschema.validate(instance=data, schema=schema)
    except jsonschema.ValidationError as exc:
        where = "/".join(str(x) for x in exc.absolute_path) or "<root>"
        raise ValueError(f"{label} 契约校验失败 @ {where}: {exc.message}") from exc


def load_schema(name: str) -> dict:
    with open(p("schemas", name), encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def append_jsonl(path: str, obj) -> None:
    """追加一行 JSONL；单行 write + flush，行级原子（行长 < 64KB 场景）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()


def read_jsonl(path: str) -> tuple[list, int]:
    """读 JSONL；坏行跳过并计数（现场日志被截断时不能整份读不出来）。"""
    rows, bad = [], 0
    if not os.path.exists(path):
        return rows, bad
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                bad += 1
    return rows, bad


def git(repo: str, *args: str, check: bool = True) -> str:
    # core.quotepath=false：中文路径不被八进制转义（守卫/越权检查按真名匹配）
    proc = subprocess.run(["git", "-C", repo, "-c", "core.quotepath=false",
                           *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {proc.stderr.strip()}")
    return proc.stdout


def head_sha(repo: str) -> str:
    proc = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                          capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def run_cmd(cmd: list[str] | str, cwd: str | None = None,
            timeout: int = 600, env: dict | None = None) -> dict:
    """跑一条门禁/重载命令，返回 {cmd, exit, stdout, stderr}；超时按 exit=124。"""
    import time
    merged = dict(os.environ)
    if env:
        merged.update(env)
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str),
                              capture_output=True, text=True,
                              timeout=timeout, env=merged)
        return {"cmd": cmd, "exit": proc.returncode,
                "stdout": (proc.stdout or "")[-8000:],
                "stderr": (proc.stderr or "")[-4000:],
                "elapsed": round(time.time() - started, 2)}
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "exit": 124, "stdout": "",
                "stderr": f"timeout after {timeout}s",
                "elapsed": round(time.time() - started, 2)}
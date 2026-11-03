"""agentops 公共助手：仓库根、YAML/JSON 读写、可选依赖的 fail-fast。

为什么单独一层
    guard/loop/memory/report 都要“读仓库里的 yaml、写 data/logs 下的 jsonl”，
    这些路径一旦散落在各模块就会漂（例如有人把 data/logs 写成 logs）。
    统一在这里解析一次，测试只需断言这一处。

边界
    * 纯标准库 + pyyaml（本仓 CI 必装）；jsonschema 是可选加速项，缺了就按
      “契约无法校验”硬失败（D7：不静默跳过）。
    * 不导入 rclpy，不读写任何控制话题。
"""
import json
import os
import tempfile


def repo_root():
    """仓库根：优先 INSPECT_WS（CI/容器统一注入），否则由本文件位置回推。"""
    env = os.environ.get("INSPECT_WS")
    if env:
        return os.path.abspath(env)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


WS = repo_root()
LOG_DIR = os.path.join(WS, "data", "logs")
TEAM_DIR = os.path.join(LOG_DIR, "team")


def p(*parts):
    """仓库内路径拼接（避免各处重复写 os.path.join(WS, ...)）。"""
    return os.path.join(WS, *parts)


def rel(path):
    """仓内相对路径；仓外路径原样返回（日志里不要出现绝对路径泄漏）。"""
    try:
        return os.path.relpath(path, WS)
    except ValueError:  # Windows 跨盘
        return path


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def load_yaml(path, required=True):
    """读 YAML；缺文件时 required=True 直接抛，不返回空字典假装“没配置”。"""
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - CI/容器都装了 pyyaml
        raise RuntimeError(
            "缺少 pyyaml；装它: pip install -r requirements/test.txt") from exc
    if not os.path.exists(path):
        if required:
            raise FileNotFoundError(path)
        return {}
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return {} if data is None else data


def require_jsonschema():
    """返回 jsonschema 模块；缺依赖时硬失败并给出安装命令（D7）。"""
    try:
        import jsonschema  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "缺少 jsonschema（契约校验依赖）；装它: "
            "pip install -r requirements/test.txt") from exc
    return jsonschema


def validate(data, schema, label):
    """按 schema 校验；失败时把第一条错误写清楚（只看“invalid”无法定位）。"""
    jsonschema = require_jsonschema()
    try:
        jsonschema.validate(instance=data, schema=schema)
    except jsonschema.ValidationError as exc:
        where = "/".join(str(x) for x in exc.absolute_path) or "<root>"
        raise ValueError(f"{label} 契约校验失败 @ {where}: {exc.message}") from exc


def write_json(path, obj):
    """原子写 JSON（tmp + replace）：半截文件会让消费方读成“没数据”。"""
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


def append_jsonl(path, obj):
    """追加一行 JSONL：复用 insp_common 的轮转（10MB×5），不另造第二套写盘。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    src = os.path.join(WS, "src", "insp_common")
    import sys
    if src not in sys.path:
        sys.path.insert(0, src)
    from insp_common.jsonl import append_jsonl as _append  # noqa: PLC0415
    return _append(path, obj)


def read_jsonl(path):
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

"""会话源发现的两条健壮性判据（依据 openclaw-legion 现场实测形态，见 docs/17）。

① 控制文件（`.jsonl.lock` / `.jsonl.tmp`）不是转录：openclaw 源的 glob 以 `*` 收尾，
   会把它们收进采集面，解析器逐行读不到 JSON 就静默跳过 ⇒ 产出空事件幻影会话。
② 同一会话 id 的逐字节相同快照只采一份：本机 `~/.openclaw/agents/main/sessions/` 实测
   同一 sid 有 `…jsonl.reset.21-11-58` 与 `…jsonl.reset.21-14-30` 两份 5,303,762B / 2,723
   行的相同内容，而 session_key 取文件名（含改名后缀），两份各成一条会话 ⇒ 轮次、工具
   调用、错误全部翻倍进分母。大小不同的两份是同一会话的不同时期，不许折叠。
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from hermes_board import sources as src  # noqa: E402

SID = "4515a23e-2526-4a5c-8bf2-a954df1d0ce1"


def _openclaw_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    sess = home / ".openclaw/agents/main/sessions"
    sess.mkdir(parents=True)
    old_home = src.HOME
    monkeypatch.setattr(src, "HOME", home)
    for spec in src.SOURCES.values():
        monkeypatch.setitem(spec, "roots",
                            [home / str(r).split(str(old_home) + "/", 1)[-1]
                             for r in spec["roots"]])
    return sess


def _write(path: Path, lines: int, when: float) -> None:
    body = "".join('{"type":"message","message":{"role":"user","content":"x%d"}}\n'
                   % i for i in range(lines))
    path.write_text('{"type":"session","version":3,"id":"%s","cwd":"/w","timestamp":1}\n'
                    % path.name.split(".jsonl")[0] + body, encoding="utf-8")
    os.utime(path, (when, when))


def test_control_files_are_never_discovered(tmp_path, monkeypatch):
    sess = _openclaw_home(tmp_path, monkeypatch)
    _write(sess / f"{SID}.jsonl", 3, time.time())
    # 这两个是现场实测存在的形态：`.jsonl.lock` 内含 pid，`.jsonl.tmp` 是写入中的残件
    (sess / f"{SID}.jsonl.lock").write_text('{"pid":56039,"createdAt":1}\n', encoding="utf-8")
    _write(sess / f"{SID}.jsonl.tmp", 1, time.time())

    found = [f.path.name for f in src.discover(clis=["openclaw"])]
    assert found == [f"{SID}.jsonl"], f"控制文件被当会话采集: {found}"


def test_identical_snapshot_of_same_session_is_folded(tmp_path, monkeypatch):
    sess = _openclaw_home(tmp_path, monkeypatch)
    now = time.time()
    _write(sess / f"{SID}.jsonl.reset.2026-03-23T21-11-58.820Z", 5, now - 400)
    _write(sess / f"{SID}.jsonl.reset.2026-03-23T21-14-30.415Z", 5, now - 100)

    rows = src.discover(clis=["openclaw"])
    assert len(rows) == 1, f"同一会话的相同快照被算成 {len(rows)} 条会话"
    assert rows[0].path.name.endswith("21-14-30.415Z"), "留下的应当是最新那份"
    assert "duplicate_snapshot=2" in rows[0].warnings, "折叠必须留痕，不许静默少采"


def test_different_size_snapshots_are_both_kept(tmp_path, monkeypatch):
    """大小不同＝同一会话的不同时期，旧的更短但那段历史只在旧的里；不许折叠。"""
    sess = _openclaw_home(tmp_path, monkeypatch)
    now = time.time()
    _write(sess / f"{SID}.jsonl.deleted.2026-02-26T23-54-49", 2, now - 400)
    _write(sess / f"{SID}.jsonl.deleted.2026-03-01T08-00-00", 6, now - 100)

    rows = src.discover(clis=["openclaw"])
    assert len(rows) == 2
    assert all(not any(w.startswith("duplicate_snapshot") for w in r.warnings)
               for r in rows)


def test_other_sessions_with_same_size_are_not_folded(tmp_path, monkeypatch):
    """折叠的键是 (会话 id, 大小)，不是大小：两个不同会话恰好等大时都必须留下。"""
    sess = _openclaw_home(tmp_path, monkeypatch)
    now = time.time()
    _write(sess / "aaaaaaaa-1111.jsonl", 4, now - 400)
    _write(sess / "bbbbbbbb-2222.jsonl", 4, now - 100)

    rows = src.discover(clis=["openclaw"])
    assert len(rows) == 2


def test_transcript_key_strips_rename_suffixes():
    assert src.transcript_key(Path(f"/x/{SID}.jsonl")) == SID
    assert src.transcript_key(Path(f"/x/{SID}.jsonl.reset.2026-03-23T21-11-58.820Z")) == SID
    assert src.transcript_key(Path("/x/history.jsonl")) == "history"
    assert src.transcript_key(Path("/x/opencode.db")) == ""


def test_control_suffix_recognition():
    assert src.is_control_file(Path("/x/a.jsonl.lock")) is True
    assert src.is_control_file(Path("/x/a.jsonl.TMP")) is True
    assert src.is_control_file(Path("/x/a.jsonl")) is False
    assert src.is_control_file(Path("/x/a.jsonl.deleted.2026-02-26")) is False

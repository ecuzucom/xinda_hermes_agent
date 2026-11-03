"""staged_load 守卫单测：正常/超载/坏环境三态（FC-05 acceptance）。"""
import os
import subprocess

from agentops.checks import staged_load


def _repo(tmp_path):
    git = lambda *a: subprocess.run(["git", *a], cwd=str(tmp_path),
                                    capture_output=True, text=True,
                                    env=dict(os.environ,
                                             GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                             GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"),
                                    check=True)
    git("init", "-q")
    return tmp_path, git


def _stage(tmp_path, git, n):
    for i in range(n):
        p = tmp_path / f"f{i}.txt"
        p.write_text("x\n")
        git("add", str(p))


def test_ok_under_threshold(tmp_path):
    repo, git = _repo(tmp_path)
    _stage(repo, git, 2)
    assert staged_load.verdict(str(repo), threshold=200)["overloaded"] is False
    assert staged_load.main([str(repo)]) == 0


def test_blocked_over_threshold(tmp_path):
    repo, git = _repo(tmp_path)
    _stage(repo, git, 3)
    result = staged_load.verdict(str(repo), threshold=2)
    assert result["overloaded"] is True and result["staged"] == 3
    assert staged_load.main([str(repo), "--threshold", "2"]) == 2


def test_env_error_not_a_repo(tmp_path):
    assert staged_load.main([str(tmp_path / "nope")]) == 3

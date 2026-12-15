"""Isolated repositories only. No live workspace or subscription required."""

import pytest

from tracedesk.files import Problem, git, resolve_ref
from tracedesk.git_evidence import evidence, local_only


def test_review_git_states_and_stale_snapshot(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    for key, value in {
        "user.name": "TraceDesk Tests",
        "user.email": "test@example.invalid",
        "commit.gpgsign": "false",
        "core.autocrlf": "false",
        "core.hooksPath": str(tmp_path / "none"),
    }.items():
        git(root, "config", key, value)
    tracked = ["本機 [2].yml", "staged.py", "partial.py", "committed.py", "gone.py", "clean.py"]
    for name in tracked:
        (root / name).write_text("before\n")
    git(root, "add", "-A")
    git(root, "commit", "-m", "base")
    base = resolve_ref(root, "HEAD")
    git(root, "switch", "-c", "topic")
    (root / "committed.py").write_text("committed\n")
    git(root, "commit", "-am", "feature")
    tip = resolve_ref(root, "HEAD")
    for name in tracked[:4] + ["new.py", "unrelated.py"]:
        (root / name).write_text("DO_NOT_DISCLOSE\n")
    git(root, "add", "staged.py", "partial.py")
    (root / "partial.py").write_text("other\n")
    (root / "gone.py").unlink()
    p = {"root": str(root.resolve()), "ref": "main"}
    scope = dict(kind="workspace", branch="main", base=base, head="topic", tip=tip)
    paths = [*tracked, "new.py"]
    index = root / ".git" / "index"
    before = index.read_bytes()
    assert local_only(p, scope, paths) == {"本機 [2].yml"}
    result = evidence(p, scope, paths)
    assert "DO_NOT_DISCLOSE" not in result and "unrelated.py" not in result
    assert "本機 [2].yml：已追蹤，僅工作區修改，未暫存；基準提交與 HEAD 無差異" in result
    assert "partial.py：已暫存，另有工作區變更" in result
    assert "committed.py：已追蹤，僅工作區修改，未暫存；基準提交與 HEAD 有差異" in result
    assert "new.py：未追蹤" in result
    assert index.read_bytes() == before
    git(root, "add", "--", tracked[0])
    assert not local_only(p, scope, paths)
    git(root, "commit", "-m", "stage local edits")
    (root / tracked[0]).write_text("second local change\n")
    assert not local_only(p, scope, paths)
    assert "未知" in evidence(p, scope, paths)


@pytest.mark.parametrize("scope", [None, {}, {"kind": "range"}, {"kind": "workspace"}])
def test_non_workspace_or_incomplete_scope_never_exempts(scope):
    assert local_only({}, scope, ["app.yml"]) == set()
    assert "已暫存" not in evidence({}, scope, ["app.yml"])


def test_missing_git_does_not_leak_error(tmp_path, monkeypatch):
    p = dict(root=str(tmp_path.resolve()), ref="main")
    scope = dict(kind="workspace", head="main", branch="main", base="a" * 40, tip="a" * 40)

    def fail(*args):
        raise Problem("PRIVATE ERROR")

    monkeypatch.setattr("tracedesk.git_evidence.git", fail)
    assert not local_only(p, scope, ["app.yml"])
    assert "PRIVATE ERROR" not in evidence(p, scope, ["app.yml"])

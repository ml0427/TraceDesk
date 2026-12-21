import pytest

from tracedesk.baseline import branches, freeze_workspace, remote_status, sync, verify_branch
from tracedesk.dialogs import ProjectDialog
from tracedesk.files import Problem, git, resolve_ref
from tracedesk.store import Store


def test_remote_baseline_on_add_sync_and_verify(tmp_path, qtbot):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    for key, value in {
        "user.name": "TraceDesk Tests",
        "user.email": "test@example.invalid",
        "core.hooksPath": str(tmp_path / "none"),
        "commit.gpgsign": "false",
    }.items():
        git(root, "config", key, value)
    path = root / "app.py"
    path.write_bytes(b"x=1\n")
    git(root, "add", "app.py")
    git(root, "commit", "-m", "base")
    first = resolve_ref(root, "HEAD")
    remote = "refs/remotes/origin/team/topic"
    git(root, "update-ref", remote, first)
    git(root, "symbolic-ref", "refs/remotes/origin/HEAD", remote)
    path.write_bytes(b"x=2\n")
    git(root, "commit", "-am", "second")
    second = resolve_ref(root, "HEAD")
    git(root, "branch", "origin/team/topic")
    git(root, "branch", "team/topic")
    git(root, "remote", "add", "origin", str(root))
    name = "遠端 · origin/team/topic"
    assert branches(root) == ["main", "origin/team/topic", "team/topic", name]
    db = Store(tmp_path / "db")
    dialog = ProjectDialog(None, db, str(root))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: not dialog.working and dialog.ref.count() > 0, timeout=15000)
    assert dialog.ref.currentText() == "main"
    dialog.ref.setCurrentText(name)
    dialog.auto_review.setChecked(False)
    dialog.auto_memory.setChecked(False)
    dialog.scan()
    qtbot.waitUntil(lambda: dialog.snap is not None, timeout=15000)
    assert dialog.snap.rev == first
    dialog.scan()
    qtbot.waitUntil(lambda: bool(dialog.pid), timeout=15000)
    pid = dialog.pid
    assert sync(db, pid)["ref"] == name
    p = db.project(pid)
    base, work, scope = freeze_workspace(db, p)
    assert base.rev == first and work.files != base.files
    verify_branch(p, scope)
    assert remote_status(root, name, first) == "遠端較新"
    assert resolve_ref(root, remote) == first
    git(root, "update-ref", remote, second)
    with pytest.raises(Problem, match="基準分支有新提交"):
        verify_branch(p, scope)
    assert sync(db, pid)["pending"]["start"] == first
    git(root, "update-ref", "-d", remote)
    with pytest.raises(Problem, match="找不到原本"):
        sync(db, pid)
    assert sync(db, pid, "origin/team/topic")["oid"] == second
    assert git(root, "symbolic-ref", "HEAD").strip() == b"refs/heads/main"


@pytest.mark.parametrize("userinfo", ["", "tester@", "tester%40example.org@", "some-token@"])
def test_https_origin_uses_clean_address_for_status(tmp_path, monkeypatch, userinfo):
    oid = "a" * 40
    calls = []

    def fake_git(root, *args, **kwargs):
        if args == ("remote", "get-url", "origin"):
            return f"https://{userinfo}git.example.org:8443/team%20one/repo.git\n".encode()
        calls.append((root, args, kwargs))
        return f"{oid}\trefs/heads/team/topic\n".encode()

    monkeypatch.setattr("tracedesk.baseline.git", fake_git)
    assert remote_status(tmp_path, "遠端 · origin/team/topic", oid) == "與遠端一致"
    ((cwd, args, kwargs),) = calls
    assert cwd != tmp_path
    assert args == (
        "ls-remote",
        "--heads",
        "--",
        "https://git.example.org:8443/team%20one/repo.git",
        "refs/heads/team/topic",
    )
    assert kwargs == {"timeout": 9}


@pytest.mark.parametrize(
    "address",
    [
        "https://tester:password@git.example.org/repo",
        "https://tester@git.example.org/repo?token=value",
        "https://tester@bad@other.example.org/repo",
        "https://tester@/repo",
        "https://tester@git.example.org:bad/repo",
        "https://tester@git.example.org\\@other.example.org/repo",
        "https://tester@git.example.org/\nrepo",
        "http://tester@git.example.org/repo",
    ],
)
def test_unsafe_origin_never_reaches_probe(tmp_path, monkeypatch, address):
    def fake_git(root, *args, **kwargs):
        assert args == ("remote", "get-url", "origin")
        return address.encode()

    monkeypatch.setattr("tracedesk.baseline.git", fake_git)
    assert remote_status(tmp_path, "main", "a" * 40) == "略過此遠端位址"

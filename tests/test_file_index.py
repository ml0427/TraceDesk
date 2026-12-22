from pathlib import Path

import pytest

from tracedesk.baseline import candidates, freeze_workspace
from tracedesk.engine import LOCAL, REVIEW_ONLY, Pipeline
from tracedesk.files import capture
from tracedesk.store import Store


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "old.py").write_bytes(b"before")
    (root / "local.yml").write_bytes(b"excluded")
    db = Store(tmp_path / "db")
    pid = db.add(root, "project", "初始快照", "*.yml", capture(root, patterns="*.yml"))
    (root / "postman").mkdir()
    (root / "postman/script.py").write_bytes(b"not_approved")
    (root / "new.py").write_bytes(b"approved")
    return root, db, pid


def test_whitelist_precedes_open_and_persists(folder, monkeypatch):
    root, db, pid = folder
    original = Path.open
    reads = []

    def guard(path, *args, **kwargs):
        if path.is_relative_to(root):
            reads.append(path.name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)

    def choose(paths):
        assert paths == {"postman/script.py", "new.py"}
        assert reads == []
        return {"new.py"}, {"postman/script.py"}

    rid = db.new_run(pid, LOCAL, "")
    assert Pipeline(db, rid, choose=choose).execute() == "完成", db.run(rid)
    assert db.run(rid)["result"]["changes"] == ["new.py"]
    db = Store(db.folder)
    assert candidates(db, db.project(pid)) == {"postman/script.py"}
    rid = db.new_run(pid, LOCAL, "")
    assert Pipeline(db, rid, choose=lambda _: pytest.fail("dismissed")).execute() == "完成"
    assert set(reads) == {"new.py", "old.py"}
    db.decide_index(db.project(pid), {"postman/script.py"}, set())
    assert not candidates(db, db.project(pid))
    assert not db.project(pid)["settings"]["index_dismissed"]
    db.configure(pid, {}, patterns="*.yml\n/new.py")
    assert "new.py" not in freeze_workspace(db, db.project(pid))[1].files


def test_cancel_and_noninteractive_never_grant_consent(folder):
    root, db, pid = folder
    rid = db.new_run(pid, REVIEW_ONLY, "")
    assert Pipeline(db, rid, choose=lambda _: None).execute() == "已停止"
    assert db.run(rid)["target"] is None
    assert Pipeline(db, rid).execute() == "無差異"
    assert set(db.manifest(db.run(rid)["target"])["files"]) == {"old.py"}
    (root / "old.py").unlink()
    old, work, _ = freeze_workspace(db, db.project(pid))
    assert old.delta(work) == ["old.py"]


def test_upgrade_uses_visible_index_not_previous_worktree(folder):
    root, db, pid = folder
    legacy = db.save(pid, capture(root))
    db.execute("UPDATE projects SET settings='{}' WHERE id=?", pid)
    db = Store(db.folder)
    p = db.project(pid)
    assert p["settings"]["file_index"] == ["old.py"]
    rid = db.new_run(pid, REVIEW_ONLY, "")
    db.update(rid, target=legacy, source=legacy, result={"scope": {"kind": "range"}})
    assert Pipeline(db, rid).execute() == "失敗"
    assert "索引" in db.run(rid)["result"]["error"]


def test_legacy_range_missing_commits_stops_after_index_validation(folder):
    _, db, pid = folder
    approved = db.project(pid)["current"]
    rid = db.new_run(pid, REVIEW_ONLY, "")
    db.update(rid, target=approved, result={"scope": {"kind": "range"}})
    assert Pipeline(db, rid).execute() == "失敗"
    assert "重新選擇提交範圍" in db.run(rid)["result"]["error"]


def test_removing_glob_does_not_approve_unseen_files(folder):
    root, db, pid = folder
    db.configure(pid, {}, patterns="")
    assert "local.yml" in candidates(db, db.project(pid))
    assert "local.yml" not in freeze_workspace(db, db.project(pid))[1].files

    pid = db.add(root, "explicit", "初始快照", "*.yml", capture(root, patterns="*.yml"))
    db.configure(pid, {}, patterns="*.yml\n!/local.yml")
    assert "local.yml" in freeze_workspace(db, db.project(pid))[1].files

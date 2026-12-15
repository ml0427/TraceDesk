import pytest
from PySide6.QtCore import Qt

from tracedesk.baseline import freeze_workspace, sync
from tracedesk.dialogs import Settings
from tracedesk.files import Problem, capture, digest, git
from tracedesk.knowledge import units
from tracedesk.store import Store


@pytest.fixture
def folder(tmp_path):
    db = Store(tmp_path / "data")
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_bytes(b"before")
    (root / "local.yml").write_bytes(b"initial")
    return db, root


def test_folder_exclusions_keep_original_baseline_and_restore_coverage(folder):
    db, root = folder
    snap = capture(root)
    pid = db.add(root, "project", "初始快照", "", snap)
    initial = db.project(pid)["base"]
    cards = [dict(path=n, hash=digest(text)) for n, text in snap.files.items()]
    db.remember(initial, cards, {unit[-1] for unit in units(snap)})
    (root / "local.yml").write_bytes(b"local settings")
    (root / "app.py").write_bytes(b"after")
    db.configure(pid, {}, patterns="local.yml")
    current = sync(db, pid)["vid"]
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert base.files == {"app.py": "before"}
    assert work.files == {"app.py": "after"}
    assert base.delta(work) == ["app.py"]
    assert [card["path"] for card in db.cards(current)] == ["app.py"]
    assert len(db.done(current)) == 1
    assert len(db.done(initial)) == 2
    db.configure(pid, {}, patterns="")
    assert sync(db, pid)["vid"] == initial
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert base.files["local.yml"] == "initial"
    assert work.files["local.yml"] == "local settings"


def test_folder_directory_glob_does_not_manufacture_deletions(folder):
    db, root = folder
    folder_path = root / "src" / "company" / "privateExamples"
    folder_path.mkdir(parents=True)
    (folder_path / "file.py").write_bytes(b"generated")
    pid = db.add(root, "project", "初始快照", "", capture(root))
    assert "src/company/privateExamples/file.py" in db.manifest(db.project(pid)["base"])["files"]
    db.configure(pid, {}, patterns="src/*/privateExamples")
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert base.skipped == work.skipped == {"src/company/privateExamples/": "略過目錄"}
    assert base.delta(work) == []


def test_git_exclusions_follow_each_branch_and_pending_interval(folder):
    db, root = folder
    git(root, "init", "-b", "main")
    for name, value in (
        ("user.name", "test"),
        ("user.email", "test@example.invalid"),
        ("commit.gpgsign", "false"),
        ("core.hooksPath", str(root / "none")),
    ):
        git(root, "config", name, value)
    git(root, "add", ".")
    git(root, "commit", "-m", "initial")
    git(root, "branch", "other")
    pid = db.add(root, "project", "main", "", capture(root, "main"))
    sync(db, pid)
    sync(db, pid, "other")
    (root / "app.py").write_bytes(b"second")
    git(root, "commit", "-am", "new app")
    previous = sync(db, pid, "main")["pending"]
    (root / "local.yml").write_bytes(b"local")
    db.configure(pid, {}, patterns="*.yml")
    pending = sync(db, pid)["pending"]
    assert pending["start"] == previous["start"] and pending["end"] == previous["end"]
    for key in ("old", "new"):
        assert "local.yml" not in db.snapshot(pending[key]).files
        assert "local.yml" in db.snapshot(previous[key]).files
    for ref in ("other", "main"):
        sync(db, pid, ref)
        base, work, _ = freeze_workspace(db, db.project(pid))
        assert "local.yml" not in base.files and "local.yml" not in work.files
        assert db.branch(pid, ref)["learn"] == 0
    db.configure(pid, {}, patterns="")
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert base.files["local.yml"] == "initial" and work.files["local.yml"] == "local"
    assert git(root, "symbolic-ref", "--short", "HEAD").strip() == b"main"


def test_invalid_exclusion_rolls_back_all_settings(folder):
    db, root = folder
    pid = db.add(root, "project", "初始快照", "", capture(root))
    before = db.project(pid)
    with pytest.raises(Problem, match="沒有可分析"):
        db.configure(pid, {"rules": "changed"}, patterns="*")
    assert db.project(pid) == before
    db.configure(pid, {"pins": [{"path": "local.yml", "quote": "initial"}]})
    with pytest.raises(Problem, match="鎖定"):
        db.configure(pid, {}, patterns="*.yml")


def test_existing_project_exclusions_settings(qtbot, folder, monkeypatch):
    db, root = folder
    pid = db.add(root, "project", "初始快照", "", capture(root))
    monkeypatch.setattr(Settings, "load_models", lambda self: None)
    db.execute("INSERT INTO waivers VALUES (?,?,?,?,?,?)", pid, "main", "app.py", "a", "b", 42)
    dlg = Settings(None, db, pid)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.tabs.setCurrentIndex(dlg.tabs.count() - 1)
    assert dlg.tabs.tabText(dlg.tabs.currentIndex()) == "排除管理"
    dlg.patterns.setPlainText("local.yml")
    dlg.waivers.item(0).setCheckState(Qt.CheckState.Checked)
    assert db.project(pid)["patterns"] == "" and db.all("SELECT * FROM waivers")
    dlg.save()
    qtbot.waitUntil(lambda: dlg.action == "save", timeout=10000)
    assert db.project(pid)["patterns"] == "local.yml"
    assert not db.all("SELECT * FROM waivers")


def test_folder_glob_cannot_hide_pins_or_project_guides(folder):
    db, root = folder
    d = root / "src/one/internal"
    d.mkdir(parents=True)
    for name in ("keep.py", "AGENTS.md", "AGENTS.override.md"):
        (d / name).write_text("protected")
    pid = db.add(root, "project", "初始快照", "", capture(root))
    db.configure(pid, {"pins": [{"path": "src/one/internal/keep.py", "quote": "protected"}]})
    before = db.project(pid)
    with pytest.raises(Problem) as error:
        db.configure(pid, {"rules": "not saved"}, patterns="src/*/internal")
    for name in ("keep.py", "AGENTS.md", "AGENTS.override.md"):
        assert "src/one/internal/" + name in str(error.value)
    assert db.project(pid) == before
    assert freeze_workspace(db, before)[0].files["src/one/internal/keep.py"] == "protected"

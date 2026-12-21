import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from tracedesk.baseline import FIXED
from tracedesk.dialogs import ProjectDialog
from tracedesk.files import Snapshot, capture, reason
from tracedesk.scope_dialog import ScopeDialog
from tracedesk.store import Store


def paths(widget):
    return [widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(widget.count())]


def select(widget, *names):
    widget.clearSelection()
    for name in names:
        widget.item(paths(widget).index(name)).setSelected(True)


@pytest.fixture
def scope(tmp_path, qtbot):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("AGENTS.md", "app10.py", "app2.py", "local.yml", "other.yml", ".env"):
        (root / name).write_text(name, encoding="utf8")
    snap = capture(root, patterns="*.yml")
    dialog = ScopeDialog(None, root, snap, "*.yml")
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog, root, snap


def test_both_lists_scroll_long_paths_horizontally(tmp_path, qtbot):
    prefix = "folder/" * 40
    snap = Snapshot({prefix + "app.py": "x"}, {prefix + "local.yml": "自訂排除"})
    dialog = ScopeDialog(None, tmp_path, snap, "*.yml")
    qtbot.addWidget(dialog)
    dialog.show()
    for widget in (dialog.included, dialog.excluded):
        qtbot.waitUntil(lambda: widget.horizontalScrollBar().isVisible())
        assert not widget.wordWrap()
    left = dialog.included.mapTo(dialog, dialog.included.rect().topRight())
    right = dialog.excluded.mapTo(dialog, dialog.excluded.rect().topLeft())
    for button in (dialog.exclude_btn, dialog.include_btn):
        assert left.x() < button.mapTo(dialog, button.rect().center()).x() < right.x()


def test_multi_select_both_directions_and_cancel(scope, qtbot):
    dialog, root, original = scope
    before = paths(dialog.included)
    assert before == ["AGENTS.md", "app2.py", "app10.py"]
    select(dialog.included, "app2.py", "app10.py")
    dialog.exclude_btn.click()
    qtbot.waitUntil(lambda: paths(dialog.included) == ["AGENTS.md"])
    assert paths(dialog.excluded) == [".env", "app2.py", "app10.py", "local.yml", "other.yml"]
    select(dialog.excluded, "app2.py", "app10.py")
    dialog.include_btn.click()
    qtbot.waitUntil(lambda: paths(dialog.included) == before)
    select(dialog.included, "app2.py")
    dialog.exclude_btn.click()
    qtbot.waitUntil(lambda: "app2.py" in paths(dialog.excluded))
    dialog.reject()
    assert dialog.result() == dialog.DialogCode.Rejected
    assert original == capture(root, patterns="*.yml")


def test_protected_paths_cannot_move(scope, qtbot):
    dialog, _, _ = scope
    for widget, name, button in (
        (dialog.included, "AGENTS.md", dialog.exclude_btn),
        (dialog.excluded, ".env", dialog.include_btn),
    ):
        item = widget.item(paths(widget).index(name))
        qtbot.mouseClick(widget.viewport(), Qt.LeftButton, pos=widget.visualItemRect(item).center())
        assert not button.isEnabled()


def test_apply_preserves_glob_and_registers_only_selected_files(scope, qtbot, tmp_path):
    dialog, root, _ = scope
    select(dialog.included, "app10.py")
    dialog.exclude_btn.click()
    qtbot.waitUntil(lambda: "app10.py" in paths(dialog.excluded))
    select(dialog.excluded, "local.yml")
    dialog.include_btn.click()
    qtbot.waitUntil(lambda: "local.yml" in paths(dialog.included))
    qtbot.waitUntil(dialog.apply_btn.isEnabled)
    (root / "unseen.py").write_bytes(b"created after preview")
    dialog.apply_btn.click()
    qtbot.waitUntil(lambda: dialog.result() == dialog.DialogCode.Accepted, timeout=10000)
    assert reason("future.yml", dialog.patterns) == "自訂排除"
    assert reason("app10.py", dialog.patterns) == "自訂排除"
    assert not reason("local.yml", dialog.patterns)
    db = Store(tmp_path / "data")
    pid = db.add(root, "project", FIXED, dialog.patterns, dialog.snap)
    project = db.project(pid)
    assert project["settings"]["file_index"] == ["AGENTS.md", "app2.py", "local.yml"]
    saved = db.snapshot(project["base"])
    assert saved.files == {"AGENTS.md": "AGENTS.md", "app2.py": "app2.py", "local.yml": "local.yml"}
    assert saved.skipped["app10.py"] == saved.skipped["other.yml"] == "自訂排除"


def test_project_dialog_applies_scope_before_registration(tmp_path, qtbot):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("keep.py", "local.py"):
        (root / name).write_bytes(b"print(1)")
    db = Store(tmp_path / "db")
    project = ProjectDialog(None, db, str(root))
    qtbot.addWidget(project)
    project.show()
    qtbot.waitUntil(lambda: not project.working and project.ref.count() > 0)
    project.auto_review.setChecked(False)
    project.auto_memory.setChecked(False)
    project.cont.click()
    qtbot.waitUntil(lambda: project.snap is not None)

    def edit_scope():
        scope = QApplication.activeModalWidget()
        QTimer.singleShot(5000, scope, scope.reject)
        select(scope.included, "local.py")
        scope.exclude_btn.click()
        scope.apply_btn.click()

    QTimer.singleShot(0, edit_scope)
    project.showfiles.click()
    assert project.patterns.toPlainText() == "/local.py"
    assert list(project.snap.files) == ["keep.py"]
    assert project.cont.text() == "加入專案"
    assert not db.projects()
    project.cont.click()
    qtbot.waitUntil(lambda: bool(project.pid))
    assert db.project(project.pid)["settings"]["file_index"] == ["keep.py"]
    assert (root / "local.py").read_bytes() == b"print(1)"


def test_transfer_preserves_scroll_and_allows_immediate_undo(qtbot, tmp_path):
    snap = Snapshot({"folder/" * 30 + f"app{i}.py": "x" for i in range(100)})
    dialog = ScopeDialog(None, tmp_path, snap, "")
    qtbot.addWidget(dialog)
    dialog.show()
    pane = dialog.included
    qtbot.waitUntil(lambda: pane.verticalScrollBar().maximum() > 40)
    pane.verticalScrollBar().setValue(40)
    pane.horizontalScrollBar().setValue(30)
    pane.item(42).setSelected(True)
    dialog.exclude_btn.click()
    qtbot.waitUntil(dialog.include_btn.isEnabled)
    assert pane.verticalScrollBar().value() == 40
    assert pane.horizontalScrollBar().value() == 30
    dialog.include_btn.click()
    assert pane.count() == 100
    assert not dialog.apply_btn.isEnabled()


def test_apply_rechecks_content_before_restoring_custom_exclusion(scope, qtbot):
    dialog, root, original = scope
    (root / "local.yml").write_bytes(b"\0")
    select(dialog.excluded, "local.yml")
    dialog.include_btn.click()
    dialog.apply_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert dialog.isVisible() and dialog.snap is original
    assert "二進位" in dialog.hint.text()
    assert dialog.patterns == "*.yml"

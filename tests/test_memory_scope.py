"""Memory lists are scoped to the displayed project, not the workbench selection."""

from pathlib import Path
from threading import Event

import test_ui as ui
from PySide6.QtCore import Qt
from test_branches import commit, make, put

from tracedesk.files import capture
from tracedesk.index_dialog import IndexDialog
from tracedesk.sample import create_demo
from tracedesk.ui_kit import Job

themed_app = ui.themed_app
window = ui.window


def idle(qtbot, w):
    qtbot.waitUntil(
        lambda: not w.watching and not w.busy and not w.findChildren(Job), timeout=20000
    )


def test_memory_uses_current_baseline_and_only_matching_citations(qtbot, window, tmp_path):
    w, m = window, window.memory
    root = make(tmp_path / "case")
    put(root, "keep.py", "stable = 1\n")
    put(root, "changed.py", "quote = 1\nold = 2\n")
    commit(root, "initial")
    pid = w.db.add(
        root, root.name, "main", "", capture(root, "main"), dict(auto_memory=False, remote=False)
    )
    w.refresh(pid)
    idle(qtbot, w)
    initial = w.db.project(pid)["current"]
    hashes = w.db.manifest(initial)["files"]
    cards = [
        dict(
            category="業務邏輯",
            title=title,
            detail="記憶",
            path=path,
            line=1,
            quote=quote,
            hash=hashes[path],
        )
        for path, title, quote in [
            ("keep.py", "保留引文", "stable = 1"),
            ("changed.py", "過期引文", "quote = 1"),
        ]
    ]
    w.db.remember(initial, cards, [])
    w.navigate(1)
    idle(qtbot, w)
    assert len([r for r in m.records if r.kind == 1]) == 2
    put(root, "changed.py", "quote = 1\nnew = 3\n")
    added = put(root, "committed.py", "unapproved = 1\n")
    tip = commit(root, "changed")
    added.unlink()
    put(root, "local.py", "unapproved = 2\n")
    w.watch(force=True)
    idle(qtbot, w)
    assert w.db.memory_version(w.db.project(pid)) == initial
    assert m.snap.rev == tip and "new = 3" in m.snap.files["changed.py"]
    assert [r.title for r in m.records if r.kind == 1] == ["保留引文"]
    assert m.pending_paths == {"committed.py", "local.py"}
    assert not m.pending_paths.intersection(m.snap.files)
    m.search.setText("過期引文")
    assert not m.left.entries
    m.search.setText("new = 3")
    assert m.left.current_entry().path == "changed.py"


def test_pending_includes_dismissed_names_without_reading(qtbot, window, monkeypatch):
    w, m = window, window.memory
    pid = create_demo(w.db)
    root = Path(w.db.project(pid)["root"])
    names = ["source2.py", "source10.py"]
    for name in names:
        (root / name).write_bytes(b"unapproved_content")
    w.db.decide_index(w.db.project(pid), set(), {names[0]})
    blocked = {root / n for n in names}
    original = Path.open
    reads = []

    def guard(path, *args, **kwargs):
        if path in blocked:
            reads.append(path)
            raise AssertionError("read a file before approval")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    w.refresh(pid)
    idle(qtbot, w)
    w.navigate(1)
    idle(qtbot, w)
    assert m.new_files.isVisible() and "(2)" in m.new_files.text()
    assert not hasattr(m, "version")
    headings = [m.left.topLevelItem(i).text(0) for i in range(m.left.topLevelItemCount())]
    assert headings.index("AI 記憶") < headings.index("審查範圍") < headings.index("專案設定")
    assert not any("版本紀錄" in title for title in headings)
    group = m.left.groups[(3, "待納入檔案")]
    assert [group.child(i).text(0) for i in range(group.childCount())] == names
    m.kind.setCurrentText("待納入檔案")
    m.search.setText("unapproved_content")
    assert not m.left.entries
    m.search.clear()
    assert "未讀取內容" in m.right.toPlainText()
    opened = []

    def accept(dlg):
        checked = [
            dlg.files.item(i).text()
            for i in range(dlg.files.count())
            if dlg.files.item(i).checkState() == Qt.CheckState.Checked
        ]
        opened.append(checked)
        dlg.accept()
        blocked.discard(root / names[0])
        return True

    monkeypatch.setattr(IndexDialog, "exec", accept)
    item = m.left.topLevelItem(0)
    m.file_menu(m.left.visualItemRect(item).center())
    action = m.path_menu.actions()[0]
    m.path_menu.hide()
    action.trigger()
    idle(qtbot, w)
    settings = w.db.project(pid)["settings"]
    assert opened == [[names[0]]]
    assert names[0] in settings["file_index"] and names[0] not in settings["index_dismissed"]
    assert m.pending_paths == {names[1]}
    assert m.left.current_entry().path == names[1]
    assert "(1)" in m.new_files.text() and not reads


def test_pending_refresh_preserves_selection_and_drops_late_result(qtbot, window, monkeypatch):
    w, m = window, window.memory
    pid = create_demo(w.db)
    calls = []
    release = Event()

    def enumerate_paths(db, p, refs):
        calls.append(refs)
        if len(calls) == 1:
            release.wait(15)
            return {"late.py"}
        return {"new.py"}

    monkeypatch.setattr("tracedesk.panels.candidates", enumerate_paths)
    w.refresh(pid)
    idle(qtbot, w)
    assert not calls
    try:
        w.navigate(1)
        qtbot.waitUntil(lambda: len(calls) == 1)
        m.load()
        m.load(refresh_paths=True)
        m.kind.setCurrentText("檔案索引")
        m.search.setText("def valid_quantity")
        assert m.right.textCursor().selectedText() == "def valid_quantity"
        m.right.selectAll()
        selected = m.right.textCursor().selectedText()
        qtbot.waitUntil(lambda: m.pending_paths == {"new.py"})
        assert m.right.textCursor().selectedText() == selected
        assert m.left.current_entry().path == "cart.py"
    finally:
        release.set()
    idle(qtbot, w)
    assert calls == [[""], [""]]
    assert m.pending_paths == {"new.py"}


def test_empty_pending_can_retry_after_read_error(qtbot, window, monkeypatch):
    w, m = window, window.memory
    pid = create_demo(w.db)
    w.refresh(pid)
    idle(qtbot, w)

    def fail(*args):
        raise RuntimeError("read failed")

    with monkeypatch.context() as patch:
        patch.setattr("tracedesk.panels.candidates", fail)
        w.navigate(1)
        idle(qtbot, w)
        group = m.left.groups[(3, "待納入檔案")]
        assert "讀取失敗" in group.text(0)
        assert "重試" in m.new_files.text() and m.new_files.isEnabled()
    m.load(refresh_paths=True)
    idle(qtbot, w)
    group = m.left.groups[(3, "待納入檔案")]
    m.left.setCurrentItem(group)
    assert "(0)" in group.text(0) and "(0)" in m.new_files.text()
    assert "沒有待納入檔案" in m.right.toPlainText()
    m.kind.setCurrentText("待納入檔案")
    assert "沒有待納入檔案" in m.right.toPlainText()

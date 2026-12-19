"""Use real local Git snapshots and a simulated origin. No network requests."""

from threading import Event
from unittest.mock import Mock

import pytest
import test_ui as ui
from PySide6.QtCore import Qt, QTimer
from test_branches import commit, make, put

from tracedesk.baseline import sync
from tracedesk.comparison import UNCOMMITTED
from tracedesk.engine import LEARN
from tracedesk.files import capture, git
from tracedesk.sample import create_demo
from tracedesk.ui_kit import Job

themed_app = ui.themed_app
window = ui.window


def idle(qtbot, w):
    qtbot.waitUntil(
        lambda: not w.watching and not w.busy and not w.findChildren(Job), timeout=20000
    )


def choose(pick, value):
    index = pick.findData(value)
    assert pick.isEnabled() and index >= 0
    pick.setCurrentIndex(index)
    pick.activated.emit(index)


@pytest.fixture
def opened(window, tmp_path, monkeypatch, qtbot):
    remote = Mock(return_value="與遠端一致")
    monkeypatch.setattr("tracedesk.window.remote_status", remote)
    root = make(tmp_path / "local")
    put(root, "a.py", "a=1\n")
    tip = commit(root, "start")
    git(root, "branch", "feature")
    pid = window.db.add(
        root, root.name, "main", "", capture(root, "main"), dict(auto_memory=False, remote=True)
    )
    window.refresh(pid)
    idle(qtbot, window)
    assert window.baseline["oid"] == tip
    remote.assert_not_called()
    return root, tip, remote


def test_only_refresh_contacts_origin(window, opened, qtbot, monkeypatch):
    root, tip, remote = opened
    local = Mock(wraps=sync)
    monkeypatch.setattr("tracedesk.window.sync", local)
    # Simulate a tick of every repeating main-window timer without sleeping.
    for timer in window.findChildren(QTimer, options=Qt.FindChildOption.FindDirectChildrenOnly):
        if timer.isActive() and not timer.isSingleShot():
            timer.timeout.emit()
    idle(qtbot, window)
    local.assert_not_called()
    choose(window.branch, "feature")
    idle(qtbot, window)
    assert window.baseline["ref"] == "feature"
    assert local.called
    put(root, "a.py", "a=2\n")
    window.dash.preview.click()
    idle(qtbot, window)
    assert window.db.run(window.rid)["result"]["changes"] == ["a.py"]
    remote.assert_not_called()
    window.refresh_btn.click()
    idle(qtbot, window)
    remote.assert_called_once_with(root, "feature", tip)
    assert "與遠端一致" in window.remote.text()
    assert "上次查詢" in window.remote.toolTip()
    choose(window.branch, "main")
    idle(qtbot, window)
    assert not window.remote.text() and not window.remote.toolTip()
    remote.assert_called_once()


def test_auto_review_waits_for_person_and_updates_once(window, opened, qtbot, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    from test_branches import Pass

    from tracedesk.engine import RANGE
    from tracedesk.knowledge import MEMORY, REVIEW

    root, _, remote = opened
    w, db, pid = window, window.db, window.pid
    fake = Pass()
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    db.configure(pid, {"auto_memory": True})
    original = db.project(pid)["current"]
    put(root, "a.py", "a=2\n")
    put(root, "unapproved.py", "not_approved=True\n")
    commit(root, "only approved paths")
    put(root, "a.py", "local_changes=True\n")
    w.dash.prompt.setPlainText("未送出")
    w.watch(force=True)
    idle(qtbot, w)
    assert not fake.calls and w.rid is None
    w.dash.prompt.clear()
    qtbot.waitUntil(lambda: w.notice.action.isVisible(), timeout=20000)
    idle(qtbot, w)
    rid = w.rid
    run = db.run(rid)
    assert run["mode"] == RANGE and run["state"] == "待結案", run["result"].get("error")
    assert run["result"]["file_scope"]["unindexed"] == ["unapproved.py"]
    assert run["request"] == "" and "imported" not in run["result"]
    assert db.branch(pid, "main")["memory"] == original
    assert "等你確認" in w.notice.heading.text()
    w.refresh(pid)
    idle(qtbot, w)
    w.start_pending_memory()
    assert w.rid == rid and [schema for _, schema in fake.calls] == [REVIEW, REVIEW]

    def approve(dialog):
        buttons = dialog.findChildren(QPushButton)
        next(b for b in buttons if b.text() == "確認結案並更新記憶").click()
        return 1

    monkeypatch.setattr(ui.ResultDialog, "exec", approve)
    w.notice.action.click()
    qtbot.waitUntil(lambda: w.rid != rid, timeout=20000)
    idle(qtbot, w)
    assert db.run(rid)["state"] == "已結案"
    assert db.run(w.rid)["state"] == "完成"
    assert [schema for _, schema in fake.calls] == [REVIEW, REVIEW, MEMORY]
    assert all("not_approved" not in p and "local_changes" not in p for p, _ in fake.calls)
    assert db.branch(pid, "main")["memory"] == db.project(pid)["current"]
    assert "已同步" in w.dash.footer.text() and not w.notice.isVisible()
    remote.assert_not_called()


def test_manual_memory_picker_keeps_review_pending(window, opened, qtbot, monkeypatch):
    from test_branches import Pass

    root, initial, _ = opened
    w, db, pid = window, window.db, window.pid
    fake = Pass()
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    monkeypatch.setattr("tracedesk.memory_ui.confirm", lambda *args: True)
    put(root, "a.py", "a=2\n")
    chosen = commit(root, "second")
    put(root, "a.py", "a=3\n")
    latest = commit(root, "third")
    w.watch(force=True)
    idle(qtbot, w)
    assert not fake.calls
    w.navigate(1)
    idle(qtbot, w)
    options = w.memory.options
    assert options.mode.currentIndex() == 1 and options.pick.isVisible()
    choose(options.pick, chosen)
    options.build.click()
    idle(qtbot, w)
    branch = db.branch(pid, "main")
    assert db.manifest(branch["memory"])["rev"] == chosen
    assert db.manifest(branch["anchor"])["rev"] == initial
    assert db.manifest(branch["tip"])["rev"] == latest
    assert len(fake.calls) == 1 and "a=2" in fake.calls[0][0] and "a=3" not in fake.calls[0][0]
    assert git(root, "rev-parse", "HEAD").decode().strip() == latest
    w.navigate(1)
    assert w.memory.snap.rev == chosen
    options.mode.setCurrentIndex(0)
    options.mode.activated.emit(0)
    assert db.project(pid)["settings"]["auto_memory"] and options.pick.isHidden()
    assert len(fake.calls) == 1


def test_refresh_respects_remote_setting_and_uncommitted_mode(window, opened, qtbot):
    _, _, remote = opened
    window.db.configure(window.pid, {"remote": False})
    window.refresh_btn.click()
    idle(qtbot, window)
    remote.assert_not_called()
    window.db.configure(window.pid, {"remote": True})
    choose(window.compare.end, UNCOMMITTED)
    idle(qtbot, window)
    window.refresh_btn.click()
    idle(qtbot, window)
    assert window.compare.uncommitted
    remote.assert_not_called()


def test_pending_memory_resumes_once_after_returning_to_empty_dashboard(
    window, opened, qtbot, monkeypatch
):
    _, _, remote = opened
    db, pid = window.db, window.pid
    begin = Mock()
    monkeypatch.setattr(window, "begin", begin)
    window.dash.prompt.setPlainText("尚未送出的需求")
    db.configure(pid, {"auto_memory": True})
    db.execute("UPDATE branches SET learn=-1 WHERE project=? AND ref='main'", pid)
    window.watch(force=True)
    idle(qtbot, window)
    begin.assert_not_called()
    window.navigate(1)
    window.dash.prompt.clear()
    qtbot.waitUntil(lambda: window.pages.currentIndex() == 1)
    window.start_pending_memory()
    begin.assert_not_called()
    window.navigate(0)
    qtbot.waitUntil(lambda: begin.called)
    window.start_pending_memory()
    begin.assert_called_once_with(LEARN, "", initial={"incremental": -1})
    assert not db.branch(pid, "main")["learn"]
    remote.assert_not_called()


def test_late_origin_result_does_not_follow_project_switch(window, opened, qtbot):
    _, _, remote = opened
    other = create_demo(window.db)
    release = Event()

    def delayed(*args):
        assert release.wait(20)
        return "過期的遠端狀態"

    remote.side_effect = delayed
    try:
        window.refresh_btn.click()
        qtbot.waitUntil(lambda: remote.called, timeout=15000)
        assert "查詢遠端" in window.remote.text()
        window.refresh(other)
        qtbot.waitUntil(lambda: not window.watching, timeout=15000)
        assert window.pid == other and not window.remote.text()
    finally:
        release.set()
    idle(qtbot, window)
    assert not window.remote.text() and not window.remote.toolTip()
    remote.assert_called_once()

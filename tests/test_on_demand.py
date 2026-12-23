"""Use real local Git snapshots and a simulated origin. No network requests."""

from threading import Event
from unittest.mock import Mock

import pytest
import test_ui as ui
from PySide6.QtCore import Qt, QTimer
from test_branches import commit, make, put, task

from tracedesk.baseline import sync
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
        root,
        root.name,
        "main",
        "",
        capture(root, "main"),
        dict(auto_review=False, auto_memory=False, remote=True),
    )
    window.refresh(pid)
    idle(qtbot, window)
    assert window.baseline["oid"] == tip
    remote.assert_not_called()
    return root, tip, remote


def test_tracking_is_only_changed_in_settings(window, opened, qtbot, monkeypatch):
    from tracedesk.dialogs import Settings

    root, first, remote = opened
    w, db, pid = window, window.db, window.pid
    put(root, "a.py", "a=2\n")
    latest = commit(root, "second")
    choose(w.branch, "feature")
    idle(qtbot, w)
    assert w.compare.base.currentData() == first
    assert db.project(pid)["ref"] == "main" and not db.branch(pid, "feature")
    w.navigate(1)
    idle(qtbot, w)
    assert w.compare.isHidden() and w.memory.snap.rev == latest
    assert w.memory.options.review.isVisible()
    assert w.memory.options.pick.currentData() == latest
    w.navigate(0)
    assert w.branch.currentData() == "feature" and not w.pending_btn.isVisible()
    w.dash.preview.click()
    idle(qtbot, w)
    run = db.run(w.rid)
    assert run["state"] == "完成" and run["result"]["changes"] == ["a.py"]
    scope = run["result"]["scope"]
    assert scope["branch"] == "feature" and scope["project_ref"] == "main"
    assert db.project(pid)["ref"] == "main" and not db.branch(pid, "feature")
    w.navigate(1)
    idle(qtbot, w)

    def change_tracking(dlg):
        assert dlg.tracking.currentData() == "main"
        dlg.tracking.setCurrentIndex(dlg.tracking.findData("feature"))
        dlg.save()
        return dlg.result()

    monkeypatch.setattr(Settings, "load_models", lambda *a: None)
    monkeypatch.setattr(Settings, "exec", change_tracking)
    w.settings()
    idle(qtbot, w)
    assert db.project(pid)["ref"] == "feature" and w.memory.snap.rev == first
    assert git(root, "branch", "--show-current").decode().strip() == "main"
    assert db.manifest(db.branch(pid, "main")["tip"])["rev"] == latest
    remote.assert_not_called()


def test_rewound_tracking_branch_does_not_offer_reverse_review(
    window, tmp_path, qtbot, monkeypatch
):
    root = make(tmp_path / "rewind")
    put(root, "a.py", "a=1\n")
    first = commit(root, "first")
    put(root, "a.py", "a=2\n")
    reviewed = commit(root, "reviewed")
    db = window.db
    pid = db.add(
        root,
        root.name,
        "main",
        "",
        capture(root, "main"),
        dict(auto_review=True, auto_memory=False, remote=False),
    )
    begin = Mock()
    monkeypatch.setattr(window, "begin", begin)
    window.refresh(pid)
    idle(qtbot, window)
    anchor = db.branch(pid, "main")["anchor"]
    git(root, "switch", "-c", "work")
    git(root, "branch", "-f", "main", first)
    window.refresh(pid)
    idle(qtbot, window)
    window.start_pending_memory()
    begin.assert_not_called()
    assert db.branch(pid, "main")["anchor"] == anchor
    assert window.tracked["pending"] is None and not window.pending_btn.isVisible()
    assert "待核對提交" not in window.dash.footer.text()
    assert window.dash.composer.isVisible() and not window.notice.isVisible()
    window.navigate(1)
    idle(qtbot, window)
    assert not window.memory.options.review.isVisible()

    db.configure(pid, {"auto_review": False})
    put(root, "a.py", "a=3\n")
    latest = commit(root, "new work")
    git(root, "branch", "-f", "main", latest)
    window.refresh(pid)
    idle(qtbot, window)
    assert window.tracked["pending"]["start"] == reviewed
    assert window.tracked["pending"]["end"] == latest
    assert window.pending_btn.isVisible() and "待核對提交" in window.dash.footer.text()
    begin.assert_not_called()


def test_deleted_comparison_branch_needs_explicit_reselection(window, opened, qtbot):
    root, _, remote = opened
    w = window
    choose(w.branch, "feature")
    idle(qtbot, w)
    git(root, "branch", "-d", "feature")
    w.watch(force=True)
    idle(qtbot, w)
    assert w.db.project(w.pid)["ref"] == "main"
    assert not w.branch.currentData() and not w.compare.base.currentData()
    assert w.branch.isEnabled() and not w.dash.preview.isEnabled() and not w.dash.go.isEnabled()
    choose(w.branch, "main")
    idle(qtbot, w)
    assert w.dash.go.isEnabled() and w.compare.base.currentData()
    remote.assert_not_called()


def test_prepare_from_old_inventory_restores_original_start(window, opened, qtbot, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    root, first, _ = opened
    w = window
    put(root, "a.py", "a=33\n")
    w.dash.preview.click()
    idle(qtbot, w)
    rid = w.rid
    assert not w.db.run(rid)["result"]["scope"]["pinned"]
    commit(root, "newer")
    w.watch(track="feature", force=True, preference={"branch": "feature"})
    idle(qtbot, w)

    def prepare(dialog):
        next(b for b in dialog.findChildren(QPushButton) if b.text() == "準備審查").click()
        assert dialog.action == "review"
        return dialog.result()

    monkeypatch.setattr(ui.ResultDialog, "exec", prepare)
    w.result(rid)
    idle(qtbot, w)
    assert w.branch.currentData() == "main" and w.compare.base.currentData() == first
    assert w.db.project(w.pid)["ref"] == "feature"
    git(root, "switch", "feature")
    git(root, "branch", "-D", "main")
    w.result(rid)
    idle(qtbot, w)
    assert not w.branch.currentData() and not w.dash.go.isEnabled()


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


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("established,enabled", [(False, True), (True, False), (True, True)])
def test_auto_review_waits_for_person_and_updates_once(
    window, opened, qtbot, monkeypatch, established, enabled, automatic
):
    from PySide6.QtWidgets import QPushButton
    from test_branches import Pass

    from tracedesk.engine import RANGE
    from tracedesk.knowledge import MEMORY, REVIEW

    root, _, remote = opened
    w, db, pid = window, window.db, window.pid
    fake = Pass()
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    db.configure(pid, {"auto_review": automatic, "auto_memory": enabled})
    if established:
        assert task(db, pid, LEARN)[0]["state"] == "完成"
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
    if not automatic:
        qtbot.waitUntil(w.notice.later.isVisible)
        assert w.notice.action.isVisible() and w.notice.action.isEnabled()
        assert w.notice.later.text() == "暫不審查"
        assert not w.dash.composer.isVisible()
        assert not fake.calls
        w.notice.action.click()
    # Clearing the draft queues the automatic review on the next Qt event loop turn.
    qtbot.waitUntil(lambda: w.rid is not None)
    idle(qtbot, w)
    qtbot.waitUntil(lambda: "等你確認" in w.notice.heading.text())
    rid = w.rid
    run = db.run(rid)
    assert run["mode"] == RANGE and run["state"] == "待結案", run["result"].get("error")
    assert run["result"]["file_scope"]["unindexed"] == ["unapproved.py"]
    assert run["request"] == "" and "imported" not in run["result"]
    assert db.branch(pid, "main")["memory"] == original
    assert "等你確認" in w.notice.heading.text()
    assert not w.dash.composer.isVisible() and w.notice.later.text() == "先收起"
    w.notice.later.click()
    assert w.dash.composer.isVisible() and w.dash.result.isVisible()
    w.refresh(pid)
    idle(qtbot, w)
    w.start_pending_memory()
    assert w.rid == rid and [schema for _, schema in fake.calls] == [REVIEW, REVIEW]

    def approve(dialog):
        buttons = dialog.findChildren(QPushButton)
        action = "確認結案並更新記憶" if established and enabled else "確認結案"
        next(b for b in buttons if b.text() == action).click()
        return 1

    monkeypatch.setattr(ui.ResultDialog, "exec", approve)
    w.notice.action.click()
    if established and enabled:
        qtbot.waitUntil(lambda: w.rid != rid, timeout=20000)
    idle(qtbot, w)
    assert db.run(rid)["state"] == "已結案"
    if not (established and enabled):
        w.start_pending_memory()
        assert [schema for _, schema in fake.calls] == [REVIEW, REVIEW]
        assert db.branch(pid, "main")["memory"] == original
        assert not db.claim_memory(db.project(pid))
        return
    assert db.run(w.rid)["state"] == "完成"
    assert [schema for _, schema in fake.calls] == [REVIEW, REVIEW, MEMORY]
    assert all("not_approved" not in p and "local_changes" not in p for p, _ in fake.calls)
    assert db.branch(pid, "main")["memory"] == db.project(pid)["current"]
    assert "已同步" in w.dash.footer.text() and not w.notice.isVisible()
    assert w.dash.composer.isVisible()
    remote.assert_not_called()


def test_deferred_review_stays_quiet_until_project_reopens(window, opened, qtbot, monkeypatch):
    root, _, remote = opened
    w, db, pid = window, window.db, window.pid
    begin = Mock()
    monkeypatch.setattr(w, "begin", begin)
    db.configure(pid, {"auto_memory": True})
    original = db.memory_version(db.project(pid))
    w.go_home()
    put(root, "a.py", "a=2\n")
    commit(root, "second")
    w.welcome.resume.click()
    idle(qtbot, w)
    begin.assert_not_called()
    qtbot.waitUntil(w.notice.later.isVisible)
    assert w.notice.action.isVisible()
    pending = db.branch(pid, "main")
    assert pending["memory"] == pending["anchor"] == original != pending["tip"]
    assert not w.dash.composer.isVisible()
    qtbot.keyClick(w, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    begin.assert_not_called()
    w.notice.later.click()
    assert not w.notice.later.isVisible()
    assert w.dash.composer.isVisible()
    w.navigate(1)
    w.navigate(0)
    w.dash.prompt.setPlainText("未送出的草稿")
    w.dash.prompt.clear()
    w.refresh_btn.click()
    idle(qtbot, w)
    w.start_pending_memory()
    assert not w.notice.later.isVisible()
    assert db.branch(pid, "main") == pending
    begin.assert_not_called()
    remote.assert_called_once()
    w.go_home()
    w.welcome.resume.click()
    idle(qtbot, w)
    qtbot.waitUntil(w.notice.later.isVisible)
    begin.assert_not_called()
    assert w.notice.action.isVisible() and not db.runs(pid)


def test_deferral_is_scoped_to_the_current_version(window, opened, qtbot, monkeypatch):
    root, _, remote = opened
    w, db, pid = window, window.db, window.pid
    begin = Mock()
    monkeypatch.setattr(w, "begin", begin)
    db.configure(pid, {"auto_memory": True})
    for value in (2, 3):
        put(root, "a.py", f"a={value}\n")
        commit(root, f"version {value}")
        w.watch(force=True)
        idle(qtbot, w)
        qtbot.waitUntil(w.notice.later.isVisible)
        w.notice.later.click()
        assert not w.notice.later.isVisible()
    begin.assert_not_called()
    assert not db.runs(pid)
    remote.assert_not_called()


def test_adding_folder_requires_consent_to_build_initial_memory(
    window, tmp_path, qtbot, monkeypatch
):
    from test_branches import Pass

    from tracedesk.knowledge import MEMORY

    root = tmp_path / "folder"
    put(root, "a.py", "a=1\n")
    fake = Pass()
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    dialog = Mock(snap=capture(root))

    def accept():
        dialog.pid = window.db.add(
            root, root.name, "初始版本", "", dialog.snap, {"auto_memory": True}
        )
        return True

    dialog.exec.side_effect = accept
    monkeypatch.setattr("tracedesk.window.ProjectDialog", lambda *args: dialog)
    window.add(root)
    idle(qtbot, window)
    assert not window.notice.isVisible() and not fake.calls and not window.db.runs(dialog.pid)
    assert window.dash.composer.isVisible()
    monkeypatch.setattr("tracedesk.window.confirm", lambda *a: True)
    window.dash.more.click()
    window.memory.sync.click()
    idle(qtbot, window)
    run = window.db.run(window.rid)
    assert run["mode"] == LEARN and run["state"] == "完成"
    assert [schema for _, schema in fake.calls] == [MEMORY]
    window.start_pending_memory()
    assert not window.notice.isVisible()


def test_first_review_from_dashboard_and_notice_layout(window, tmp_path, qtbot, monkeypatch):
    from test_branches import Pass

    w = window
    root = tmp_path / "first"
    put(root, "example.py", "print('hello')\n")
    pid = w.db.add(root, root.name, "初始快照", "", capture(root), {"auto_memory": True})
    fake = Pass()
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    w.refresh(pid)
    idle(qtbot, w)
    assert not w.notice.isVisible()
    assert w.dash.go.text() == "審查第一版" and w.dash.composer.isVisible()
    assert "1 個文字檔" in w.dash.note.text()
    w.dash.preview.click()
    idle(qtbot, w)
    assert w.db.run(w.rid)["result"]["scope"]["first_review"] and not fake.calls
    w.dash.prompt.setPlainText("核對輸出文字")
    w.dash.go.click()
    idle(qtbot, w)
    review = w.db.run(w.rid)
    assert review["state"] == "待結案" and len(fake.calls) == 2
    assert review["result"]["scope"]["first_review"]
    assert w.dash.go.text() == "開始審查"
    w.notice.running("main")
    assert not w.dash.composer.isVisible() and not w.notice.later.isVisible()
    w.notice.display("手動選擇記憶版本", "尚未建立記憶。", "選擇版本")
    assert not w.dash.composer.isVisible() and w.notice.later.isVisible()
    w.notice.later.click()
    assert w.dash.composer.isVisible() and w.dash.prompt.toPlainText() == "核對輸出文字"


def test_manual_memory_update_keeps_review_pending(window, opened, qtbot, monkeypatch):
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
    assert options.pick.isVisible() and options.build.text() == "建立記憶"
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
    assert w.memory.snap.rev == latest
    settings = ui.Settings(w, db, pid)
    qtbot.addWidget(settings)
    settings.auto_memory.setChecked(True)
    settings.save()
    w.memory.load()
    assert db.project(pid)["settings"]["auto_memory"] and options.pick.isVisible()
    assert not db.project(pid)["settings"]["auto_review"]
    assert len(fake.calls) == 1


def test_legacy_worktree_opens_at_editable_head_and_respects_remote_setting(window, opened, qtbot):
    root, first, remote = opened
    pid = window.pid
    git(root, "switch", "feature")
    put(root, "a.py", "a=2\n")
    tip = commit(root, "new on feature")
    key = f"comparison:{pid}"
    window.db.set_pref(key, dict(branch="main", base_oid=first, uncommitted=True))
    window.refresh(pid)
    idle(qtbot, window)
    c = window.compare
    assert c.workspace and c.branch.currentData() == c.target.currentData() == "feature"
    assert c.base.currentData() == tip and c.branch.isEnabled() and c.base.isEnabled()
    assert "uncommitted" not in window.db.pref(key)
    assert window.db.project(pid)["ref"] == "main"
    remote.assert_not_called()
    window.db.configure(window.pid, {"remote": False})
    window.refresh_btn.click()
    idle(qtbot, window)
    remote.assert_not_called()
    window.db.configure(window.pid, {"remote": True})
    window.refresh_btn.click()
    idle(qtbot, window)
    remote.assert_called_once_with(root, "feature", tip)
    choose(c.base, first)
    idle(qtbot, window)
    assert c.workspace and c.base.currentData() == first
    window.refresh(pid)
    idle(qtbot, window)
    assert c.workspace and c.base.currentData() == first
    assert "uncommitted" not in window.db.pref(key)


def test_obsolete_first_read_cannot_resume_on_dashboard(window, opened, qtbot, monkeypatch):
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
    idle(qtbot, window)
    window.start_pending_memory()
    begin.assert_not_called()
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

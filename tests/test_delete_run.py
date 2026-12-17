import pytest
from PySide6.QtWidgets import QSystemTrayIcon

from tracedesk.engine import LOCAL, REVIEW_ONLY
from tracedesk.files import Problem
from tracedesk.sample import create_demo
from tracedesk.store import Store, now
from tracedesk.ui_kit import Job
from tracedesk.window import Main


def test_delete_run_preserves_project_and_shared_data(tmp_path):
    db = Store(tmp_path / "data")
    pid = create_demo(db)
    # Upgraded installations still have the old receipt table.
    db.execute(
        "CREATE TABLE handoffs(token TEXT, run INTEGER PRIMARY KEY REFERENCES runs ON DELETE CASCADE, received INTEGER)"
    )
    project = db.project(pid)
    vid = project["current"]
    db.remember(vid, [], ["unit"])
    first = db.new_run(pid, REVIEW_ONLY, "keep")
    db.update(first, state="完成", source=vid, target=vid)
    second = db.new_run(pid, REVIEW_ONLY, "delete")
    db.update(second, state="已結案", source=vid, target=vid)
    for rid in (first, second):
        db.execute("INSERT INTO handoffs VALUES (?,?,?)", "receipt", rid, 1)
        db.event(rid, "log")
        db.cache(rid, "key", {"foo": "bar"})
        db.execute(
            "INSERT INTO revisions(project,version,run,reason,stamp) VALUES(?,?,?,?,?)",
            pid,
            vid,
            rid,
            "review",
            now(),
        )
    db.execute("INSERT INTO waivers VALUES (?,?,?,?,?,?)", pid, "main", "cart.py", "a", "b", second)
    db.delete_run(pid, second)
    assert [r["id"] for r in db.runs(pid)] == [first]
    assert db.project(pid) == project
    assert db.snapshot(vid).files and db.done(vid) == ["unit"]
    for table in ("events", "cache", "handoffs", "revisions"):
        assert db.all(f"SELECT run FROM {table} WHERE run IS NOT NULL") == [{"run": first}]
    assert db.all("SELECT run FROM waivers") == [{"run": second}]
    assert not db.all("PRAGMA foreign_key_check")


def test_delete_run_checks_state_and_project(tmp_path):
    db = Store(tmp_path / "data")
    pid, other = create_demo(db), create_demo(db)
    rid = db.new_run(pid, LOCAL, "")
    for state in ("執行中", "排隊中"):
        db.update(rid, state=state)
        with pytest.raises(Problem, match="無法刪除"):
            db.delete_run(pid, rid)
    db.update(rid, state="失敗")
    with pytest.raises(Problem, match="找不到"):
        db.delete_run(other, rid)
    assert db.run(rid)["project"] == pid


def test_history_delete_cancel_filter_and_dashboard(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    db = Store(tmp_path / "data")
    pid = create_demo(db)
    first = db.new_run(pid, LOCAL, "earlier")
    db.update(first, state="完成")
    second = db.new_run(pid, LOCAL, "recent")
    db.update(second, state="失敗")
    w = Main(db, check_login=False)
    qtbot.addWidget(w)
    w.show()
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    w.dash.prompt.setPlainText("未送出")
    w.navigate(2)
    history = w.history
    assert history.delete_btn.isVisible() and history.delete_btn.isEnabled()
    confirmations = []

    def confirm(parent, title, message, ok):
        confirmations.append(message)
        return len(confirmations) > 1

    monkeypatch.setattr("tracedesk.panels.confirm", confirm)
    history.search.setText("recent")
    history.delete_btn.click()
    assert f"#{second}" in confirmations[0] and len(db.runs(pid)) == 2
    history.delete_btn.click()
    assert not history.delete_btn.isEnabled()
    assert history.search.text() == "recent" and history.table.topLevelItemCount() == 0
    assert w.rid == first and w.dash.result.isEnabled()
    assert w.pages.currentWidget() is history
    assert w.dash.prompt.toPlainText() == "未送出"
    history.search.clear()
    assert history.table.topLevelItemCount() == 1
    history.delete_btn.click()
    assert w.rid is None and not w.dash.result.isEnabled()
    assert not history.delete_btn.isEnabled()
    assert not db.runs(pid)
    queued = db.new_run(pid, LOCAL, "")
    db.update(queued, state="排隊中")
    history.load()
    assert not history.delete_btn.isEnabled()
    qtbot.waitUntil(
        lambda: not any(j.thread.isRunning() for j in w.findChildren(Job)), timeout=15000
    )

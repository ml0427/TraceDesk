import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QSystemTrayIcon

from tracedesk.bridge import Codex
from tracedesk.dialogs import ProjectDialog, Settings
from tracedesk.engine import LEARN, LOCAL, REVIEW_ONLY, WATCH
from tracedesk.files import capture, git, resolve_ref
from tracedesk.panels import ResultDialog
from tracedesk.sample import DEMO_REQUEST, create_demo
from tracedesk.store import Store
from tracedesk.ui_kit import Job, theme
from tracedesk.window import Main


@pytest.fixture(scope="session")
def themed_app(qapp):
    if os.name == "nt" and os.getenv("QT_QPA_PLATFORM") == "offscreen":
        for f in ("msjh.ttc", "msjhbd.ttc", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / f))
    theme(qapp)
    return qapp


@pytest.fixture
def window(qtbot, themed_app, tmp_path, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setattr(
        Codex, "ask", lambda *a, **kw: pytest.fail("unexpected subscription request")
    )
    w = Main(Store(tmp_path / "db"), check_login=False)
    qtbot.addWidget(w)
    w.show()
    yield w
    if w.control:
        w.control.stop.set()
    qtbot.waitUntil(lambda: not w.busy and not w.watching, timeout=20000)
    qtbot.waitUntil(
        lambda: not any(j.thread.isRunning() for j in w.findChildren(Job)), timeout=15000
    )
    if w.monitor:
        w.monitor.hide()
    w.hide()


def test_demo_navigate_and_monitor(qtbot, window):
    w = window
    assert w.welcome.isVisible()
    qtbot.mouseClick(w.welcome.demo, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.dash.prompt.toPlainText() == DEMO_REQUEST
    assert w.dash.mode.currentText() == LOCAL
    assert w.db.run(w.rid)["state"] == "完成"
    assert "2 個變更" in w.dash.console.toPlainText()
    assert w.dash.result.isEnabled()
    w.compact()
    assert w.monitor.isVisible() and not w.isVisible()
    assert "2 個變更" in w.monitor.log.toPlainText()
    w.restore()
    assert w.isVisible() and not w.monitor.isVisible()
    qtbot.mouseClick(w.nav[1], Qt.MouseButton.LeftButton)
    assert w.memory.isVisible()
    w.memory.search.setText("valid_quantity")
    assert w.memory.left.count() == 2
    w.memory.kind.setCurrentIndex(4)
    assert w.memory.left.count() == 2
    w.navigate(2)
    assert w.history.table.topLevelItemCount() == 1
    d = ResultDialog(w, w.db, w.rid)
    qtbot.addWidget(d)
    d.show()
    assert d.tabs.tabText(d.tabs.currentIndex()) == "相對上次驗收"
    assert len(d.tabs.currentWidget().paths) == 2
    d.close()


def test_add_scan_offline_and_switch(qtbot, tmp_path, window):
    root = tmp_path / "本機專案"
    root.mkdir()
    (root / "hello.py").write_bytes(b"x=1\n")
    d = ProjectDialog(window, window.db, str(root))
    qtbot.addWidget(d)
    d.show()
    qtbot.waitUntil(lambda: not d.working and d.ref.count() > 0, timeout=10000)
    d.learn.setChecked(False)
    qtbot.mouseClick(d.cont, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: d.snap is not None, timeout=10000)
    assert d.snap.files == {"hello.py": "x=1\n"}
    d.patterns.setPlainText("*.csv")
    assert d.snap is None
    d.scan()
    qtbot.waitUntil(lambda: d.snap is not None, timeout=10000)
    d.scan()
    qtbot.waitUntil(lambda: bool(d.pid), timeout=10000)
    window.refresh(d.pid)
    assert window.pid == d.pid
    assert window.dash.mode.currentText() == REVIEW_ONLY
    assert window.db.project(d.pid)["patterns"] == "*.csv"
    # Rules persist per project.
    s = Settings(window, window.db, d.pid)
    qtbot.addWidget(s)
    s.rules.setPlainText("使用繁體中文")
    s.save()
    second = create_demo(window.db)
    window.refresh(second)
    assert window.db.project(second)["settings"]["rules"] == ""
    window.projects.setCurrentIndex(window.projects.findData(d.pid))
    assert window.db.project(window.pid)["settings"]["rules"] == "使用繁體中文"
    assert window.dash.prompt.toPlainText() == ""


def test_controlled_review_and_pending_report(qtbot, window, monkeypatch):
    w = window
    w.refresh(create_demo(w.db))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))

    def fake(self, prompt, schema, opts, control, log):
        if "cards" in schema["properties"]:
            return {"cards": []}, {}
        return {"verdict": "PASS", "summary": "已比對需求", "findings": []}, {
            "input_tokens": 10,
            "output_tokens": 2,
        }

    monkeypatch.setattr(Codex, "ask", fake)
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    w.run_new()
    assert not w.dash.go.isEnabled() and not w.projects.isEnabled()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "待驗收"
    assert "待驗收" in w.dash.state.text()
    assert "24 tokens" in w.dash.usage.text()
    assert w.projects.isEnabled()
    w.navigate(2)
    assert w.history.table.topLevelItem(0).text(2) == "待驗收"


def test_pause_stop_and_retry(qtbot, window, monkeypatch):
    w = window
    w.refresh(create_demo(w.db))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))

    def wait_for_stop(self, prompt, schema, opts, control, log):
        if not control.stop.wait(timeout=4):
            raise AssertionError("not stopped")
        control.check()

    monkeypatch.setattr(Codex, "ask", wait_for_stop)
    w.begin(LEARN, "")
    w.pause()
    assert w.control.pause.is_set() and w.dash.pause.text() == "繼續"
    w.pause()
    assert not w.control.pause.is_set()
    w.stop()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "已停止"
    monkeypatch.setattr(Codex, "ask", lambda *a: ({"cards": []}, {}))
    w.begin(LEARN, "", w.rid)
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "完成"


def test_commit_trigger_only_when_clean(qtbot, tmp_path, window, monkeypatch):
    w = window
    root = tmp_path / "git"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    path = root / "a.py"
    path.write_bytes(b"x=1\n")
    git(root, "add", "--all")
    git(root, "commit", "-m", "start")
    pid = w.db.add(
        root,
        "sample",
        "HEAD",
        "",
        capture(root, "HEAD"),
        {"watch": True, "watch_oid": resolve_ref(root, "HEAD")},
    )
    w.refresh(pid)
    path.write_bytes(b"x=2\n")
    git(root, "commit", "-am", "next")
    path.write_bytes(b"x=3\n")
    w.watch()
    qtbot.waitUntil(lambda: not w.watching, timeout=20000)
    assert w.rid is None
    path.write_bytes(b"x=2\n")
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))

    def fake(self, prompt, schema, opts, control, log):
        assert "x=3" not in prompt
        if "cards" in schema["properties"]:
            return {"cards": []}, {}
        return {"verdict": "PASS", "summary": "已比對", "findings": []}, {}

    monkeypatch.setattr(Codex, "ask", fake)
    w.watch()
    qtbot.waitUntil(lambda: not w.watching and not w.busy, timeout=25000)
    assert w.db.run(w.rid)["mode"] == WATCH
    assert w.db.run(w.rid)["state"] == "待驗收"
    assert w.db.run(w.rid)["result"]["watched_commit"] == resolve_ref(root, "HEAD")


def test_select_exact_source_and_unlock(qtbot, window, monkeypatch):
    w = window
    pid = create_demo(w.db)
    w.refresh(pid)
    w.navigate(1)
    m = w.memory
    m.kind.setCurrentIndex(4)
    m.search.setText("cart.py")
    assert m.left.item(0).text() == "cart.py"
    assert m.right.find("return price * valid_quantity(quantity)")
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *a: True)
    qtbot.mouseClick(m.pin, Qt.MouseButton.LeftButton)
    assert w.db.project(pid)["settings"]["pins"] == [
        dict(path="cart.py", quote="return price * valid_quantity(quantity)")
    ]
    assert m.kind.currentText() == "鎖定原文"
    qtbot.mouseClick(m.pin, Qt.MouseButton.LeftButton)
    assert w.db.project(pid)["settings"]["pins"] == []


def test_return_home_and_restore_demo(qtbot, window):
    w = window
    assert not w.home_button.isVisible()
    qtbot.mouseClick(w.welcome.demo, Qt.MouseButton.LeftButton)
    assert not w.home_button.isEnabled()
    w.go_home()
    assert w.pid
    qtbot.waitUntil(lambda: not w.busy, timeout=15000)
    pid, rid = w.pid, w.rid
    assert w.home_button.isEnabled()
    w.navigate(1)
    qtbot.mouseClick(w.home_button, Qt.MouseButton.LeftButton)
    assert w.welcome.isVisible() and w.pid is None
    assert w.welcome.recent.currentData() == pid and w.welcome.resume.isVisible()
    assert not w.home_button.isVisible() and not w.mini.isVisible()
    assert w.db.pref("home") and w.db.run(rid)["state"] == "完成"
    w.run_new()
    w.watch()
    assert not w.busy and not w.watching
    qtbot.mouseClick(w.welcome.resume, Qt.MouseButton.LeftButton)
    assert (w.pid, w.rid) == (pid, rid)
    assert w.dash.isVisible() and w.dash.prompt.toPlainText() == DEMO_REQUEST
    assert not w.db.pref("home")
    w.navigate(2)
    assert w.history.table.topLevelItemCount() == 1
    qtbot.keyClick(w, Qt.Key.Key_Home, Qt.KeyboardModifier.AltModifier)
    qtbot.waitUntil(lambda: w.welcome.isVisible())
    assert len(w.db.projects()) == 1


def test_home_persists_and_can_open_another_project(qtbot, window):
    w = window
    first = create_demo(w.db)
    second = create_demo(w.db)
    w.refresh(first)
    w.go_home()
    restored = Main(w.db, check_login=False)
    qtbot.addWidget(restored)
    restored.show()
    assert restored.welcome.isVisible() and restored.welcome.recent.currentData() == first
    choose = restored.welcome.recent
    choose.setCurrentIndex(choose.findData(second))
    restored.welcome.resume.click()
    assert restored.pid == second and restored.dash.isVisible()
    assert len(restored.db.projects()) == 2
    restored.go_home()
    restored.welcome.recent.setCurrentIndex(restored.welcome.recent.findData(first))
    restored.welcome.resume.click()
    assert restored.pid == first
    restored.hide()

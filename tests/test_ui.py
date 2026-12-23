import os
from pathlib import Path

import pytest
import test_engine as cases
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QSystemTrayIcon

from tracedesk.bridge import Codex
from tracedesk.dialogs import ProjectDialog, Settings
from tracedesk.engine import LEARN, LOCAL, RANGE, REVIEW_ONLY
from tracedesk.files import capture, git
from tracedesk.panels import ResultDialog
from tracedesk.sample import DEMO_REQUEST, create_demo
from tracedesk.store import Store
from tracedesk.ui_kit import Job, theme
from tracedesk.window import Main


@pytest.fixture(scope="session")
def themed_app(qapp):
    # Imported fixtures can run once per module against the same QApplication.
    # Replacing its native style again with existing widgets can crash Qt.
    if qapp.property("traceDeskThemeReady"):
        return qapp
    if os.name == "nt" and os.getenv("QT_QPA_PLATFORM") == "offscreen":
        for f in ("msjh.ttc", "msjhbd.ttc", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / f))
    theme(qapp)
    qapp.setProperty("traceDeskThemeReady", True)
    return qapp


@pytest.fixture
def window(qtbot, themed_app, tmp_path, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setattr(
        Codex, "ask", lambda *a, **kw: pytest.fail("unexpected subscription request")
    )
    monkeypatch.setattr(Codex, "models", lambda self: {})
    w = Main(Store(tmp_path / "db"), check_login=False)

    # pytest-qt calls deleteLater even if closeEvent() deliberately defers
    # closing a busy window. Drain the native threads before its automatic teardown.
    def drain(widget):
        if widget.control:
            widget.control.stop.set()
        qtbot.waitUntil(lambda: not widget.busy and not widget.watching, timeout=20000)
        qtbot.waitUntil(
            lambda: not any(j.thread.isRunning() for j in widget.findChildren(Job)), timeout=15000
        )
        if widget.monitor:
            widget.monitor.hide()

    qtbot.addWidget(w, before_close_func=drain)
    w.show()
    return w


def test_index_confirmation_on_worker_and_reopen(qtbot, window, monkeypatch):
    from tracedesk.index_dialog import IndexDialog

    w = window
    pid = create_demo(w.db)
    root = Path(w.db.project(pid)["root"])
    (root / "a.py").write_bytes(b"a=1")
    (root / "b.py").write_bytes(b"b=1")
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    seen = []

    def confirm(dlg):
        seen.append([dlg.files.item(i).text() for i in range(dlg.files.count())])
        dlg.files.item(0).setCheckState(Qt.CheckState.Checked)
        dlg.remember.setChecked(True)
        dlg.accept()
        return True

    monkeypatch.setattr(IndexDialog, "exec", confirm)
    qtbot.waitUntil(lambda: not w.watching)
    w.dash.preview.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert seen == [["a.py", "b.py"]]
    run = w.db.run(w.rid)
    assert run["state"] == "完成", run
    assert "a.py" in run["result"]["changes"] and "b.py" not in run["result"]["changes"]
    w.navigate(1)
    assert "a.py" in {r.path for r in w.memory.records if r.kind == 4}
    w.memory.new_files.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=15000)
    assert seen[-1] == ["b.py"]
    assert "b.py" in {r.path for r in w.memory.records if r.kind == 4}


def test_demo_navigate_and_monitor(qtbot, window):
    w = window
    assert w.welcome.isVisible()
    assert not hasattr(w.welcome, "demo")
    w.refresh(create_demo(w.db))
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    qtbot.waitUntil(lambda: not w.watching)
    w.dash.preview.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.dash.prompt.toPlainText() == DEMO_REQUEST
    assert w.db.run(w.rid)["mode"] == LOCAL
    assert w.db.run(w.rid)["state"] == "完成"
    assert "2 個變更" in w.dash.console.toPlainText()
    assert w.dash.result.isEnabled()
    w.mini.click()
    assert w.monitor.isVisible() and not w.isVisible()
    assert "2 個變更" in w.monitor.log.toPlainText()
    w.restore()
    assert w.isVisible() and not w.monitor.isVisible()
    qtbot.mouseClick(w.nav[1], Qt.MouseButton.LeftButton)
    assert w.memory.isVisible()
    w.memory.search.setText("valid_quantity")
    assert len(w.memory.left.entries) == 2
    w.memory.kind.setCurrentIndex(4)
    assert w.memory.left.topLevelItemCount() == 2
    w.navigate(2)
    assert w.history.table.topLevelItemCount() == 1
    d = ResultDialog(w, w.db, w.rid)
    qtbot.addWidget(d)
    d.show()
    assert d.tabs.tabText(d.tabs.currentIndex()) == "檔案差異"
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
    assert not d.auto_review.isEnabled() and not d.auto_memory.isEnabled()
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
    assert window.dash.go.text() == "開始審查" and window.compare.workspace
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


def test_expand_prompt_keeps_draft_and_review_controls(qtbot, window):
    from tracedesk.bridge import Control

    w = window
    w.resize(910, 726)
    w.refresh(create_demo(w.db))
    qtbot.waitUntil(lambda: not w.watching)
    d = w.dash
    text = "\n".join(f"第 {i} 行需求" for i in range(60))
    d.prompt.setPlainText(text)
    original = d.prompt.height()
    assert not d.expand.isChecked() and original <= 58
    cursor = d.prompt.textCursor()
    cursor.setPosition(95)
    cursor.setPosition(100, cursor.MoveMode.KeepAnchor)
    d.prompt.setTextCursor(cursor)
    bar = d.prompt.verticalScrollBar()
    bar.setValue(12)
    d.expand.click()
    qtbot.waitUntil(lambda: d.prompt.height() >= 3 * original)
    assert d.expand.text() == "收合需求"
    assert d.prompt.textCursor().selection().toPlainText() == text[95:100]
    assert bar.value() == 12
    assert not d.prompt.isReadOnly()
    assert d.flow.isVisible() and d.console.isVisible()
    w.control = Control()
    w.set_busy(True)
    try:
        w.resize(730, 576)
        qtbot.waitUntil(lambda: not d.flow.isVisible())
        assert d.expand.isEnabled() and d.prompt.isReadOnly()
        assert d.console.isVisible() and d.console.height() >= 40
        assert d.halt.isVisible() and d.pause.isVisible() and d.state.isVisible()
        qtbot.waitUntil(lambda: d.prompt.height() > original)
        d.expand.click()
        qtbot.waitUntil(lambda: d.prompt.height() <= 58 and d.flow.isVisible())
        assert d.expand.text() == "展開需求" and not d.go.isEnabled()
        d.expand.click()
        qtbot.waitUntil(lambda: d.prompt.height() > original and not d.flow.isVisible())
        w.resize(910, 726)
        qtbot.waitUntil(lambda: d.flow.isVisible() and d.prompt.height() >= 3 * original)
        assert d.prompt.toPlainText() == text and d.prompt.isReadOnly()
    finally:
        w.set_busy(False)
    d.expand.click()
    qtbot.waitUntil(lambda: d.prompt.height() == original)
    assert not d.prompt.isReadOnly() and d.prompt.toPlainText() == text


def test_manual_prompt_scrolls_while_review_is_locked(qtbot, window):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    w = window
    w.refresh(create_demo(w.db))
    qtbot.waitUntil(lambda: not w.watching)
    prompt = w.dash.prompt
    text = "\n\n".join(f"〔12/13 11:{i:02d}〕 第 {i} 則需求" for i in range(8))
    prompt.setPlainText(text)
    w.set_busy(True)
    try:
        bar = prompt.verticalScrollBar()
        qtbot.waitUntil(lambda: bar.isVisible() and bar.maximum() > 0)
        viewport = prompt.viewport()
        pos = viewport.rect().center()
        wheel = QWheelEvent(
            pos,
            viewport.mapToGlobal(pos),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(viewport, wheel)
        assert bar.value() > 0
        bar.setValue(0)
        start = QPoint(bar.width() // 2, 5)
        end = QPoint(start.x(), bar.height() - 2)
        qtbot.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
        qtbot.mouseMove(bar, pos=end)
        qtbot.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=end)
        assert bar.value() == bar.maximum()
        assert prompt.isReadOnly() and not w.dash.go.isEnabled()
        prompt.selectAll()
        assert prompt.textCursor().hasSelection()
        qtbot.keyClick(prompt, Qt.Key.Key_X)
        assert prompt.toPlainText() == text
    finally:
        w.set_busy(False)
    assert not prompt.isReadOnly()
    assert w.dash.preview.isEnabled() and prompt.verticalScrollBar().isEnabled()


def test_controlled_review_and_pending_report(qtbot, window, monkeypatch):
    w = window
    w.refresh(create_demo(w.db))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))

    def fake(self, prompt, schema, opts, control, log):
        if "cards" in schema["properties"]:
            return {"cards": []}, {}
        return {
            "verdict": "PASS",
            "summary": "已比對需求",
            "findings": [],
            "reader": dict(goal="", change="", effects=[], clarification="", concern=""),
        }, {
            "input_tokens": 10,
            "output_tokens": 2,
        }

    monkeypatch.setattr(Codex, "ask", fake)
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    qtbot.waitUntil(lambda: not w.watching)
    w.run_new()
    assert not w.dash.go.isEnabled() and not w.projects.isEnabled()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "待結案"
    assert "待結案" in w.dash.state.text()
    assert "24 tokens" in w.dash.usage.text()
    assert w.projects.isEnabled()
    w.navigate(2)
    assert w.history.table.topLevelItem(0).text(2) == "待結案"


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
    assert w.dash.more.text() == "建立專案記憶"
    monkeypatch.setattr("tracedesk.window.confirm", lambda *args: True)
    w.dash.more.click()
    qtbot.waitUntil(lambda: not w.watching)
    assert w.memory.sync.isVisible() and w.db.run(w.rid)["state"] == "已停止"
    w.memory.sync.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "完成"


def test_execution_record_follows_live_review_pause_and_failure(qtbot, window, monkeypatch):
    from threading import Event

    from test_engine import Fake, finding, review

    from tracedesk.files import Problem

    w, d = window, window.dash
    w.resize(1020, 790)
    w.refresh(create_demo(w.db))
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    release = Event()
    item = finding() | dict(
        level="待查實作",
        issue="未滿 500 元時運費會調整為 70 元嗎？",
        evidence="若仍使用原費率，結帳會少收 10 元。",
        path="cart.py",
        line=12,
    )

    def respond():
        assert release.wait(15)
        return dict(
            outcome="疑慮排除",
            reason="原文已套用新費率。",
            path="cart.py",
            quote="else 70",
            issue="",
            action="",
            question="",
        )

    fake = Fake(review("UNCERTAIN", [item]), respond, Problem("後續審查無法執行"))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: fake)
    d.prompt.setPlainText(DEMO_REQUEST)
    qtbot.waitUntil(lambda: not w.watching)
    w.run_new()
    panel = d.record
    try:
        qtbot.waitUntil(
            lambda: panel.current.get("stage") == "補查實作" and panel.waiting, timeout=30000
        )
        assert panel.goal.title.full == item["issue"]
        assert panel.goal.reason.full == item["evidence"]
        assert "cart.py" in panel.goal.position.text() and "第 12 行" in panel.goal.position.text()
        assert panel.history.isVisible() and not d.console.isVisible()
        w.navigate(2)
        w.history.open()
        assert d.isVisible()
        w.compact()
        assert w.monitor.goal.title.full == item["issue"]
        assert "等待模型回覆" in w.monitor.goal.status.text()
        w.restore()
        w.resize(730, 576)
        d.expand.click()
        panel.toggle.click()
        qtbot.waitUntil(lambda: d.console.isVisible() and d.console.height() >= 40)
        assert panel.goal.title.height() >= panel.goal.title.fontMetrics().height()
        assert d.halt.isVisible() and d.pause.isVisible()
        panel.toggle.click()
        d.expand.click()
        w.resize(910, 726)
        w.pause()
        assert "結束後暫停" in panel.goal.status.text()
    finally:
        release.set()
    qtbot.waitUntil(lambda: d.state.text() == "已暫停", timeout=15000)
    assert not panel.waiting and len(fake.calls) == 2
    assert any(e["outcome"] == "已排除" for e in panel.events)
    w.pause()
    qtbot.waitUntil(lambda: not w.busy, timeout=15000)
    assert "失敗" in panel.goal.status.text() and "後續審查" in panel.goal.reason.text()
    assert panel.events == w.db.run(w.rid)["result"]["activity"]
    assert not panel.waiting and d.result.isEnabled()


def test_history_keeps_reader_position_and_escapes_long_text(qtbot, window):
    from PySide6.QtCore import QPoint

    w = window
    w.refresh(create_demo(w.db))
    w.resize(910, 726)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    panel = w.dash.record
    rid = w.db.new_run(w.pid, REVIEW_ONLY, "核對邊界")
    panel.begin(w.db.run(rid), REVIEW_ONLY, "購物車範例")
    event = dict(stage="補查引用", stamp="2026-12-17T09:42:13", goal="g", outcome="")
    for n in range(35):
        panel.add_event(event | dict(title=f"檢查第 {n} 個條件"))
    tree = panel.history
    qtbot.waitUntil(lambda: tree.verticalScrollBar().maximum() >= 20)
    tree.verticalScrollBar().setValue(12)
    anchor = tree.itemAt(QPoint(10, 5))
    assert anchor and anchor.text(2) == "檢查第 22 個條件"
    title = "<img src='example.invalid'>" + "極長內容" * 100
    panel.add_event(event | dict(title=title, path="a/" * 200 + "main.py", line=123))
    qtbot.waitUntil(lambda: panel.goal.position.isVisible())
    assert tree.itemAt(QPoint(10, 5)) is anchor
    assert panel.goal.title.textFormat() == Qt.TextFormat.PlainText
    assert panel.goal.title.text().endswith("…")
    assert "第 123 行" in panel.goal.position.text()
    assert w.width() == 910


def test_branch_follows_commit_while_dirty(qtbot, tmp_path, window, monkeypatch):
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
        {"auto_review": False, "auto_memory": False, "remote": False},
    )
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    path.write_bytes(b"x=2\n")
    git(root, "commit", "-am", "next")
    path.write_bytes(b"x=3\n")
    w.watch()
    qtbot.waitUntil(lambda: not w.watching, timeout=20000)
    assert w.rid is None
    assert w.pending_btn.isVisible()
    assert w.branch.currentText() == "main" and "next" in w.compare.base.display()
    assert w.projects.currentText() == "sample"
    assert w.db.snapshot(w.db.project(pid)["current"]).files["a.py"] == "x=2\n"
    assert path.read_bytes() == b"x=3\n"
    assert w.compare.workspace and w.dash.go.text() == "開始審查"
    w.dash.preview.click()
    qtbot.waitUntil(lambda: not w.watching and not w.busy, timeout=15000)
    assert w.db.run(w.rid)["result"]["changes"] == ["a.py"]


def test_comparison_header_follows_the_selected_endpoints(window, qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QStyleOptionComboBox
    from test_branches import commit, make, put

    from tracedesk.baseline import head

    w = window
    root = make(tmp_path / "sample-merchant-client-api")
    put(root, "a.py", "a=1\n")
    first = commit(root, "初始提交")
    put(root, "a.py", "a=2\n")
    main = commit(root, "第二次修改")
    topic = "feature-adjust-notification-email-layout"
    git(root, "switch", "-c", topic)
    put(root, "a.py", "a=3\n")
    tip = commit(root, "第三次修改")
    put(root, "a.py", "a=4\n")
    pid = w.db.add(
        root,
        root.name,
        "main",
        "",
        capture(root, "main"),
        {"auto_review": False, "auto_memory": False, "remote": False},
    )
    c = w.compare

    def idle():
        qtbot.waitUntil(lambda: not w.watching and not w.busy, timeout=30000)

    def choose(pick, value):
        i = pick.findData(value)
        assert i >= 0 and pick.isEnabled()
        pick.setCurrentIndex(i)
        pick.activated.emit(i)
        idle()

    w.resize(870, 726)
    w.refresh(pid)
    idle()
    assert c.workspace and c.target.currentData() == topic
    assert {c.target.itemData(i) for i in range(c.target.count())} == {"main", topic}
    assert [c.end.itemData(i) for i in range(c.end.count())] == ["", tip]
    assert c.end.currentText() == "目前工作區"
    assert c.base.currentData() == main and main[:8] in c.base.display()
    assert "第二次修改" in c.base.display() and main in c.base.toolTip()

    # The Git worker can finish before Qt has applied the new column widths.
    def check_branch_text():
        option = QStyleOptionComboBox()
        c.target.initStyleOption(option)
        assert option.currentText == topic

    qtbot.waitUntil(check_branch_text)
    assert c.branch.x() == c.target.x() and c.base.x() == c.end.x()
    choose(c.base, first)
    assert not w.db.runs(pid)
    w.dash.prompt.setPlainText("保留這份草稿")
    w.dash.preview.click()
    idle()
    preview = w.db.run(w.rid)
    assert preview["mode"] == LOCAL and not preview["request"]
    assert w.db.manifest(preview["parent"])["rev"] == first
    assert w.db.snapshot(preview["target"]).files == {"a.py": "a=4\n"}
    assert w.dash.prompt.toPlainText() == "保留這份草稿"
    assert c.base.currentData() == first
    choose(c.end, tip)
    assert not c.workspace
    w.dash.preview.click()
    idle()
    preview = w.db.run(w.rid)
    assert preview["result"]["scope"]["target_branch"] == topic
    assert w.db.snapshot(preview["target"]).files == {"a.py": "a=3\n"}
    choose(c.target, "main")
    assert c.end.currentData() == main
    w.refresh(pid)
    idle()
    assert c.base.currentData() == first and c.end.currentData() == main
    choose(c.end, "")
    assert c.workspace and c.target.currentData() == topic
    assert c.branch.currentData() == "main" and c.base.currentData() == first
    assert c.branch.isEnabled() and c.base.isEnabled()
    choose(c.branch, topic)
    assert c.base.currentData() == tip and c.workspace
    assert "HEAD" in c.base.display() and "HEAD" in c.base.currentText()
    assert "未提交" in w.dash.note.text()
    assert c.branch.isEnabled() and c.base.isEnabled()
    w.dash.preview.click()
    idle()
    work = w.db.run(w.rid)
    assert work["state"] == "完成", work["result"].get("error")
    assert work["result"]["scope"]["base"] == tip
    assert w.db.snapshot(work["parent"]).files == {"a.py": "a=3\n"}
    assert w.db.snapshot(work["target"]).files == {"a.py": "a=4\n"}
    assert w.db.project(pid)["ref"] == "main"
    w.refresh(pid)
    idle()
    assert c.workspace and c.base.currentData() == tip
    calls = []
    monkeypatch.setattr(w, "begin", lambda mode, text, initial: calls.append((mode, text, initial)))
    w.dash.preview.click()
    w.dash.go.click()
    assert [m for m, _, _ in calls[-2:]] == [LOCAL, REVIEW_ONLY]
    for _, _, initial in calls[-2:]:
        assert initial["workspace_selection"] == dict(
            branch=topic, base=tip, pinned=True, project_ref="main", head=topic, tip=tip
        )
    choose(c.base, first)
    choose(c.target, "main")
    assert c.base.currentData() == first and c.end.currentData() == main
    w.dash.go.click()
    assert calls[-1][0] == RANGE and calls[-1][2]["interval"] == [first, main]
    choose(c.end, "")
    assert c.workspace and c.branch.currentData() == topic and c.base.currentData() == first
    w.dash.go.click()
    assert calls[-1][0] == REVIEW_ONLY and calls[-1][2]["workspace_selection"]["base"] == first
    assert head(root) == (topic, tip)


def test_comparison_loading_failure_and_folder_status(qtbot, window, monkeypatch):
    from tracedesk.baseline import FIXED
    from tracedesk.comparison import LOADING, WORK
    from tracedesk.files import Problem

    w = window
    c = w.compare
    pid = create_demo(w.db)
    w.refresh(pid)
    for pick in (c.base, c.end):
        assert pick.currentIndex() == 0 and pick.currentText() == LOADING
        assert not pick.isEnabled() and not pick.placeholderText()
    qtbot.waitUntil(lambda: not w.watching)
    assert c.base.currentText() == FIXED and c.end.currentText() == WORK

    def fail(*args):
        raise Problem("Git 讀取逾時")

    monkeypatch.setattr("tracedesk.window.sync", fail)
    w.watch(force=True, preference={})
    assert c.end.currentText() == LOADING
    qtbot.waitUntil(lambda: not w.watching)
    assert "Git 讀取逾時" in c.base.currentText()
    assert "讀取失敗" in c.end.currentText()
    assert not w.dash.go.isEnabled() and not w.dash.preview.isEnabled()


def test_comparison_version_paging_and_stale_choices(qtbot, window, tmp_path, monkeypatch):
    from tracedesk.comparison import MORE
    from tracedesk.files import Problem

    c = window.compare
    first, last = "a" * 40, "b" * 40
    data = dict(head="main", tip=last, names=["main"], ref="main", oid=last)
    rows = [("2026-10-02  ·  bbbbbbbbbb  ·  後一版", last)]
    older = ("2026-10-01  ·  aaaaaaaaaa  ·  早一版", first)
    pages = ((rows, first), ([], ""))
    c.update_choices(tmp_path, data, {}, pages)
    assert c.base.itemText(1) == MORE
    monkeypatch.setattr(
        "tracedesk.comparison.commit_page", lambda root, oid, *, exclude: ([older], "")
    )
    c.base.setCurrentIndex(1)
    c.base.activated.emit(1)
    qtbot.waitUntil(lambda: not c.paging)
    assert c.base.currentData() == last and c.base.itemData(1) == first
    assert c.end.findData(last) < 0 and c.end.findData(first) < 0
    c.update_choices(tmp_path, data, {"base_oid": "d" * 40}, pages)
    assert c.base.currentIndex() == -1
    assert "無法確認原提交" in c.base.placeholderText()
    with pytest.raises(Problem, match="重新選擇"):
        c.parameters()
    c.update_choices(tmp_path, data, {"target": "gone", "target_oid": first}, (pages[0], ([], "")))
    assert not c.workspace and c.target.currentIndex() == -1
    assert "找不到原分支" in c.target.placeholderText()
    assert "請先選擇目標分支" in c.end.placeholderText()
    with pytest.raises(Problem, match="重新選擇"):
        c.parameters()
    c.reset("main")
    assert c.target.currentText() == "工作區"
    assert all(p.currentText() == "正在讀取提交紀錄…" for p in (c.base, c.end))
    c.update_choices(tmp_path, data, {"target": "main"}, (pages[0], ([], "")))
    assert c.end.currentIndex() == -1 and "沒有可審查的提交" in c.end.placeholderText()
    c.update_choices(tmp_path, data, {}, pages)
    assert c.base.currentData() == last and c.workspace
    assert not c.end.placeholderText()


def test_selecting_a_range_does_not_start_memory_or_review(window, qtbot, monkeypatch):
    w = window
    pid = create_demo(w.db)
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching)
    w.db.configure(pid, {"auto_memory": True})
    w.baseline = {"oid": "a" * 40}
    monkeypatch.setattr(w.db, "branch", lambda *a: {"learn": True})
    monkeypatch.setattr(w.db, "claim_memory", lambda *a: pytest.fail("unexpected auto-memory"))
    monkeypatch.setattr(w, "begin", lambda *a, **kw: pytest.fail("unexpected review"))
    w.compare.data = w.baseline
    w.compare.end.addItem("測試提交", "b" * 40)
    w.compare.end.setCurrentIndex(1)
    assert not w.compare.workspace
    w.start_pending_memory()
    assert w.dash.go.text() == "開始審查"
    assert "測試" not in w.dash.footer.text()


def test_select_exact_source_and_unlock(qtbot, window, monkeypatch):
    w = window
    pid = create_demo(w.db)
    w.refresh(pid)
    w.navigate(1)
    m = w.memory
    m.kind.setCurrentIndex(4)
    m.search.setText("cart.py")
    assert m.left.topLevelItem(0).text(0) == "cart.py"
    assert m.right.find("return price * valid_quantity(quantity)")
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *a: True)
    qtbot.mouseClick(m.pin, Qt.MouseButton.LeftButton)
    assert w.db.project(pid)["settings"]["pins"] == [
        dict(path="cart.py", quote="return price * valid_quantity(quantity)")
    ]
    assert m.kind.currentText() == "鎖定原文"
    qtbot.mouseClick(m.pin, Qt.MouseButton.LeftButton)
    assert w.db.project(pid)["settings"]["pins"] == []


def test_memory_grouping_search_sort_and_pin(qtbot, window, monkeypatch):
    w = window
    pid = create_demo(w.db)
    vid = w.db.project(pid)["current"]
    cards = [
        dict(
            category="測試",
            title="項目 10",
            detail="滿額測試",
            path="test_cart.py",
            line=9,
            quote="def test_shipping(self):",
        ),
        dict(
            category="業務邏輯",
            title="項目 3",
            detail="運費金額",
            path="cart.py",
            line=11,
            quote="def shipping(amount):",
        ),
        dict(
            category="測試",
            title="項目 2",
            detail="數量測試",
            path="test_cart.py",
            line=6,
            quote="def test_negative(self):",
        ),
        dict(
            category="業務邏輯",
            title="項目 12",
            detail="購物車數量",
            path="cart.py",
            line=3,
            quote="def valid_quantity(quantity):",
        ),
    ]
    w.db.remember(vid, cards, [])
    w.refresh(pid)
    w.navigate(1)
    m = w.memory
    tree = m.left
    assert tree.topLevelItem(0).text(0) == "專案概覽"
    m.kind.setCurrentText("AI 記憶")
    assert list(tree.groups) == [(1, "業務邏輯"), (1, "測試")]
    group = tree.groups[(1, "業務邏輯")]
    assert "(2)" in group.text(0)
    assert [group.child(i).text(0) for i in range(2)] == ["項目 3", "項目 12"]
    tree.setCurrentItem(group.child(1))
    m.sort.setCurrentText("依標題")
    assert [r.title for r in tree.entries] == ["項目 2", "項目 3", "項目 10", "項目 12"]
    assert tree.current_entry().title == "項目 12" and "購物車數量" in m.right.toPlainText()
    m.sort.setCurrentText("依來源檔案")
    assert [r.line for r in tree.entries] == [3, 11, 6, 9]
    assert w.db.pref("memory_sort") == "依來源檔案"
    assert "cart.py:3" in tree.currentItem().toolTip(0)
    assert tree.current_entry().quote == "def valid_quantity(quantity):"
    m.toggle.click()
    assert not any(g.isExpanded() for g in tree.groups.values()) and m.pin.isHidden()
    m.search.setText("項目 12")
    assert len(tree.groups) == 1 and tree.currentItem().parent().isExpanded()
    assert "1 筆" in m.hint.text() and "購物車數量" in m.right.toPlainText()
    assert tree.horizontalScrollBar().maximum() == 0
    m.search.setText("no matching results")
    assert not tree.entries and not m.pin.isVisible() and "尚無相符" in m.right.toPlainText()
    m.search.clear()
    m.toggle.click()
    assert all(g.isExpanded() for g in tree.groups.values())
    tree.setCurrentItem(tree.groups[(1, "cart.py")].child(0))
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *args: True)
    qtbot.mouseClick(m.pin, Qt.MouseButton.LeftButton)
    assert w.db.project(pid)["settings"]["pins"] == [dict(path="cart.py", quote=cards[3]["quote"])]
    assert w.db.cards(vid) == cards


def test_memory_source_names_and_existing_order():
    from tracedesk.memory_tree import MemoryEntry, ordered

    entries = [
        MemoryEntry(1, "收款", "", p, "業務邏輯", line)
        for p, line in [
            ("z/b2.py", 40),
            ("a/c.py", 1),
            ("z/b2.py", 10),
            ("a/b2.py", 12),
            ("a/b10.py", 4),
        ]
    ]
    entries.extend([MemoryEntry(7, "最新", ""), MemoryEntry(7, "較早", "")])
    result = ordered(entries, "依來源檔案")
    assert [(e.path, e.line) for e in result if e.kind == 1] == [
        ("a/b2.py", 12),
        ("z/b2.py", 10),
        ("z/b2.py", 40),
        ("a/b10.py", 4),
        ("a/c.py", 1),
    ]
    assert [e.title for e in result if e.kind == 7] == ["最新", "較早"]


def test_return_home_and_restore_demo(qtbot, window):
    w = window
    assert not w.home_button.isVisible()
    assert not hasattr(w.welcome, "demo")
    w.refresh(create_demo(w.db))
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    qtbot.waitUntil(lambda: not w.watching)
    w.dash.preview.click()
    assert not w.home_button.isEnabled()
    w.go_home()
    assert w.pid
    qtbot.waitUntil(lambda: not w.busy and not w.watching, timeout=15000)
    pid, rid = w.pid, w.rid
    assert w.home_button.isEnabled()
    w.navigate(1)
    qtbot.mouseClick(w.home_button, Qt.MouseButton.LeftButton)
    assert w.welcome.isVisible() and w.pid is None
    assert w.welcome.recent.currentData() == pid and w.welcome.resume.isVisible()
    assert not w.home_button.isVisible() and not w.mini.isVisible()
    assert w.db.pref("home") and w.db.run(rid)["state"] == "完成"
    qtbot.waitUntil(lambda: not w.watching)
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
    assert w.history.isVisible()
    w.home_button.click()
    qtbot.waitUntil(lambda: w.welcome.isVisible())
    assert len(w.db.projects()) == 1


def test_startup_stays_home_until_project_opened(qtbot, window, monkeypatch):
    from unittest.mock import Mock

    first = create_demo(window.db)
    other = create_demo(window.db)
    window.db.set_pref("selected", first)
    window.db.set_pref("home", False)
    watch = Mock()
    begin = Mock()
    monkeypatch.setattr(Main, "watch", watch)
    monkeypatch.setattr(Main, "begin", begin)
    restored = Main(window.db, check_login=False)
    qtbot.addWidget(restored)
    restored.show()
    qtbot.waitUntil(restored.welcome.isVisible)
    assert restored.pid is None and restored.rid is None
    assert restored.welcome.recent.currentData() == first
    restored.welcome.recent.setCurrentIndex(restored.welcome.recent.findData(other))
    watch.assert_not_called()
    begin.assert_not_called()
    restored.welcome.resume.click()
    assert restored.pid == other and restored.dash.isVisible()
    watch.assert_called_once()
    begin.assert_not_called()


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
    qtbot.waitUntil(lambda: not restored.watching)
    restored.hide()


def test_model_dropdown_refresh_and_persist(qtbot, window, monkeypatch):
    pid = create_demo(window.db)
    window.db.configure(pid, dict(model="legacy"))
    monkeypatch.setattr("tracedesk.dialogs.Codex", lambda: Codex("mock"))
    data = {
        "new-model": dict(title="Current", default=True, preferred="high", efforts=["high", "max"])
    }
    monkeypatch.setattr(Codex, "models", lambda self: data)
    dlg = Settings(window, window.db, pid)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitUntil(dlg.refresh_models.isEnabled)
    assert dlg.model.count() == 3 and dlg.model.currentData() == "legacy"
    dlg.model.setCurrentIndex(1)
    assert dlg.effort.currentText() == "high"
    dlg.effort.setCurrentText("max")
    monkeypatch.setattr(Codex, "models", lambda self: (_ for _ in ()).throw(OSError("offline")))
    dlg.refresh_models.click()
    qtbot.waitUntil(dlg.refresh_models.isEnabled)
    assert "保留" in dlg.model_status.text() and dlg.model.currentData() == "new-model"
    dlg.save()
    opts = window.db.project(pid)["settings"]
    assert opts["model"] == "new-model" and opts["effort"] == "max"


@pytest.mark.parametrize("action", ["提出反證", "確認結案", "整份重新審查", "最新工作區"])
def test_rereview_latest_workspace(qtbot, window, monkeypatch, action):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton

    w = window
    pid = create_demo(w.db)
    w.refresh(pid)
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))
    calls = []

    def answer(self, prompt, *args):
        calls.append(prompt)
        if len(calls) > 2 and action == "提出反證":
            return cases.ruling_reply(
                outcome="確認誤判",
                reason="原程式符合要求",
                path="cart.py",
                quote="def shipping(amount):",
            ), {}
        if len(calls) > 2 and action == "最新工作區":
            return cases.ruling_reply(
                outcome="已修正", reason="已核對修正", path="cart.py", quote="fixed_now = True"
            ), {}
        findings = []
        if len(calls) == 1 and action != "確認結案":
            findings.append(
                dict(
                    level="阻擋",
                    before="",
                    after="",
                    question="",
                    path="cart.py",
                    line=2,
                    issue="舊問題",
                    action="確認",
                    evidence="證據",
                    fix="建議",
                )
            )
        return dict(
            verdict="BLOCK" if findings else "PASS",
            summary="已核對",
            findings=findings,
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        ), {}

    monkeypatch.setattr(Codex, "ask", answer)
    w.dash.prompt.setPlainText("原始需求")
    qtbot.waitUntil(lambda: not w.watching)
    w.run_new()
    qtbot.waitUntil(lambda: not w.busy and not w.watching, timeout=20000)
    old = w.db.run(w.rid)
    w.dash.prompt.setPlainText("其他草稿")
    path = Path(w.db.project(pid)["root"]) / "cart.py"
    path.write_bytes(path.read_bytes() + b"\nfixed_now = True\n")
    choices = []

    def confirm(_, title, text, button):
        choices.append(button)
        return True

    monkeypatch.setattr("tracedesk.window.confirm", confirm)

    def click():
        dlg = QApplication.activeModalWidget()
        buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
        try:
            if action == "最新工作區":
                dlg.tabs.setCurrentWidget(dlg.disputes)
            else:
                buttons[action].click()
            if action in ("提出反證", "最新工作區"):
                targets = dlg.disputes.targets
                qtbot.waitUntil(targets.pick.isEnabled)
                assert targets.pick.currentData() == "workspace"
                if action == "提出反證":
                    dlg.disputes.note.setPlainText("原版本的反證")
                    targets.pick.setCurrentIndex(targets.pick.findData("original"))
                buttons["開始複核"].click()
        finally:
            if dlg.isVisible():
                dlg.reject()

    QTimer.singleShot(20, click)
    w.result()
    if action in ("提出反證", "最新工作區"):
        qtbot.waitUntil(lambda: not w.busy, timeout=20000)
        assert choices == []
        assert w.rid == old["id"] and len(w.db.runs(pid)) == 1
        assert w.db.run(w.rid)["state"] == "單項複核完成"
        assert len(calls) == 3 and "舊問題" in calls[2]
        if action == "提出反證":
            assert "原版本的反證" in calls[2] and "fixed_now" not in calls[2]
        else:
            assert "fixed_now" in calls[2]
        return
    qtbot.waitUntil(lambda: w.rid != old["id"] and not w.busy, timeout=20000)
    assert choices == ([] if action == "整份重新審查" else ["重新審查"])
    assert w.db.run(old["id"]) == old
    assert w.db.run(w.rid)["state"] == "待結案"
    assert len(calls) == 4
    assert all("原始需求" in p and "fixed_now" in p and "其他草稿" not in p for p in calls[2:])
    assert w.dash.prompt.toPlainText() == "其他草稿"


def test_dispute_ui_full_flow(qtbot, window, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton

    from tracedesk.disputes import VERDICT
    from tracedesk.engine import accept
    from tracedesk.knowledge import MEMORY, REVIEW

    w = window
    w.refresh(create_demo(w.db))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))
    calls = []

    def answer(self, prompt, schema, opts, control, log):
        calls.append(schema)
        if schema == VERDICT:
            assert "比對共用函式" in prompt
            return cases.ruling_reply(
                outcome="確認誤判",
                reason="原文已核對",
                path="cart.py",
                quote="def shipping(amount):",
            ), {}
        if schema == MEMORY:
            return {"cards": []}, {}
        if len(calls) == 1:
            return dict(
                verdict="PASS",
                summary="通過",
                findings=[],
                reader=dict(goal="", change="", effects=[], clarification="", concern=""),
            ), {}
        f = dict(
            level="阻擋",
            before="",
            after="",
            question="",
            path="cart.py",
            line=8,
            issue="需核對",
            action="核對資料",
            evidence="檢查",
            fix="建議",
        )
        return dict(
            verdict="BLOCK",
            summary="測試爭議",
            findings=[f],
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        ), {}

    monkeypatch.setattr(Codex, "ask", answer)
    w.dash.prompt.setPlainText("審查範例")
    qtbot.waitUntil(lambda: not w.watching)
    w.run_new()
    qtbot.waitUntil(lambda: not w.busy, timeout=15000)
    rid = w.rid
    assert w.db.run(rid)["state"] == "需處理"

    def act():
        dlg = QApplication.activeModalWidget()
        try:
            buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
            buttons["提出反證"].click()
            assert dlg.tabs.currentWidget() is dlg.disputes
            dlg.disputes.note.setPlainText("比對共用函式")
            targets = dlg.disputes.targets
            qtbot.waitUntil(targets.pick.isEnabled)
            assert targets.pick.currentData() == "original"
            buttons["開始複核"].click()
        finally:
            if dlg.isVisible():
                dlg.reject()

    QTimer.singleShot(20, act)
    w.result(rid)
    qtbot.waitUntil(lambda: not w.busy, timeout=15000)
    assert calls == [REVIEW, REVIEW, VERDICT]
    assert w.db.run(rid)["state"] == "待結案"
    accept(w.db, rid)
    w.navigate(1)
    w.memory.kind.setCurrentText("爭議裁決")
    assert "比對共用函式" in w.memory.right.toPlainText()


@pytest.fixture
def pasted_link(qtbot, window, monkeypatch):
    from PySide6.QtWidgets import QDialog

    tid = "12345678-1234-4567-8042-123456789abc"
    messages = [
        dict(id=str(i), turn=f"t{i}", text=f"原始討論第{i}則", stamp=1722000000 + i)
        for i in range(24, 0, -1)
    ]
    messages[0].update(text="移除這兩項額外檢查", context="額外檢查為格式及長度。")
    reads = []
    calls = []

    def conversation(self, thread, *, control):
        reads.append(thread)
        return dict(thread=thread, omitted=0, more=False, messages=messages)

    def ask(self, prompt, *args):
        calls.append(prompt)
        item = dict(section="最終方案", text="移除格式及長度檢查", quote=messages[0]["text"])
        return dict(items=[item]), {}

    monkeypatch.setattr("tracedesk.bridge.find_codex", lambda: "fake")
    monkeypatch.setattr(Codex, "conversation", conversation)
    monkeypatch.setattr(Codex, "ask", ask)
    window.refresh(create_demo(window.db))
    qtbot.waitUntil(lambda: not window.watching, timeout=15000)
    monkeypatch.setattr(QDialog, "exec", lambda self: pytest.fail("unexpected dialog"))
    return "codex://threads/" + tid, reads, calls


def test_pasted_link_fills_editable_summary_without_starting_review(qtbot, window, pasted_link):
    from PySide6.QtWidgets import QApplication

    link, reads, calls = pasted_link
    d = window.dash
    QApplication.clipboard().setText(link)
    d.prompt.paste()
    qtbot.waitUntil(lambda: bool(calls) and not window.busy, timeout=10000)
    assert reads == [link.removeprefix("codex://threads/")]
    [prompt] = calls
    assert "原始討論第1則" in prompt and "移除這兩項額外檢查" in prompt
    assert "額外檢查為格式及長度。" in prompt
    request = d.prompt.toPlainText()
    assert "移除格式及長度檢查" in request and link not in request
    assert "原始討論" not in request and "移除這兩項額外檢查" not in request
    assert "額外檢查為格式及長度。" not in request + str(d.imported)
    assert d.imported["manual_summary"] and d.imported["thread"] == reads[0]
    assert d.imported["ids"] == [str(i) for i in range(1, 25)]
    assert "notify" not in d.imported
    assert d.expand.isChecked() and d.prompt.isEnabled() and not d.prompt.isReadOnly()
    assert d.go.text() == "開始審查" and d.go.isEnabled()
    assert not QApplication.activeModalWidget() and not window.db.runs(window.pid)
    d.prompt.appendPlainText("補充需求")
    assert "已編輯" in d.note.text() and d.imported["manual_summary"]
    assert len(calls) == 1 and not window.busy
    d.prompt.clear()
    assert not d.imported


@pytest.mark.parametrize("stop", [False, True], ids=["failure", "late-result-after-stop"])
def test_pasted_link_can_retry_without_starting_review(
    qtbot, window, pasted_link, monkeypatch, stop
):
    from threading import Event

    from PySide6.QtWidgets import QApplication

    from tracedesk.files import Problem

    link, reads, calls = pasted_link
    d = window.dash
    started, release = Event(), Event()
    ask = Codex.ask

    def interrupted(self, prompt, *args):
        started.set()
        if not stop:
            raise Problem("無法整理這份對話")
        assert release.wait(10)
        return ask(self, prompt, *args)

    monkeypatch.setattr(Codex, "ask", interrupted)
    QApplication.clipboard().setText(link)
    d.prompt.paste()
    try:
        qtbot.waitUntil(started.is_set, timeout=5000)
        if stop:
            assert window.busy and window.control
            window.stop()
            assert window.control.stop.is_set()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not window.busy, timeout=10000)
    assert d.prompt.toPlainText() == link and not d.imported
    assert d.go.isEnabled() and not window.db.runs(window.pid)
    assert len(calls) == int(stop)
    monkeypatch.setattr(Codex, "ask", ask)
    window.run_new()
    qtbot.waitUntil(lambda: len(reads) == 2 and not window.busy, timeout=10000)
    assert reads[0] == reads[1] and "移除格式及長度檢查" in d.prompt.toPlainText()
    assert d.imported["manual_summary"] and d.go.text() == "開始審查"
    assert not window.db.runs(window.pid)


def test_pasted_link_never_sends_restored_drafts_or_mixed_text(qtbot, window, pasted_link):
    from PySide6.QtWidgets import QApplication

    link, reads, calls = pasted_link
    d = window.dash
    d.prompt.setPlainText(link)
    qtbot.wait(50)
    assert d.prompt.toPlainText() == link and not window.busy and not reads
    for text in (link + "\n保留這段文字", "參考 " + link):
        d.prompt.clear()
        QApplication.clipboard().setText(text)
        d.prompt.paste()
        qtbot.wait(50)
        assert d.prompt.toPlainText() == text and not window.busy and not reads
    assert not d.imported and not calls and not window.db.runs(window.pid)


def test_branch_picker_changes_only_comparison_target(qtbot, window, tmp_path):
    from tracedesk.baseline import head

    w = window
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-b", "main")
    (root / "text.txt").write_text("foo")
    git(root, "add", "text.txt")
    git(
        root,
        "-c",
        "user.name=tests",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "test",
    )
    git(root, "branch", "feature")
    git(root, "branch", "feature10")
    git(root, "branch", "Feature2")
    git(root, "update-ref", "refs/remotes/origin/a", "HEAD")
    pid = w.db.add(
        root,
        "example",
        "main",
        "",
        capture(root, "main"),
        dict(auto_review=False, auto_memory=False, remote=False),
    )
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    assert [w.branch.itemData(i) for i in range(w.branch.count())] == [
        "feature",
        "Feature2",
        "feature10",
        "main",
        "遠端 · origin/a",
    ]
    index = w.branch.findData("feature")
    w.branch.setCurrentIndex(index)
    w.branch.activated.emit(index)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    assert w.db.project(pid)["ref"] == "main"
    assert w.branch.currentData() == "feature"
    assert w.compare.parameters()["workspace_selection"]["project_ref"] == "main"
    assert head(root)[0] == "main" and w.compare.target.currentText() == "main"
    assert "test" in w.compare.base.display()
    assert "main" not in w.projects.currentText()


def test_folder_picker_cancel_restores_original_selection(qtbot, window, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    pid = create_demo(window.db)
    window.refresh(pid)
    qtbot.waitUntil(lambda: not window.watching)
    seen = []

    def choose(*args):
        seen.append(True)
        return ""

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    assert "選擇其他資料夾" in window.projects.itemText(window.projects.count() - 1)
    window.projects.setCurrentIndex(window.projects.count() - 1)
    assert seen == [True] and window.projects.currentData() == pid and window.pid == pid
    window.go_home()
    assert window.welcome.recent.count() == 1


def test_settings_use_manual_import_without_mcp(qtbot, window):
    pid = create_demo(window.db)
    dlg = Settings(window, window.db, pid)
    qtbot.addWidget(dlg)
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == [
        "執行方式",
        "手動規範",
        "同步設定",
        "資料管理",
        "排除管理",
    ]
    assert "重新整理" in dlg.remote.text()
    assert not hasattr(dlg, "connect_btn")
    assert not hasattr(window, "queue_timer")
    dlg.save()
    assert "handoff" not in window.db.project(pid)["settings"]


def test_main_has_no_custom_shortcuts(window):
    from PySide6.QtGui import QShortcut

    registered = {s.key().toString() for s in window.findChildren(QShortcut)}
    assert registered.isdisjoint(
        {"Ctrl+O", "Ctrl+Return", "Ctrl+Enter", "Ctrl+M", "Alt+Home", "F1"}
    )


def test_help_shows_quick_guide_and_manual_update(window, monkeypatch):
    from unittest.mock import Mock

    from PySide6.QtWidgets import QDialog, QLabel, QPlainTextEdit, QPushButton

    from tracedesk import DISPLAY_VERSION

    check = Mock()
    monkeypatch.setattr(window.updates, "manual", check)
    dialogs = []
    monkeypatch.setattr(QDialog, "exec", lambda d: dialogs.append(d))
    for action in ("關閉", "檢查更新"):
        window.about.click()
        dialog = dialogs.pop()
        dialog.show()
        text = "\n".join(label.text() for label in dialog.findChildren(QLabel))
        assert DISPLAY_VERSION in text and "開始審查" in text and "盤點差異" in text
        assert "Ctrl" not in text and "F1" not in text
        assert not dialog.findChildren(QPlainTextEdit)
        check.assert_not_called()
        next(b for b in dialog.findChildren(QPushButton) if b.text() == action).click()
        assert not dialog.isVisible()
    check.assert_called_once_with()


def test_help_opens_read_only_license_and_third_party_terms(window, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QDialog, QPlainTextEdit, QPushButton, QTabWidget

    root = Path(__file__).resolve().parents[1]
    dialogs = []
    monkeypatch.setattr(QDialog, "exec", lambda d: dialogs.append(d))
    monkeypatch.setattr(window.updates, "manual", lambda: pytest.fail("unexpected update check"))
    window.about.click()
    guide = dialogs.pop()
    next(b for b in guide.findChildren(QPushButton) if b.text() == "授權條款").click()
    dialog = dialogs.pop()
    assert dialog is not guide
    tabs = dialog.findChild(QTabWidget)
    assert [tabs.tabText(i) for i in range(tabs.count())] == ["循跡使用授權", "第三方授權"]
    page = tabs.currentWidget()
    terms = page if isinstance(page, QPlainTextEdit) else page.findChild(QPlainTextEdit)
    assert terms.isReadOnly()
    assert terms.toPlainText().strip() == (root / "LICENSE").read_text(encoding="utf8").strip()

    tabs.setCurrentIndex(1)
    picker = tabs.currentWidget().findChild(QComboBox)
    text = tabs.currentWidget().findChild(QPlainTextEdit)
    assert text.isReadOnly() and "Qt" in text.toPlainText() and "PySide6" in text.toPlainText()
    picker.setCurrentIndex(next(i for i in range(picker.count()) if "LGPL" in picker.itemText(i)))
    lgpl = (root / "LICENSES" / "LGPL-3.0.txt").read_text(encoding="utf8")
    assert text.toPlainText().strip() == lgpl.strip()


def test_release_reminder_busy_skip_manual_check(window, qtbot, monkeypatch):
    from tracedesk import updates

    c = window.updates
    monkeypatch.setattr(updates, "VERSION", "2.3.0")
    r = updates.Release("3.4.5", "測試說明", 5, "f" * 64)
    window.busy = True
    c.checked(r)
    assert not c.dialog.isVisible() and c.delay.isActive()
    window.busy = False
    c.notify()
    assert c.dialog.isVisible()
    assert c.dialog.notes.toPlainText() == "測試說明"
    c.dialog.later.click()
    c.checked(r)
    assert not c.dialog.isVisible()
    calls = []

    def fresh():
        calls.append(1)
        return updates.Release("3.5.0", "更新的版本", 5, "f" * 64)

    monkeypatch.setattr(updates, "latest", fresh)
    c.manual()
    qtbot.waitUntil(lambda: not c.checking)
    assert calls == [1] and c.dialog.notes.toPlainText() == "更新的版本"
    assert c.dialog.isVisible()
    c.dialog.auto.setChecked(False)
    c.dialog.reject()
    c.checked(updates.Release("3.5.0", "新版", 5, "f" * 64))
    assert not c.dialog.isVisible()
    assert window.db.pref("update_auto") is False
    assert window.db.pref("update_skipped") == "3.4.5"


def test_update_offline_retry_and_guard(window, qtbot, monkeypatch, tmp_path):
    from tracedesk import updates

    c = window.updates

    def offline():
        raise OSError("離線")

    monkeypatch.setattr(updates, "latest", offline)
    c.automatic()
    qtbot.waitUntil(lambda: not c.checking)
    assert c.status == "離線" and not c.dialog.isVisible()
    monkeypatch.setattr(updates, "latest", lambda: updates.Release("98.0.0", "提示", 3, "f" * 64))
    c.manual()
    qtbot.waitUntil(lambda: not c.checking)
    assert c.dialog.notes.toPlainText() == "提示"
    temp = tmp_path / "test.part"
    temp.write_bytes(b"abc")
    window.busy = True
    try:
        c.ready(temp)
        assert not temp.exists() and not window.closing
    finally:
        window.busy = False
        c.dialog.reject()


def test_resume_partial_memory_after_reopen(qtbot, window, monkeypatch):
    from tracedesk.knowledge import units

    w = window
    pid = create_demo(w.db)
    vid = w.db.project(pid)["current"]
    segments = list(units(w.db.snapshot(vid)))
    w.db.remember(vid, [], {segments[0][-1]})
    w.db.update(w.db.new_run(pid, LEARN, ""), state="已停止")
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching)
    assert w.dash.more.text() == "繼續建立記憶"
    monkeypatch.setattr("tracedesk.window.confirm", lambda *args: True)
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))
    prompts = []

    def ask(self, prompt, *args):
        prompts.append(prompt)
        return {"cards": []}, {}

    monkeypatch.setattr(Codex, "ask", ask)
    w.dash.more.click()
    assert w.memory.sync.text() == "補齊記憶" and not prompts
    w.memory.sync.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    files = w.db.snapshot(vid).files
    assert len(prompts) == 1
    assert files[segments[0][0]] not in prompts[0]
    assert all(files[name] in prompts[0] for name, *_ in segments[1:])
    assert set(w.db.done(vid)) == {unit[-1] for unit in segments}
    assert w.dash.more.text() == "查看記憶"


def test_remove_selected_from_home(qtbot, window, monkeypatch):
    w = window
    keep = create_demo(w.db)
    pid = create_demo(w.db)
    root = Path(w.db.project(pid)["root"])
    original = (root / "cart.py").read_bytes()
    w.refresh(keep)
    qtbot.waitUntil(lambda: not w.watching)
    w.go_home()
    w.welcome.recent.setCurrentIndex(w.welcome.recent.findData(pid))
    answers = iter([False, True])
    monkeypatch.setattr("tracedesk.window.confirm", lambda *args: next(answers))
    w.welcome.remove.click()
    assert len(w.db.projects()) == 2
    w.welcome.remove.click()
    assert w.welcome.isVisible() and w.welcome.recent.currentData() == keep
    assert [p["id"] for p in w.db.projects()] == [keep]
    assert (root / "cart.py").read_bytes() == original
    assert w.db.add(root, "again", "初始版本", "", capture(root)) != pid


def test_exclusion_group_lists_folders_before_sibling_files(window, tmp_path, qtbot):
    from tracedesk.files import Snapshot

    prefix = "src/test/java/org/example/store/order/cloud/"
    paths = [
        ".mvn/wrapper/maven-wrapper.jar",
        prefix + "ArchTest.java",
        prefix + "config/WebConfigurerTestController.java",
        prefix + "IntegrationTest.java",
        prefix + "service/Order103ErrorHandoffTest.java",
        prefix + "StatusCodesTest.java",
        prefix + "web/rest/TestUtil.java",
        prefix + "web/rest/WithAuthenticatedMockUser.java",
        prefix + "web/rest/WithUnauthenticatedMockUser.java",
        "src/test/resources/config/application.yml",
        "src/test/resources/logback.xml",
    ]
    expected = [paths[i] for i in (0, 2, 4, 6, 7, 8, 1, 3, 5, 9, 10)]
    root = tmp_path / "project"
    root.mkdir()
    counts = {
        ".java": 62,
        ".yml": 12,
        "": 6,
        ".jrxml": 5,
        ".properties": 3,
        ".xml": 3,
        ".md": 2,
        ".config": 1,
        ".cmd": 1,
        ".html": 1,
    }
    files = {f"src/file{i}{ext}": "x" for ext, count in counts.items() for i in range(count)}
    snap = Snapshot(files, dict.fromkeys(paths, "略過"))
    pid = window.db.add(root, "test", "初始快照", "", snap)
    window.refresh(pid)
    window.navigate(1)
    m = window.memory
    m.left.setCurrentItem(m.left.groups[(5, "排除清單")])
    assert m.right.toPlainText().splitlines()[2:] == expected
    m.right.setFixedWidth(440)
    bar = m.right.horizontalScrollBar()
    qtbot.waitUntil(bar.isVisible, timeout=2000)
    doc = m.right.document()
    assert doc.lineCount() == doc.blockCount() == len(paths) + 2
    bar.setValue(bar.maximum())
    assert bar.value() > 0
    m.left.setCurrentItem(m.left.topLevelItem(0))
    assert m.left.current_entry().title == "專案概覽"
    qtbot.waitUntil(lambda: bar.isVisible() and bar.maximum() > 0)
    assert "納入 96 個文字檔" in m.right.toPlainText()
    assert doc.findBlockByNumber(1).text().endswith(".html 1")
    assert doc.lineCount() == doc.blockCount()
    bar.setValue(bar.maximum())
    assert bar.value() > 0
    m.left.setCurrentItem(m.left.topLevelItem(1))
    qtbot.waitUntil(lambda: not bar.isVisible())
    assert m.right.lineWrapMode() == m.right.LineWrapMode.WidgetWidth
    m.kind.setCurrentText("排除清單")
    m.search.setText("cloud/")
    assert [entry.path for entry in m.left.entries] == expected[1:9]


def test_memory_file_context_menu_round_trip(qtbot, window, tmp_path, monkeypatch):
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtWidgets import QApplication

    root = tmp_path / "project"
    root.mkdir()
    (root / "sub").mkdir()
    for name in ("app.py", "sub/app.py", "other.py", "icon.png"):
        (root / name).write_bytes(b"original")
    pid = window.db.add(root, "test", "初始快照", "", capture(root))
    window.refresh(pid)
    window.navigate(1)
    m = window.memory
    tree = m.left
    answers = iter([False, True, True])
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *a: next(answers))

    def right_click(item):
        tree.scrollToItem(item)
        pos = tree.visualItemRect(item).center()
        QApplication.sendEvent(
            tree.viewport(),
            QContextMenuEvent(
                QContextMenuEvent.Reason.Mouse, pos, tree.viewport().mapToGlobal(pos)
            ),
        )
        qtbot.waitUntil(m.path_menu.isVisible)
        return m.path_menu.actions()[0]

    def choose(item, text):
        action = right_click(item)
        assert action.text() == text and action.isEnabled()
        qtbot.mouseClick(
            m.path_menu, Qt.MouseButton.LeftButton, pos=m.path_menu.actionGeometry(action).center()
        )
        qtbot.waitUntil(lambda: not window.busy and not window.watching, timeout=15000)

    m.kind.setCurrentText("檔案索引")
    qtbot.waitUntil(lambda: not window.watching)
    tree.setCurrentItem(tree.topLevelItem(0))
    choose(tree.findItems("app.py", Qt.MatchFlag.MatchExactly)[0], "加入排除")
    assert window.db.project(pid)["patterns"] == ""
    choose(tree.findItems("app.py", Qt.MatchFlag.MatchExactly)[0], "加入排除")
    assert "app.py" not in m.snap.files and "sub/app.py" in m.snap.files
    m.kind.setCurrentText("排除清單")
    assert not right_click(tree.findItems("icon.png", Qt.MatchFlag.MatchExactly)[0]).isEnabled()
    m.path_menu.close()
    choose(tree.findItems("app.py", Qt.MatchFlag.MatchExactly)[0], "取消排除")
    assert window.db.project(pid)["patterns"] == ""
    assert "app.py" in m.snap.files and (root / "app.py").read_bytes() == b"original"
    assert m.snap.skipped == {"icon.png": "二進位或產物"}
    m.kind.setCurrentText("全部")
    assert not hasattr(m, "version")
    assert m.loaded_project == (pid, window.db.project(pid)["current"])
    assert window.compare.isHidden()
    group = tree.groups[(4, "檔案索引")]
    group.setExpanded(True)
    assert right_click(group.child(0)).isEnabled()
    m.path_menu.close()


@pytest.mark.parametrize("category", ["全部", "檔案索引", "排除清單"])
def test_exclusion_keeps_next_row_in_place(qtbot, window, tmp_path, monkeypatch, category):
    root = tmp_path / "scroll"
    root.mkdir()
    for i in range(100):
        (root / f"file{i}.py").write_text("sample")
    (root / "keep.txt").write_text("keep")
    exclude = category != "排除清單"
    patterns = "" if exclude else "*.py"
    pid = window.db.add(root, "test", "初始快照", patterns, capture(root, patterns=patterns))
    window.refresh(pid)
    window.navigate(1)
    m = window.memory
    tree = m.left
    tree.setFixedHeight(240)
    m.kind.setCurrentText(category)
    if category == "全部":
        tree.groups[(4, "檔案索引")].setExpanded(True)
    else:
        m.search.setText("file")
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *a: True)
    qtbot.waitUntil(lambda: not window.watching)
    item = tree.findItems("file55.py", Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)[0]
    tree.setCurrentItem(item)
    tree.scrollToItem(item, tree.ScrollHint.PositionAtCenter)
    y = tree.visualItemRect(item).top()
    assert y > 0 and tree.verticalScrollBar().value() > 0
    for i in (55, 56):
        m.file_menu(tree.visualItemRect(tree.currentItem()).center())
        action = m.path_menu.actions()[0]
        assert action.text() == ("加入排除" if exclude else "取消排除")
        qtbot.mouseClick(
            m.path_menu, Qt.MouseButton.LeftButton, pos=m.path_menu.actionGeometry(action).center()
        )
        qtbot.waitUntil(lambda: not window.busy and not window.watching, timeout=15000)
        assert tree.current_entry().path == f"file{i + 1}.py"
        assert tree.visualItemRect(tree.currentItem()).top() == y
        assert tree.verticalScrollBar().value() > 0
    if category == "全部":
        m.search.setText("file57.py")
        m.change_exclusion(m.loaded_project, "file57.py", True, "加入排除")
        qtbot.waitUntil(lambda: not window.busy and not window.watching, timeout=15000)
        assert tree.current_entry().kind == 5 and tree.current_entry().path == "file57.py"
    if category == "檔案索引":
        last = tree.topLevelItem(tree.topLevelItemCount() - 1)
        tree.setCurrentItem(last)
        tree.scrollToBottom()
        m.change_exclusion(m.loaded_project, "file99.py", True, "加入排除")
        qtbot.waitUntil(lambda: not window.busy and not window.watching, timeout=15000)
        assert tree.current_entry().path == "file98.py"
        assert tree.verticalScrollBar().value() == tree.verticalScrollBar().maximum()


def test_diff_selection_and_exclusion_reasons_follow_natural_paths(qtbot):
    from tracedesk.display_order import excluded_text
    from tracedesk.files import Snapshot
    from tracedesk.panels import ChangesPanel

    paths = ["A10.txt", "a2.txt", "z/part10.py", "z/Part2.py", "z/logs/1.txt"]
    expected = [paths[i] for i in (4, 3, 2, 1, 0)]
    new = Snapshot({path: f"content-{i}" for i, path in enumerate(paths)})
    panel = ChangesPanel(Snapshot(), new)
    qtbot.addWidget(panel)
    assert panel.paths == expected
    for i, path in enumerate(expected):
        panel.files.setCurrentRow(i)
        assert panel.files.currentItem().toolTip() == path
        assert new.files[path] in panel.code.toPlainText()
    assert excluded_text({"a.txt": "密鑰", "z/": "目錄", "x/a.jar": "二進位"}).splitlines() == [
        "二進位   x/a.jar",
        "目錄   z/",
        "密鑰   a.txt",
    ]


@pytest.mark.parametrize("action", ["本次略過", "記住並略過"])
def test_skip_ui_confirm_and_layout(qtbot, themed_app, monkeypatch, action):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QPushButton

    from tracedesk.panels import DisputePanel

    finding = dict(
        path="src/application-dev.yml",
        line=5,
        issue="本機設定",
        level="阻擋",
        evidence="環境不同",
        fix="確認",
    )
    rd = dict(
        number=1,
        checks=[
            dict(role="邏輯審查", part=1, verdict="BLOCK", findings=[finding]),
            dict(role="寫法審查", part=1, verdict="BLOCK", findings=[], summary="整批摘要"),
        ],
    )
    scope = dict(kind="workspace", base="a" * 40, tip="b" * 40)
    finished = []
    dlg = SimpleNamespace(finish=finished.append)
    panel = DisputePanel(dlg, rd, dict(scope=scope))
    qtbot.addWidget(panel)
    panel.resize(760, 440)
    panel.show()
    qtbot.waitUntil(panel.isVisible)
    assert panel.width() <= 760
    assert panel.remember.isVisible()
    panel.pick.setCurrentIndex(1)
    assert panel.remember.isHidden()
    panel.pick.setCurrentIndex(0)
    btn = next(b for b in panel.findChildren(QPushButton) if b.text() == action)
    assert btn.isVisible() and panel.rect().contains(btn.geometry())
    prompts = []

    def confirm(parent, title, message, ok):
        prompts.append(message)
        return len(prompts) == 2

    monkeypatch.setattr("tracedesk.panels.confirm", confirm)
    btn.click()
    assert not finished
    btn.click()
    assert finished == ["dispute"] and dlg.dispute == ("1.0.0", action, "")
    if action == "記住並略過":
        assert finding["path"] in prompts[0] and "未暫存" in prompts[0]
    for kind in ("range", "workspace"):
        unsupported = DisputePanel(
            dlg,
            rd,
            dict(
                scope=dict(
                    kind=kind, base=scope["base"] if kind == "range" else "", tip=scope["tip"]
                )
            ),
        )
        qtbot.addWidget(unsupported)
        assert unsupported.remember.isHidden()


def test_skip_report_shows_files_without_passing(qtbot, window):
    pid = create_demo(window.db)
    rid = window.db.new_run(pid, REVIEW_ONLY, "", {"ignored_changes": ["src/application-dev.yml"]})
    window.db.update(rid, state="已略過")
    dialog = ResultDialog(window, window.db, rid)
    qtbot.addWidget(dialog)
    assert "未進行 AI 審查" in dialog.summary and "通過" not in dialog.summary
    assert "src/application-dev.yml" in dialog.summary
    assert "src/application-dev.yml" in dialog.technical.toPlainText()


def test_auto_reminder_reuses_result_and_manual_retry_clears_stale_release(
    window, qtbot, monkeypatch
):
    from tracedesk import updates

    controller = window.updates
    calls = []

    def latest():
        calls.append(1)
        if len(calls) > 1:
            raise OSError("離線")
        return updates.Release("98.0.0", "新版", 3, "f" * 64)

    monkeypatch.setattr(updates, "latest", latest)
    controller.automatic()
    qtbot.waitUntil(lambda: not controller.checking)
    assert controller.dialog.isVisible() and len(calls) == 1
    controller.dialog.later.click()
    controller.automatic()
    assert not controller.checking and len(calls) == 1
    controller.manual()
    qtbot.waitUntil(lambda: not controller.checking)
    assert len(calls) == 2 and controller.available is None
    assert controller.dialog.action.text() == "重新檢查" and controller.status == "離線"
    controller.dialog.reject()


def test_review_from_modal_checks_only_selected_items(qtbot, window, monkeypatch):
    """Go through the dashboard, the two real dialogs and the background worker."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton

    from tracedesk.disputes import unresolved
    from tracedesk.knowledge import REVIEW
    from tracedesk.single_review import FIX_RESULT

    w = window
    pid = create_demo(w.db)
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))
    calls = []

    def answer(self, prompt, schema, *args):
        calls.append(schema)
        if schema == FIX_RESULT:
            assert "修正完成" in prompt and "運費疑問2" not in prompt
            return cases.ruling_reply(
                outcome="已修正", reason="已核對新金額", path="cart.py", quote="confirmed = True"
            ), {}
        assert schema == REVIEW
        questions = (
            [
                dict(
                    level="待確認",
                    before="原本有收費。",
                    after="符合條件可免運。",
                    question="免運規則是否符合預期？",
                    path="cart.py",
                    line=2,
                    issue=f"運費疑問{i}",
                    action="請核對運費規則。",
                    evidence="免運條件有改動",
                    fix="核對規格",
                )
                for i in (1, 2, 3)
            ]
            if len(calls) == 1
            else []
        )
        return dict(
            verdict="PASS",
            summary="請核對變更",
            findings=questions,
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        ), {}

    monkeypatch.setattr(Codex, "ask", answer)
    w.dash.prompt.setPlainText("確認免運條件")
    qtbot.waitUntil(lambda: not w.watching)
    w.run_new()
    qtbot.waitUntil(lambda: not w.busy and not w.watching, timeout=20000)
    rid = w.rid
    assert w.db.run(rid)["state"] == "待確認"
    source = Path(w.db.project(pid)["root"]) / "cart.py"
    source.write_bytes(source.read_bytes() + b"\nconfirmed = True\n")

    def select():
        batch = QApplication.activeModalWidget()
        try:
            for pos in (0, 2):
                batch.items.setCurrentRow(pos)
                batch.items.item(pos).setCheckState(Qt.CheckState.Checked)
                batch.note.setPlainText(f"修正完成{pos}")
            batch.start.click()
        finally:
            if batch.isVisible():
                batch.reject()

    def open_dialog():
        dlg = QApplication.activeModalWidget()
        try:
            buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
            buttons["查看待確認事項"].click()
            assert dlg.tabs.currentWidget() is dlg.disputes
            qtbot.waitUntil(dlg.disputes.targets.start.isEnabled, timeout=15000)
            QTimer.singleShot(25, select)
            buttons["多項複核／全選"].click()
        finally:
            if dlg.isVisible():
                dlg.reject()

    QTimer.singleShot(25, open_dialog)
    w.result(rid)
    qtbot.waitUntil(lambda: not w.busy and not w.watching, timeout=20000)
    run = w.db.run(rid)
    assert calls == [REVIEW, REVIEW, FIX_RESULT, FIX_RESULT]
    assert run["state"] == "待確認" and w.rid == rid
    assert [r["note"] for r in run["result"]["rulings"]] == ["修正完成0", "修正完成2"]
    assert list(unresolved(run["result"]["rounds"][0])) == ["1.0.1"]

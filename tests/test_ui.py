import os
from pathlib import Path

import pytest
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
    monkeypatch.setattr(Codex, "models", lambda self: {})
    w = Main(Store(tmp_path / "db"), check_login=False)

    # pytest-qt calls deleteLater even if closeEvent() deliberately defers
    # closing a busy window. Drain the native threads before its automatic teardown.
    def drain(widget):
        widget.queue_timer.stop()
        widget.watch_timer.stop()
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


def test_demo_navigate_and_monitor(qtbot, window):
    w = window
    assert w.welcome.isVisible()
    assert not hasattr(w.welcome, "demo")
    w.refresh(create_demo(w.db))
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    w.dash.mode.setCurrentText(LOCAL)
    w.run_new()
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


def test_handoff_prompt_scrolls_while_review_is_locked(qtbot, window):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    w = window
    w.refresh(create_demo(w.db))
    qtbot.waitUntil(lambda: not w.watching)
    prompt = w.dash.prompt
    text = "\n\n".join(f"〔12/13 11:{i:02d}〕 第 {i} 則需求" for i in range(8))
    w.queue_active = True
    w.set_busy(True)
    try:
        w.progress("imported", (text, {"ids": list(range(8)), "thread": "example"}))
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
        w.queue_active = False
        w.set_busy(False)
    assert not prompt.isReadOnly()
    w.dash.mode.setCurrentText(LOCAL)
    assert prompt.isReadOnly() and prompt.verticalScrollBar().isEnabled()
    w.dash.mode.setCurrentText(REVIEW_ONLY)
    assert not prompt.isReadOnly()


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
    w.begin(LEARN, "", w.rid)
    qtbot.waitUntil(lambda: not w.busy, timeout=20000)
    assert w.db.run(w.rid)["state"] == "完成"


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
        {"auto_memory": False, "remote": False},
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
    assert w.branch.currentText() == "main" and "next" in w.ref.text()
    assert w.projects.currentText() == "sample"
    assert w.db.snapshot(w.db.project(pid)["current"]).files["a.py"] == "x=2\n"
    assert path.read_bytes() == b"x=3\n"
    assert [w.dash.mode.itemText(i) for i in range(w.dash.mode.count())] == [
        REVIEW_ONLY,
        LOCAL,
        RANGE,
    ]
    w.dash.mode.setCurrentText(LOCAL)
    w.run_new()
    qtbot.waitUntil(lambda: not w.watching and not w.busy, timeout=15000)
    assert w.db.run(w.rid)["result"]["changes"] == ["a.py"]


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
    entries.extend([MemoryEntry(3, "最新", ""), MemoryEntry(3, "較早", "")])
    result = ordered(entries, "依來源檔案")
    assert [(e.path, e.line) for e in result if e.kind == 1] == [
        ("a/b2.py", 12),
        ("z/b2.py", 10),
        ("z/b2.py", 40),
        ("a/b10.py", 4),
        ("a/c.py", 1),
    ]
    assert [e.title for e in result if e.kind == 3] == ["最新", "較早"]


def test_return_home_and_restore_demo(qtbot, window):
    w = window
    assert not w.home_button.isVisible()
    assert not hasattr(w.welcome, "demo")
    w.refresh(create_demo(w.db))
    w.dash.prompt.setPlainText(DEMO_REQUEST)
    w.dash.mode.setCurrentText(LOCAL)
    w.run_new()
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
            return dict(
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
            buttons["送出反證並獨立複核"].click()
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


def test_pasted_link_is_previewed_and_editable_before_review(qtbot, window, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from tracedesk.dialogs import ImportDialog

    tid = "12345678-1234-4567-8042-123456789abc"
    w = window
    w.refresh(create_demo(w.db))
    qtbot.waitUntil(lambda: not w.watching)
    w.dash.prompt.setPlainText("codex://threads/" + tid)
    assert w.dash.go.text() == "讀取對話"
    data = dict(
        thread=tid,
        omitted=0,
        more=False,
        messages=[
            dict(id="2", turn="turn2", text="新需求", stamp=1722000030),
            dict(id="1", turn="turn1", text="舊需求", stamp=1722000000),
        ],
    )
    monkeypatch.setattr("tracedesk.dialogs.Codex", lambda: Codex("fake"))
    monkeypatch.setattr(Codex, "messages", lambda self, thread: data)

    def choose():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, ImportDialog)
        if not dialog.data:
            QTimer.singleShot(20, choose)
            return
        try:
            assert not hasattr(dialog, "notify")
            dialog.list.item(1).setCheckState(Qt.CheckState.Unchecked)
            dialog.ok.click()
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(20, choose)
    w.run_new()
    assert w.dash.go.text() == "開始審查" and not w.busy
    assert "新需求" in w.dash.prompt.toPlainText() and "舊需求" not in w.dash.prompt.toPlainText()
    assert not w.db.runs(w.pid)
    w.dash.prompt.appendPlainText("補充")
    assert "已編輯" in w.dash.note.text()
    assert w.dash.imported["ids"] == ["2"]
    assert "notify" not in w.dash.imported
    w.dash.prompt.clear()
    assert not w.dash.imported


def test_receipt_queue_preserves_manual_draft_and_accepts_multiple_projects(
    qtbot, window, monkeypatch
):
    from tracedesk.handoff import enqueue

    w = window
    first = create_demo(w.db)
    second = create_demo(w.db)
    w.refresh(first)
    qtbot.waitUntil(lambda: not w.watching)
    w.dash.prompt.setPlainText("原有草稿")
    tid = "12345678-1234-4567-8042-123456789abc"

    def schedule(pid):
        params = {
            "name": "tracedesk_handoff",
            "_meta": dict(threadId=tid),
            "arguments": {"workspace": w.db.project(pid)["root"]},
        }
        enqueue(w.db, params, lambda _: None)
        return w.db.runs(pid)[0]["id"]

    first_id = schedule(first)
    second_id = schedule(second)
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: Codex("fake"))
    monkeypatch.setattr(
        Codex,
        "messages",
        lambda *args: dict(
            thread=tid,
            omitted=0,
            more=False,
            messages=[dict(id="2", turn="t2", text="交接內容", stamp=1722000030)],
        ),
    )

    def answer(self, prompt, *args):
        assert "交接內容" in prompt and "原有草稿" not in prompt
        return dict(
            summary="已核對",
            findings=[],
            verdict="PASS",
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        ), {}

    monkeypatch.setattr(Codex, "ask", answer)
    w.receive()
    qtbot.waitUntil(
        lambda: w.db.run(second_id)["state"] == "待結案" and not w.busy and not w.watching,
        timeout=18000,
    )
    assert w.db.run(first_id)["state"] == "待結案"
    assert all("delivery" not in w.db.run(i)["result"] for i in (first_id, second_id))
    assert w.pid == second and w.db.next_handoff() is None
    assert "交接內容" in w.dash.prompt.toPlainText()
    w.projects.setCurrentIndex(w.projects.findData(first))
    assert w.dash.prompt.toPlainText() == "原有草稿"
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)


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
    pid = w.db.add(
        root, "example", "main", "", capture(root, "main"), dict(auto_memory=False, remote=False)
    )
    w.refresh(pid)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    index = w.branch.findData("feature")
    w.branch.setCurrentIndex(index)
    w.branch.activated.emit(index)
    qtbot.waitUntil(lambda: not w.watching, timeout=15000)
    assert w.db.project(pid)["ref"] == "feature"
    assert head(root)[0] == "main" and "main" in w.actual.text()
    assert "test" in w.ref.text()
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


def test_mcp_settings_reports_real_state_and_changes_only_on_click(qtbot, window, monkeypatch):
    pid = create_demo(window.db)
    calls = []

    def status(value):
        calls.append(value)
        return value is None

    monkeypatch.setattr("tracedesk.dialogs.install", status)
    dlg = Settings(window, window.db, pid)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.tabs.setCurrentIndex(3)
    qtbot.waitUntil(lambda: not dlg.connecting)
    assert calls == [None] and "已連接" in dlg.mcp_status.text()
    assert not dlg.connect_btn.isEnabled() and dlg.remove_btn.isEnabled()
    dlg.remove_btn.click()
    qtbot.waitUntil(lambda: not dlg.connecting)
    assert calls == [None, False] and dlg.connect_btn.isEnabled()
    dlg.connect_btn.click()
    qtbot.waitUntil(lambda: not dlg.connecting)
    assert calls == [None, False, True] and not dlg.connect_btn.isEnabled()
    assert not hasattr(dlg, "silent_report")
    dlg.handoff.setChecked(False)
    assert not dlg.handoff_tests.isEnabled()
    dlg.save()
    assert not window.db.project(pid)["settings"]["handoff"]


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
    c.manual()
    assert c.dialog.isVisible()
    c.dialog.auto.setChecked(False)
    c.dialog.reject()
    c.checked(updates.Release("3.5.0", "新版", 5, "f" * 64))
    assert not c.dialog.isVisible()
    assert window.db.pref("update_auto") is False
    assert window.db.pref("update_skipped") == "3.4.5"


def test_pending_handoff_defers_automatic_reminder(window, monkeypatch):
    from tracedesk import updates

    c = window.updates
    c.checked(updates.Release("98.0.0", "新版", 3, "f" * 64))
    assert c.dialog.isVisible()
    monkeypatch.setattr(window.db, "next_handoff", lambda: {"id": 1})
    c.yield_to_handoff()
    assert not c.dialog.isVisible() and c.delay.isActive()
    assert not window.db.pref("update_skipped")
    c.manual()
    c.yield_to_handoff()
    assert c.dialog.isVisible()
    c.dialog.reject()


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

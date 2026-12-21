from datetime import datetime, timedelta
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from tracedesk import cleanup_dialog as cleanup
from tracedesk.dialogs import Settings
from tracedesk.files import Problem, Snapshot
from tracedesk.sample import create_demo
from tracedesk.store import Store


def version(vid, age, *, protected="", rev="", cards=0):
    return SimpleNamespace(
        id=vid,
        created=(datetime.now().astimezone() - timedelta(days=age)).isoformat(),
        rev=rev,
        files=12,
        cards=cards,
        protected=protected,
        label="提交" if rev else "工作區",
    )


@pytest.fixture
def rows():
    return [
        version(4, 1, rev="a" * 40, cards=2),
        version(3, 31, cards=5),
        version(2, 60, protected="審查任務 #7", cards=9),
        version(1, 90, protected="專案基準", rev="b" * 40),
    ]


def open_dialog(qtbot, monkeypatch, preview, delete):
    monkeypatch.setattr(cleanup, "preview_versions", preview)
    monkeypatch.setattr(cleanup, "delete_versions", delete)
    dialog = cleanup.CleanupDialog(None, object(), {"id": 42, "label": "購物車"})
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog


def test_only_explicit_settings_action_reads_versions(qtbot, tmp_path, monkeypatch):
    store = Store(tmp_path / "data")
    pid = create_demo(store)
    preview = Mock(return_value=[])
    delete = Mock()
    monkeypatch.setattr(cleanup, "preview_versions", preview)
    monkeypatch.setattr(cleanup, "delete_versions", delete)
    monkeypatch.setattr(Settings, "load_models", lambda _: None)
    settings = Settings(None, store, pid)
    qtbot.addWidget(settings)
    settings.show()
    settings.tabs.setCurrentIndex(3)
    assert settings.tabs.tabText(3) == "資料管理" and settings.cleanup_btn.isVisible()
    settings.rules.setPlainText("尚未儲存的修改")
    preview.assert_not_called()

    def close_preview():
        dialog = QApplication.activeModalWidget()
        qtbot.waitUntil(lambda: not dialog.working)
        try:
            assert isinstance(dialog, cleanup.CleanupDialog)
            assert not dialog.all.isEnabled() and not dialog.remove.isEnabled()
            assert "目前沒有版本" in dialog.status.text()
        finally:
            dialog.reject()

    QTimer.singleShot(0, close_preview)
    settings.cleanup_btn.click()
    preview.assert_called_once_with(store, pid)
    delete.assert_not_called()
    assert settings.isVisible() and settings.rules.toPlainText() == "尚未儲存的修改"
    assert not settings.cleaned_versions
    assert not store.project(pid)["settings"]["rules"]


def test_confirmed_cleanup_updates_settings_and_preserves_the_baseline(
    qtbot, tmp_path, monkeypatch
):
    store = Store(tmp_path / "data")
    pid = create_demo(store)
    base = store.project(pid)["current"]
    old = store.save(pid, Snapshot({"cart.py": "amount = 0"}))
    store.remember(old, [{"path": "cart.py"}], set())
    assert store.cards(old)
    monkeypatch.setattr(Settings, "load_models", lambda _: None)
    monkeypatch.setattr(cleanup, "confirm", lambda *args: True)
    settings = Settings(None, store, pid)
    qtbot.addWidget(settings)
    settings.show()
    settings.tabs.setCurrentIndex(3)

    def clean():
        dialog = QApplication.activeModalWidget()
        qtbot.waitUntil(lambda: not dialog.working)
        try:
            dialog.all.click()
            assert [v.id for v in dialog.selected()] == [old]
            dialog.remove.click()
            qtbot.waitUntil(lambda: not dialog.working)
            assert dialog.deleted_count == 1
            assert not dialog.all.isEnabled()
            assert dialog.table.topLevelItemCount() == 1
        finally:
            dialog.reject()

    QTimer.singleShot(0, clean)
    settings.cleanup_btn.click()
    settings.reject()
    assert settings.cleaned_versions
    assert not store.cards(old)
    assert [v.id for v in cleanup.preview_versions(store, pid)] == [base]
    assert store.snapshot(base).files["cart.py"]


def test_only_unprotected_versions_can_be_checked_and_cancel_keeps_them(qtbot, monkeypatch, rows):
    delete = Mock()
    confirm = Mock(return_value=False)
    monkeypatch.setattr(cleanup, "confirm", confirm)
    dialog = open_dialog(qtbot, monkeypatch, lambda *_: rows, delete)
    qtbot.waitUntil(lambda: not dialog.working)
    table = dialog.table
    assert table.topLevelItemCount() == 4 and not dialog.selected()
    assert not dialog.remove.isEnabled()
    assert "可刪除 2" in dialog.status.text() and "受保護 2" in dialog.status.text()
    assert "a" * 10 in table.topLevelItem(0).text(1)
    assert "快照 #3" in table.topLevelItem(1).text(1)
    for pos in (2, 3):
        item = table.topLevelItem(pos)
        assert rows[pos].protected in item.text(5)
        assert not item.flags() & (Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
    dialog.all.click()
    assert dialog.selected() == rows[:2]
    assert "7 筆記憶" in dialog.selection.text()
    dialog.older.click()
    assert dialog.selected() == [rows[1]]
    dialog.clear.click()
    assert not dialog.selected() and not dialog.remove.isEnabled()
    table.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
    dialog.remove.click()
    assert dialog.selected() == rows[:1]
    prompt = confirm.call_args.args[2]
    for text in (
        "購物車",
        "1 個版本",
        "2 筆記憶",
        "無法復原",
        "Git",
        "原始檔",
        "任務紀錄",
        "都會保留",
    ):
        assert text in prompt
    dialog.reject()
    delete.assert_not_called()


def test_workers_block_repeat_and_close_then_refresh_the_actual_result(qtbot, monkeypatch, rows):
    calls = []
    release_load, release_delete = Event(), Event()
    main_thread = get_ident()

    def preview(db, pid):
        calls.append(("load", pid, get_ident()))
        assert release_load.wait(10)
        return rows

    def delete(db, pid, ids):
        calls.append(("delete", pid, get_ident(), ids))
        assert release_delete.wait(10)
        rows.pop(1)
        return 1

    monkeypatch.setattr(cleanup, "confirm", lambda *args: True)
    dialog = open_dialog(qtbot, monkeypatch, preview, delete)
    try:
        for gate in (release_load, release_delete):
            if gate is release_delete:
                dialog.all.click()
                dialog.remove.click()
            assert dialog.working
            assert not any(
                w.isEnabled() for w in (dialog.remove, dialog.refresh, dialog.cancel, dialog.table)
            )
            dialog.delete_selected()
            dialog.load()
            dialog.reject()
            dialog.close()
            assert dialog.isVisible()
            gate.set()
            qtbot.waitUntil(lambda: not dialog.working)
    finally:
        release_load.set()
        release_delete.set()
    assert [call[0] for call in calls] == ["load", "delete", "load"]
    assert all(call[1] == 42 and call[2] != main_thread for call in calls)
    assert calls[1][3] == {3, 4}
    assert "已刪除 1 個版本" in dialog.status.text()
    assert dialog.table.topLevelItemCount() == 3 and not dialog.selected()
    assert not dialog.remove.isEnabled()


def test_errors_never_claim_success_and_preview_can_be_retried(qtbot, monkeypatch, rows):
    preview = Mock(side_effect=[Problem("讀取錯誤"), rows, rows])
    delete = Mock(side_effect=Problem("版本已被任務使用"))
    monkeypatch.setattr(cleanup, "confirm", lambda *args: True)
    dialog = open_dialog(qtbot, monkeypatch, preview, delete)
    qtbot.waitUntil(lambda: not dialog.working)
    assert "讀取錯誤" in dialog.status.text() and not dialog.remove.isEnabled()
    dialog.refresh.click()
    qtbot.waitUntil(lambda: not dialog.working)
    dialog.older.click()
    dialog.remove.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert "版本已被任務使用" in dialog.status.text() and "已刪除" not in dialog.status.text()
    dialog.refresh.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert dialog.table.topLevelItemCount() == 4 and not dialog.selected()
    assert delete.call_count == 1


def test_successful_delete_and_failed_refresh_have_separate_results(qtbot, monkeypatch, rows):
    preview = Mock(side_effect=[rows, Problem("讀取受阻")])
    monkeypatch.setattr(cleanup, "confirm", lambda *args: True)
    dialog = open_dialog(qtbot, monkeypatch, preview, Mock(return_value=1))
    qtbot.waitUntil(lambda: not dialog.working)
    dialog.older.click()
    dialog.remove.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert dialog.deleted_count == 1
    assert "已刪除 1 個版本" in dialog.status.text() and "讀取受阻" in dialog.status.text()
    assert not dialog.remove.isEnabled() and not dialog.table.topLevelItemCount()

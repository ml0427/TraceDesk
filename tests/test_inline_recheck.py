"""Drive the modal report through Main.result with offline model responses."""

from threading import Event, get_ident

import pytest
import test_engine as cases
import test_ui as ui
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QPushButton

from tracedesk.dispute_ui import BatchReviewDialog
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import Problem
from tracedesk.panels import ResultDialog
from tracedesk.sample import DEMO_REQUEST, create_demo

themed_app = ui.themed_app
window = ui.window


def reviewed(window, qtbot, *issues):
    window.refresh(create_demo(window.db))
    qtbot.waitUntil(lambda: not window.watching, timeout=20000)
    findings = [cases.finding() | dict(path="cart.py", line=11, issue=issue) for issue in issues]
    reviewer = cases.Fake(cases.review("BLOCK", findings), cases.review())
    run = cases.task(window, REVIEW_ONLY, reviewer, DEMO_REQUEST)
    assert run["state"] == "需處理"
    return run["id"]


def buttons(dialog):
    return {b.text(): b for b in dialog.findChildren(QPushButton) if b.isVisible()}


def with_report(qtbot, window, rid, exercise):
    errors = []

    def visit():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, ResultDialog)
            dialog.tabs.setCurrentWidget(dialog.disputes)
            qtbot.waitUntil(dialog.disputes.targets.start.isEnabled, timeout=15000)
            assert dialog.disputes.targets.pick.currentData() == "original"
            exercise(dialog)
        except Exception as exc:
            # Re-raise outside the nested Qt event loop after dismissing the dialog.
            errors.append(exc)
        finally:
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, visit)
    window.result(rid)
    if errors:
        raise errors[0]


def finished(qtbot, window, dialog):
    assert dialog.isVisible()
    qtbot.waitUntil(lambda: not dialog.reviewing and not window.busy, timeout=20000)
    assert QApplication.activeModalWidget() is dialog


def cleared(reason):
    return dict(outcome="確認誤判", reason=reason, path="cart.py", quote="def shipping(amount):")


def test_running_review_replaces_editor_and_keeps_drafts_in_same_dialog(qtbot, window, monkeypatch):
    rid = reviewed(window, qtbot, "運費門檻", "運費金額")
    entered, release = Event(), Event()

    def reviewing():
        entered.set()
        assert release.wait(30)
        return cleared("已核對運費金額")

    model = cases.Fake(reviewing, cleared("已核對運費門檻"))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: model)

    def exercise(dialog):
        panel = dialog.disputes
        panel.note.setPlainText("第一項未送出的說明")
        panel.pick.setCurrentIndex(1)
        panel.note.setPlainText("只查第二項")
        try:
            panel.targets.start.click()
            assert dialog.isVisible()
            qtbot.waitUntil(entered.is_set, timeout=20000)
            assert QApplication.activeModalWidget() is dialog and dialog.reviewing
            assert dialog.tabs.currentWidget() is panel and panel.detail.isVisible()
            assert "運費金額" in panel.detail.toPlainText()
            assert panel.progress.isVisible() and not panel.note.isVisible()
            qtbot.waitUntil(lambda: "AI" in panel.progress.phase.text())
            assert panel.progress.stop.isVisible() and not panel.pick.isEnabled()
            assert not panel.targets.start.isVisible() and "整份重新審查" not in buttons(dialog)
            qtbot.keyClick(dialog.tabs, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
            assert dialog.tabs.currentWidget() is panel
        finally:
            release.set()
        finished(qtbot, window, dialog)
        panel = dialog.disputes
        assert dialog.tabs.currentWidget() is panel and panel.pick.count() == 1
        assert panel.note.isVisible() and panel.note.toPlainText() == "第一項未送出的說明"
        assert "已核對運費金額" in dialog.technical.toPlainText()
        qtbot.waitUntil(panel.targets.start.isEnabled, timeout=15000)
        panel.targets.start.click()
        finished(qtbot, window, dialog)
        assert dialog.tabs.currentIndex() == 0
        assert window.db.run(rid)["state"] == "待結案"
        assert "確認結案" in buttons(dialog)
        assert all(dialog.tabs.isTabEnabled(i) for i in range(dialog.tabs.count()))
        buttons(dialog)["確認結案"].click()

    with_report(qtbot, window, rid, exercise)
    qtbot.waitUntil(lambda: not window.busy, timeout=20000)
    run = window.db.run(rid)
    assert run["state"] == "已結案"
    assert [r["note"] for r in run["result"]["rulings"]] == ["只查第二項", "第一項未送出的說明"]
    assert len(model.calls) == 2


@pytest.mark.parametrize("multi", [False, True])
def test_retry_only_rechecks_remaining_item_in_same_report(qtbot, window, monkeypatch, multi):
    issues = ["運費門檻", "運費金額"] if multi else ["運費金額"]
    rid = reviewed(window, qtbot, *issues)
    prior = [cleared("已核對運費門檻")] if multi else []
    model = cases.Fake(*prior, Problem("模擬連線中斷"), cleared("已重新核對運費金額"))
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: model)

    def select_all(batch):
        batch.select_all.click()
        batch.items.setCurrentRow(1)
        batch.note.setPlainText("重試時沿用這段說明")
        batch.start.click()
        return batch.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", select_all)

    def exercise(dialog):
        if multi:
            dialog.disputes.batch.click()
        else:
            dialog.disputes.note.setPlainText("重試時沿用這段說明")
            dialog.disputes.targets.start.click()
        finished(qtbot, window, dialog)
        assert dialog.tabs.currentWidget() is dialog.disputes
        run = window.db.run(rid)
        assert run["state"] == "失敗" and len(run["result"].get("rulings", [])) == len(prior)
        assert "模擬連線中斷" in dialog.disputes.status.text()
        assert dialog.disputes.note.toPlainText() == "重試時沿用這段說明"
        buttons(dialog)["重試任務"].click()
        finished(qtbot, window, dialog)
        assert "確認結案" in buttons(dialog)

    with_report(qtbot, window, rid, exercise)
    run = window.db.run(rid)
    assert run["state"] == "待結案"
    assert [r["note"] for r in run["result"]["rulings"]] == [""] * len(prior) + [
        "重試時沿用這段說明"
    ]
    assert len(model.calls) == len(prior) + 2
    assert all("重試時沿用這段說明" in prompt for prompt, _ in model.calls[-2:])


def test_stopped_batch_keeps_selected_version_and_edited_notes(qtbot, window, monkeypatch):
    rid = reviewed(window, qtbot, "運費門檻", "運費金額")
    entered = Event()

    class Hold:
        def ask(self, prompt, schema, opts, control, log):
            entered.set()
            assert control.stop.wait(20)
            control.check()

    def choose(batch):
        batch.select_all.click()
        batch.note.setPlainText("在多項複核中更新的說明")
        batch.start.click()
        return batch.result()

    def targets(_db, run, _cursor):
        rows = [("原審查版本", "original"), ("工作區", "workspace")]
        return rows, "workspace" if run["state"] == "已停止" else "original", "", ""

    monkeypatch.setattr("tracedesk.engine.Codex", Hold)
    monkeypatch.setattr("tracedesk.dispute_ui.load_targets", targets)
    monkeypatch.setattr(BatchReviewDialog, "exec", choose)

    def exercise(dialog):
        panel = dialog.disputes
        panel.note.setPlainText("單項編輯中的舊說明")
        panel.batch.click()
        qtbot.waitUntil(entered.is_set, timeout=15000)
        assert "1 / 2" in panel.progress.count.text()
        panel.progress.pause.click()
        qtbot.waitUntil(lambda: panel.progress.pause.text() == "繼續")
        panel.progress.pause.click()
        assert not window.control.pause.is_set()
        panel.progress.stop.click()
        finished(qtbot, window, dialog)
        panel = dialog.disputes
        assert "已停止" in panel.status.text() and "重試任務" in buttons(dialog)
        assert panel.note.toPlainText() == "在多項複核中更新的說明"
        qtbot.waitUntil(panel.targets.start.isEnabled)
        assert panel.targets.pick.currentData() == "original"

    with_report(qtbot, window, rid, exercise)
    assert window.db.run(rid)["state"] == "已停止"


def test_return_to_dashboard_leaves_review_running(qtbot, window, monkeypatch):
    rid = reviewed(window, qtbot, "運費金額")
    entered, release = Event(), Event()

    def reviewing():
        entered.set()
        assert release.wait(30)
        return cleared("完成背景複核")

    monkeypatch.setattr("tracedesk.engine.Codex", lambda: cases.Fake(reviewing))

    def exercise(dialog):
        dialog.disputes.targets.start.click()
        qtbot.waitUntil(entered.is_set, timeout=15000)
        buttons(dialog)["回工作台"].click()

    try:
        with_report(qtbot, window, rid, exercise)
        assert window.busy and window.review_dialog is None
        assert window.pages.currentWidget() is window.dash
    finally:
        release.set()
    qtbot.waitUntil(lambda: not window.busy, timeout=20000)
    assert window.db.run(rid)["state"] == "待結案"


def test_validation_failure_retains_draft_and_same_item_can_be_rechecked(
    qtbot, window, monkeypatch
):
    import tracedesk.window as main

    rid = reviewed(window, qtbot, "運費門檻", "運費金額")
    submit = main.submit_dispute
    thread = get_ident()
    workers = []

    def reject_submission(*args):
        workers.append(get_ident())
        raise Problem("模擬版本已變動")

    answer = dict(outcome="證據不足", reason="尚待確認免運金額", path="", quote="")
    monkeypatch.setattr(main, "submit_dispute", reject_submission)
    monkeypatch.setattr("tracedesk.engine.Codex", lambda: cases.Fake(answer))

    def exercise(dialog):
        panel = dialog.disputes
        panel.pick.setCurrentIndex(1)
        panel.note.setPlainText("核對折扣前金額")
        panel.targets.start.click()
        finished(qtbot, window, dialog)
        panel = dialog.disputes
        assert workers and workers[0] != thread
        assert "模擬版本已變動" in panel.status.text()
        assert panel.pick.currentIndex() == 1
        assert panel.note.toPlainText() == "核對折扣前金額"
        monkeypatch.setattr(main, "submit_dispute", submit)
        qtbot.waitUntil(panel.targets.start.isEnabled)
        panel.targets.start.click()
        finished(qtbot, window, dialog)
        panel = dialog.disputes
        assert panel.pick.currentIndex() == 1 and panel.note.toPlainText() == ""
        assert "尚待確認免運金額" in panel.detail.toPlainText()
        assert "證據不足" in panel.status.text()

    with_report(qtbot, window, rid, exercise)

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tracedesk.dispute_ui import BatchReviewDialog
from tracedesk.disputes import FIX, RECHECK
from tracedesk.panels import DisputePanel


@pytest.fixture
def review():
    items = [
        dict(
            level="阻擋",
            path="src/" + "long/" * 35 + "check.py",
            line=i,
            issue=f"問題 {i}",
            evidence="證據",
            fix="建議",
        )
        for i in range(1, 14)
    ]
    check = dict(role="邏輯審查", part=1, verdict="BLOCK", findings=items, resolved=["1.0.1"])
    return dict(number=1, checks=[check])


@pytest.mark.parametrize("note", ["", "已調整第三項"])
def test_single_review_emits_only_selected_key(qtbot, review, note):
    finished = []
    dialog = SimpleNamespace(finish=finished.append)
    scope = dict(kind="workspace", base="a" * 40, tip="b" * 40)
    panel = DisputePanel(dialog, review, dict(scope=scope))
    qtbot.addWidget(panel)
    panel.resize(760, 440)
    panel.show()
    qtbot.waitUntil(panel.isVisible)
    assert panel.minimumSizeHint().width() <= 760 and panel.width() <= 760
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == FIX)
    assert button.isVisible() and panel.rect().contains(button.geometry())
    assert not panel.pick.geometry().intersects(button.geometry())
    assert panel.pick.count() == 12
    panel.note.setPlainText("另一個問題的草稿")
    panel.pick.setCurrentIndex(1)
    assert panel.note.toPlainText() == ""
    panel.note.setPlainText(note)
    button.click()
    assert finished == ["dispute"]
    assert dialog.dispute == ("1.0.2", FIX, note)


def test_single_review_hidden_for_commit_range(qtbot, review):
    panel = DisputePanel(None, review, dict(scope=dict(kind="range")))
    qtbot.addWidget(panel)
    assert {FIX, "勾選多項複核"}.isdisjoint(b.text() for b in panel.findChildren(QPushButton))


def test_impact_first_copy_and_history(qtbot, review, monkeypatch):
    finding = review["checks"][0]["findings"][0]
    finding.update(
        before="原本金額",
        after="現在金額",
        question="是否減免？",
        action="詢問承辦人",
        evidence="<b>原始證據</b>",
    )
    rules = [
        dict(key="1.0.0", action=RECHECK, outcome="原判成立", reason="舊判斷", note="原反證"),
        dict(key="1.0.0", action=FIX, outcome="證據不足", reason="缺少對照", git_evidence="未暫存"),
    ]
    panel = DisputePanel(None, review, dict(scope=dict(kind="workspace"), rulings=rules))
    qtbot.addWidget(panel)
    panel.resize(860, 680)
    panel.show()
    summary = panel.detail.toPlainText()
    for text in ("待確認", "原本金額", "現在金額", "是否減免？", "詢問承辦人", "缺少對照"):
        assert text in summary
    assert "舊判斷" not in summary and "原始證據" not in summary
    copied = []
    monkeypatch.setattr(
        "tracedesk.panels.QApplication",
        SimpleNamespace(clipboard=lambda: SimpleNamespace(setText=copied.append)),
    )
    panel.copy_finding()
    panel.expand.click()
    for text in ("舊判斷", "原反證", "未暫存", "<b>原始證據</b>", finding["path"]):
        assert text in copied[0] and text in panel.detail.toPlainText()
    panel.pick.setCurrentIndex(1)
    assert not panel.expand.isChecked()
    assert "問題 3" in panel.detail.toPlainText() and "原反證" not in panel.detail.toPlainText()


def test_multi_review_emits_only_checked_keys_and_separate_notes(qtbot, review, monkeypatch):
    finished = []
    dialog = SimpleNamespace(finish=finished.append)
    panel = DisputePanel(dialog, review, dict(scope=dict(kind="workspace")))
    qtbot.addWidget(panel)
    panel.resize(760, 440)
    panel.show()
    panel.note.setPlainText("第一項說明")
    panel.pick.setCurrentIndex(1)
    panel.note.setPlainText("未勾選的草稿")
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == "勾選多項複核")
    assert button.isVisible() and panel.rect().contains(button.geometry())

    def choose(dlg):
        dlg.resize(720, 440)
        dlg.show()
        assert dlg.width() <= 720 and dlg.height() <= 440
        assert dlg.items.count() == 12 and dlg.checked() == []
        assert dlg.note.toPlainText() == "未勾選的草稿"
        dlg.items.item(2).setCheckState(Qt.CheckState.Checked)
        assert not dlg.start.isEnabled()
        dlg.items.setCurrentRow(2)
        dlg.note.setPlainText("第四項說明")
        dlg.items.setCurrentRow(0)
        assert dlg.note.toPlainText() == "第一項說明"
        dlg.items.item(0).setCheckState(Qt.CheckState.Checked)
        assert dlg.start.isEnabled() and "2" in dlg.count.text()
        dlg.start.click()
        return dlg.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", choose)
    button.click()
    assert finished == ["dispute"]
    assert dialog.dispute == (
        ["1.0.0", "1.0.3"],
        FIX,
        {"1.0.0": "第一項說明", "1.0.3": "第四項說明"},
    )


def test_multi_invalid_note_and_cancel_keep_drafts(qtbot, review, monkeypatch):
    panel = DisputePanel(None, review, dict(scope=dict(kind="workspace")))
    qtbot.addWidget(panel)
    messages = []
    monkeypatch.setattr("tracedesk.dispute_ui.info", lambda parent, msg: messages.append(str(msg)))

    def cancel(dlg):
        dlg.items.item(0).setCheckState(Qt.CheckState.Checked)
        dlg.note.setPlainText("保留說明")
        dlg.items.item(1).setCheckState(Qt.CheckState.Checked)
        dlg.items.setCurrentRow(1)
        dlg.note.setPlainText("x" * 6001)
        dlg.items.setCurrentRow(0)
        dlg.start.click()
        assert messages and dlg.items.currentRow() == 1
        assert not hasattr(dlg, "dispute")
        dlg.reject()
        return dlg.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", cancel)
    panel.choose_batch()
    assert panel.note.toPlainText() == "保留說明"
    panel.pick.setCurrentIndex(1)
    assert panel.note.toPlainText() == "x" * 6001

from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tracedesk.dispute_ui import BatchReviewDialog
from tracedesk.disputes import FIX, RECHECK
from tracedesk.panels import DisputePanel
from tracedesk.ui_kit import Job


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
@pytest.mark.parametrize(
    "value,action", [("workspace", FIX), ("original", RECHECK), ("a" * 40, FIX)]
)
def test_single_review_emits_only_selected_key(qtbot, review, note, value, action, monkeypatch):
    finished = []
    dialog = SimpleNamespace(finish=finished.append, db=object())
    scope = dict(kind="workspace", base="a" * 40, tip="b" * 40)
    main_thread = get_ident()
    calls = []

    def load(db, run, cursor):
        calls.append((get_ident(), cursor))
        rows = [("原審查版本", "original"), ("目前工作區", "workspace")]
        if value == "a" * 40:
            rows.append(("feature/" + "topic-" * 24 + " · " + value[:10] + " · 修正金額", value))
            return rows, value, "", "已選擇最新提交。"
        return rows, value, "", ""

    monkeypatch.setattr("tracedesk.dispute_ui.load_targets", load)
    panel = DisputePanel(dialog, review, dict(scope=scope), run=dict(id=1))
    qtbot.addWidget(panel)
    panel.resize(760, 440)
    assert not calls
    panel.show()
    qtbot.waitUntil(panel.targets.start.isEnabled)
    assert len(calls) == 1 and calls[0][0] != main_thread
    assert panel.minimumSizeHint().width() <= 760 and panel.width() <= 760
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == "開始複核")
    assert button.isVisible() and panel.targets.rect().contains(button.geometry())
    assert not panel.targets.pick.geometry().intersects(button.geometry())
    assert panel.targets.pick.currentData() == value
    if value == "a" * 40:
        assert value[:10] in panel.targets.status.text()
        panel.targets.pick.setCurrentIndex(0)
        assert "最新提交" not in panel.targets.status.text()
        panel.targets.pick.setCurrentIndex(2)
    assert panel.pick.count() == 12
    panel.note.setPlainText("另一個問題的草稿")
    panel.pick.setCurrentIndex(1)
    assert panel.note.toPlainText() == ""
    panel.note.setPlainText(note)
    button.click()
    assert finished == ["dispute"]
    assert dialog.dispute == ("1.0.2", action, note, value)


def test_range_has_shared_batch_button_without_separate_versions(qtbot, review):
    panel = DisputePanel(None, review, dict(scope=dict(kind="range")))
    qtbot.addWidget(panel)
    assert panel.batch.text() == "多項複核／全選"
    assert {FIX, "複核已提交修正", "獨立複核原版本"}.isdisjoint(
        b.text() for b in panel.findChildren(QPushButton)
    )


@pytest.mark.parametrize("kind", ["workspace", "range"])
def test_single_remaining_issue_has_no_batch_action(qtbot, review, kind):
    review["checks"][0]["findings"] = review["checks"][0]["findings"][:2]
    panel = DisputePanel(None, review, dict(scope=dict(kind=kind)))
    qtbot.addWidget(panel)
    assert len(panel.options) == 1 and panel.batch is None


@pytest.mark.parametrize("kind", ["workspace", "range"])
@pytest.mark.parametrize(
    "target,action", [("workspace", FIX), ("original", RECHECK), ("b" * 40, FIX)]
)
def test_batch_all_uses_selected_version(qtbot, review, kind, target, action, monkeypatch):
    finished = []
    dialog = SimpleNamespace(finish=finished.append, db=object())
    sha = "b" * 40
    rows = [
        ("工作區（含未提交修改）", "workspace"),
        ("原審查版本", "original"),
        ("feature/" + "branch-" * 46 + "  ·  " + sha[:10] + "  ·  " + "長標題" * 60, sha),
    ]
    monkeypatch.setattr("tracedesk.dispute_ui.load_targets", lambda *_: (rows, None, "", ""))
    panel = DisputePanel(dialog, review, dict(scope=dict(kind=kind)), run=dict(id=2))
    qtbot.addWidget(panel)
    panel.resize(710, 460)
    panel.show()
    qtbot.waitUntil(panel.targets.pick.isEnabled)
    assert panel.batch.isVisible() and panel.width() <= 710
    assert panel.rect().contains(panel.batch.geometry())
    assert panel.batch.geometry().left() > panel.pick.geometry().right()
    assert abs(panel.batch.geometry().center().y() - panel.pick.geometry().center().y()) <= 1
    assert panel.targets.pick.currentIndex() == -1
    monkeypatch.setattr(BatchReviewDialog, "exec", lambda _: pytest.fail("no target selected"))
    panel.batch.click()
    assert "請先選擇複核版本" in panel.targets.status.text() and not finished
    panel.targets.pick.setCurrentIndex(panel.targets.pick.findData(target))
    panel.note.setPlainText("第一項說明")

    def choose(dlg):
        dlg.resize(520, 440)
        dlg.show()
        assert dlg.width() <= 520 and dlg.height() <= 440
        assert dlg.target == target
        expected = {"workspace": "工作區", "original": "原審查版本"}.get(target, sha[:10])
        assert expected in dlg.version.text()
        for widget in (dlg.select_all, dlg.clear_all, dlg.count, dlg.start):
            assert widget.isVisible() and dlg.rect().contains(widget.geometry())
        assert not dlg.checked() and not dlg.start.isEnabled()
        dlg.select_all.click()
        assert dlg.checked() == list(panel.options) and dlg.start.isEnabled()
        assert "12 / 12" in dlg.count.text() and not dlg.select_all.isEnabled()
        dlg.items.setCurrentRow(1)
        dlg.note.setPlainText("第三項說明")
        dlg.clear_all.click()
        assert not dlg.checked() and not dlg.start.isEnabled()
        assert "0 / 12" in dlg.count.text() and not dlg.clear_all.isEnabled()
        dlg.select_all.click()
        assert not finished and not hasattr(dlg, "dispute")
        dlg.start.click()
        return dlg.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", choose)
    panel.batch.click()
    assert finished == ["dispute"]
    notes = dict.fromkeys(panel.options, "")
    notes.update({"1.0.0": "第一項說明", "1.0.2": "第三項說明"})
    assert dialog.dispute == (list(panel.options), action, notes, target)


def test_target_loading_failure_and_more_never_pick_a_version(qtbot, review, monkeypatch):
    calls, finished = [], []
    sha = "a" * 40

    def load(db, run, cursor):
        calls.append(cursor)
        if len(calls) == 1:
            raise RuntimeError("無法讀取版本")
        if not cursor:
            rows = [("原審查版本", "original"), ("工作區", "workspace"), ("提交 B", "b" * 40)]
            return rows, None, "earlier", "請選擇要複核的版本"
        return [("提交 A", sha)], None, "", ""

    monkeypatch.setattr("tracedesk.dispute_ui.load_targets", load)
    dialog = SimpleNamespace(finish=finished.append, db=object())
    panel = DisputePanel(dialog, review, dict(scope=dict(kind="range")), run=dict(id=1))
    qtbot.addWidget(panel)
    panel.show()
    targets = panel.targets
    targets.start.click()
    qtbot.waitUntil(targets.refresh.isEnabled)
    assert "無法讀取版本" in targets.status.text() and not targets.start.isEnabled()
    targets.refresh.click()
    qtbot.waitUntil(targets.more.isVisible)
    assert targets.pick.currentIndex() == -1 and not targets.start.isEnabled()
    targets.more.click()
    assert not targets.start.isEnabled() and not targets.pick.isEnabled()
    qtbot.waitUntil(targets.pick.isEnabled)
    assert targets.pick.currentIndex() == -1 and not targets.start.isEnabled()
    assert calls == ["", "", "earlier"] and targets.pick.count() == 4
    targets.pick.setCurrentIndex(targets.pick.findData("original"))
    assert "原審查" in targets.status.text() and "請選擇" not in targets.status.text()
    targets.pick.setCurrentIndex(targets.pick.findData("workspace"))
    assert "尚未提交" in targets.status.text()
    targets.pick.setCurrentIndex(targets.pick.findData(sha))
    assert sha[:10] in targets.status.text()
    assert targets.start.isEnabled() and not finished
    targets.start.click()
    assert finished == ["dispute"] and dialog.dispute == ("1.0.0", FIX, "", sha)


def test_closing_while_loading_targets_does_not_destroy_running_job(
    qtbot, qapp, review, monkeypatch
):
    started, release = Event(), Event()

    def load(*args):
        started.set()
        assert release.wait(10)
        return [("原審查版本", "original")], "original", "", ""

    monkeypatch.setattr("tracedesk.dispute_ui.load_targets", load)
    panel = DisputePanel(SimpleNamespace(db=object()), review, dict(scope={}), run=dict(id=1))
    panel.show()
    try:
        qtbot.waitUntil(started.is_set)
        assert not panel.targets.start.isEnabled()
        job = next(j for j in qapp.findChildren(Job) if j.thread.isRunning())
        with qtbot.waitSignal(panel.destroyed):
            panel.deleteLater()
        with qtbot.waitSignal(job.destroyed):
            release.set()
    finally:
        release.set()


@pytest.mark.parametrize(
    "target, expected",
    [("workspace", "HEAD 1234567890"), ("1234567890" * 4, "提交 1234567890")],
)
def test_review_history_shows_the_branch_and_snapshot_once(qtbot, review, target, expected):
    rule = dict(
        key="1.0.0",
        action=FIX,
        outcome="仍有問題",
        reason="仍有疑慮",
        fix_target=target,
        review_branch="topic",
        review_head="1234567890" * 4,
    )
    panel = DisputePanel(None, review, dict(scope=dict(kind="workspace"), rulings=[rule]))
    qtbot.addWidget(panel)
    text = panel.detail.toPlainText()
    assert "topic" in text and expected in text and text.count("1234567890") == 1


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


def test_only_current_observations_appear_separately_from_the_finding(qtbot, review):
    observation = dict(
        condition="大量訂單同時送出",
        impact="可能延遲 <b>通知</b>",
        path="src/notify.py",
        quote="if count < limit:",
    )
    ruling = dict(key="1.0.0", action=FIX, outcome="仍有問題", reason="原折扣仍算錯")
    rules = [
        ruling | dict(observations=[observation | dict(condition="過期觀察")]),
        ruling | dict(observations=[observation, observation]),
    ]
    panel = DisputePanel(None, review, dict(scope=dict(kind="workspace"), rulings=rules))
    qtbot.addWidget(panel)
    assert panel.pick.count() == 12
    summary = panel.detail.toPlainText()
    assert panel.detail.title.startswith("目前狀態　阻擋") and "原折扣仍算錯" in summary
    assert "額外觀察（不阻擋）" in summary
    assert summary.count(observation["condition"]) == 1 and observation["impact"] in summary
    assert observation["path"] not in summary and observation["quote"] not in summary
    panel.expand.click()
    for text in (panel.detail.full_text(), panel.detail.toPlainText()):
        assert "過期觀察" not in text
        assert text.count(observation["path"]) == text.count(observation["quote"]) == 1
    panel.pick.setCurrentIndex(1)
    assert "額外觀察" not in panel.detail.full_text()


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
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == "多項複核／全選")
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
        "workspace",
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

    def reopen(dlg):
        assert dlg.checked() == ["1.0.0", "1.0.2"]
        assert dlg.note.toPlainText() == "x" * 6001
        dlg.items.setCurrentRow(0)
        assert dlg.note.toPlainText() == "保留說明"
        return dlg.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", reopen)
    panel.choose_batch()

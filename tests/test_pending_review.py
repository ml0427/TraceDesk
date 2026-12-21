"""The latest decision and outstanding evidence determine what users see."""

from types import SimpleNamespace

import pytest
import test_engine as cases
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QPushButton

from tracedesk.brief import business_report
from tracedesk.disputes import CONFIRM, DISMISS, FIX, RECHECK, SKIP, unresolved
from tracedesk.engine import REVIEW_ONLY, accept, submit_dispute
from tracedesk.files import Problem
from tracedesk.panels import DisputePanel, ResultDialog, color
from tracedesk.reports import report
from tracedesk.ui_kit import GOLD, Timeline

project = cases.ctx


def question():
    return cases.finding() | dict(
        level="待確認",
        issue="會員會少付一元，可能影響原本的優惠。",
        before="會員每次折一元。",
        after="會員每次折兩元。",
        question="是否同意把每次優惠提高到兩元？",
        action="請核對優惠辦法。",
    )


@pytest.mark.parametrize("verdict", ["PASS", "BLOCK", "UNCERTAIN"])
def test_question_without_confirmed_error_needs_a_decision(project, verdict, qtbot):
    project.file.write_bytes(b"return price - 2")
    fake = cases.Fake(cases.review(verdict, [question()]), cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    rid = run["id"]
    rd = run["result"]["rounds"][-1]
    assert run["state"] == "待確認" and "passed" not in run["result"]
    assert rd["checks"][0]["verdict"] == "UNCERTAIN"
    assert "before" in fake.calls[0][0] and "question" in fake.calls[0][0]
    with pytest.raises(Problem):
        accept(project.db, rid)
    for text in (business_report(project.db, rid).text(), report(project.db, rid)):
        assert "待確認" in text and "需要修正" not in text and "需修正" not in text
        assert all(question()[k] in text for k in ("before", "after", "question", "issue"))
    dlg = ResultDialog(None, project.db, rid)
    qtbot.addWidget(dlg)
    assert question()["question"] in dlg.disputes.detail.toPlainText()
    flow = Timeline()
    qtbot.addWidget(flow)
    flow.mark_round(rd)
    assert color(run["state"]) == GOLD
    assert flow.marks == {"邏輯審查": "待確認", "寫法審查": "通過"}
    assert cases.respond(project, rid, DISMISS, cases.Fake(), "確認本期是兩元。") == "待結案"
    accept(project.db, rid)


def test_resolved_block_does_not_hide_a_remaining_question_in_the_same_check(project):
    project.file.write_bytes(b"return price - 2")
    answer = cases.review("PASS", [cases.finding(), question()])
    run = cases.task(project, REVIEW_ONLY, cases.Fake(answer, cases.review()))
    rid = run["id"]
    assert (
        run["state"] == "需處理" and run["result"]["rounds"][0]["checks"][0]["verdict"] == "BLOCK"
    )
    text = business_report(project.db, rid).text()
    assert "需要處理的問題" in text and "待確認的問題" in text
    assert cases.respond(project, rid, SKIP, cases.Fake(), "") == "待確認"
    text = business_report(project.db, rid).text()
    assert "需要處理的問題" not in text and "需要修正" not in text
    assert "待確認的問題" in text and "功能邏輯　待確認" in text
    assert len(unresolved(project.db.run(rid)["result"]["rounds"][0])) == 1


def test_advice_is_optional_and_empty_evidence_cannot_confirm_error(project):
    project.file.write_bytes(b"return price - 2")
    advice = cases.finding() | dict(level="建議")
    first = cases.task(
        project, REVIEW_ONLY, cases.Fake(cases.review("PASS", [advice]), cases.review())
    )
    assert (
        first["state"] == "待結案" and "其他建議" in business_report(project.db, first["id"]).text()
    )
    doubtful = cases.finding() | dict(evidence="  ")
    second = cases.task(
        project, REVIEW_ONLY, cases.Fake(cases.review("BLOCK", [doubtful]), cases.review())
    )
    assert second["state"] == "待確認"
    assert second["result"]["rounds"][0]["checks"][0]["findings"][0]["level"] == "待確認"


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_after_skipping_previous_lack_of_evidence_is_history_only(project, action):
    rid = cases.rejected(project, cases.finding())
    client = cases.Fake(dict(outcome="證據不足", reason="前一次尚未確認的原因", path="", quote=""))
    assert cases.respond(project, rid, action, client, "請再查證") == "待確認"
    assert cases.respond(project, rid, SKIP, cases.Fake(), "") == "待結案"
    text = business_report(project.db, rid).text()
    assert "剩餘 0 項意見待處理" in text and "已略過" in text
    assert "證據不足" not in text and "前一次尚未確認的原因" not in text
    details = report(project.db, rid)
    assert details.index("本次略過") < details.index("前一次尚未確認的原因")
    assert "證據不足" in details


def test_replacing_an_interrupted_queue_needs_confirmation_and_restores_notes(
    project, qtbot, monkeypatch
):
    rid = cases.rejected(project, cases.finding(), cases.finding())
    run = project.db.run(rid)
    r = run["result"]
    rd = r["rounds"][0]
    keys = list(unresolved(rd))
    r["pending"] = dict(key=keys[0], action=FIX, note="第一項說明")
    r["fix_queue"] = [dict(key=keys[1], action=FIX, note="第二項說明")]
    r["fix_total"] = 2
    project.db.update(rid, state="已停止", result=r)
    assert "剩餘 2 項" in business_report(project.db, rid).text()
    finished = []
    dialog = SimpleNamespace(finish=finished.append)
    panel = DisputePanel(dialog, rd, r)
    qtbot.addWidget(panel)
    assert panel.note.toPlainText() == "第一項說明"
    panel.pick.setCurrentIndex(1)
    assert panel.note.toPlainText() == "第二項說明"
    replies = iter([False, True])
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *a: next(replies))
    panel.send(FIX, "workspace")
    assert not finished
    panel.send(FIX, "workspace")
    assert finished == ["dispute"] and dialog.dispute == (keys[1], FIX, "第二項說明", "workspace")


def test_impossible_location_does_not_count_as_a_confirmed_error(project):
    project.file.write_bytes(b"x=1")
    fake = cases.Fake(cases.review("BLOCK", [cases.finding() | dict(line=12345)]), cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認"
    assert "無法核對" in run["result"]["rounds"][0]["checks"][0]["summary"]


def test_human_confirmation_is_scoped_and_needs_an_explanation(project, qtbot, monkeypatch):
    c = project
    c.file.write_bytes(b"return price - 2")
    run = cases.task(
        c,
        REVIEW_ONLY,
        cases.Fake(cases.review("BLOCK", [cases.finding(), question()]), cases.review()),
    )
    rid = run["id"]
    rd = run["result"]["rounds"][0]
    first, second = list(unresolved(rd))
    for key, note in [(first, "並非需求變更"), (second, "  ")]:
        with pytest.raises(Problem):
            submit_dispute(c.db, rid, key, CONFIRM, note)
        assert c.db.run(rid) == run
    dialog = ResultDialog(None, c.db, rid)
    qtbot.addWidget(dialog)
    panel = dialog.disputes
    assert panel.confirm_requirement.isHidden()
    panel.pick.setCurrentIndex(1)
    assert not panel.confirm_requirement.isHidden()
    monkeypatch.setattr("tracedesk.panels.confirm", lambda *args: True)
    panel.note.setPlainText("所有會員都適用新優惠。")
    panel.confirm_requirement.click()
    assert dialog.dispute == (second, CONFIRM, "所有會員都適用新優惠。")
    client = cases.Fake()
    assert cases.respond(c, rid, CONFIRM, client, "所有會員都適用新優惠。", idx=1) == "需處理"
    assert not client.calls
    current = c.db.run(rid)["result"]
    assert list(unresolved(current["rounds"][0])) == [first]
    text = business_report(c.db, rid).text()
    assert "第 2 項　已確認符合需求" in text and "所有會員都適用新優惠" in text
    with pytest.raises(Problem):
        accept(c.db, rid)


def test_report_scope_links_navigate_to_original_paths_and_never_open_external_urls(project, qtbot):
    c = project
    c.file.write_bytes(b"return price - 2")
    (c.root / "postman.json").write_bytes(b"unconfirmed")
    c.db.decide_index(c.db.project(c.pid), set(), {"postman.json"})
    run = cases.task(c, REVIEW_ONLY, cases.Fake(cases.review("PASS", [question()]), cases.review()))
    dlg = ResultDialog(None, c.db, run["id"])
    qtbot.addWidget(dlg)
    dlg.show()
    assert not dlg.reader.openLinks() and not dlg.reader.openExternalLinks()
    qtbot.waitUntil(dlg.isVisible)
    assert "scope:dismissed" in dlg.reader.toHtml()
    dlg.reader.anchorClicked.emit(QUrl("https://example.invalid"))
    assert dlg.tabs.currentIndex() == 0
    dlg.reader.anchorClicked.emit(QUrl("scope:dismissed"))
    assert dlg.tabs.currentWidget() == dlg.scope_report
    assert dlg.scope_report.paths.toPlainText() == "postman.json"
    dlg.tabs.setCurrentIndex(0)
    dlg.reader.anchorClicked.emit(QUrl("scope:sent"))
    assert dlg.scope_report.paths.toPlainText() == "main.py"
    assert "查看待確認事項" in [b.text() for b in dlg.findChildren(QPushButton)]

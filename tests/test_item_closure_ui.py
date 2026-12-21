"""Close a reviewed set of findings without approving an entire snapshot."""

from unittest.mock import Mock

import pytest
import test_engine as cases
import test_ui as ui
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QPushButton
from test_branches import commit, make, put

from tracedesk.baseline import sync
from tracedesk.disputes import FIX, unresolved
from tracedesk.engine import RANGE, REVIEW_ONLY, Pipeline, submit_dispute
from tracedesk.files import capture
from tracedesk.panels import ResultDialog

themed_app = ui.themed_app
window = ui.window


def completed_items(tmp_path, db, mode):
    root = make(tmp_path / "shop")
    put(root, "main.py", "def price():\n    return 1\n")
    first = commit(root, "initial")
    pid = db.add(
        root, "商店", "main", "", capture(root, first), dict(auto_memory=True, remote=False)
    )
    sync(db, pid)
    put(root, "main.py", "def price():\n    return 2\n")
    initial = {}
    if mode == RANGE:
        initial["interval"] = [first, commit(root, "change")]
    rid = db.new_run(pid, mode, "調整金額", initial)
    issues = [cases.finding() | {"issue": text} for text in ("金額不符", "折扣不符")]
    reviewer = cases.Fake(cases.review("BLOCK", issues), cases.review())
    assert Pipeline(db, rid, client=reviewer).execute() == "需處理"
    keys = list(unresolved(db.run(rid)["result"]["rounds"][-1]))
    assert len(keys) == 2
    put(root, "main.py", "def price():\n    return 3\n")
    target = commit(root, "fix") if mode == RANGE else "workspace"
    submit_dispute(db, rid, keys, FIX, dict.fromkeys(keys, ""), target)
    decision = dict(outcome="已修正", reason="核對修正", path="main.py", quote="return 3")
    reviewer = cases.Fake(decision, decision)
    assert Pipeline(db, rid, client=reviewer).execute() == "單項複核完成"
    assert len(reviewer.calls) == 2
    return pid, rid


@pytest.mark.parametrize("mode", [RANGE, REVIEW_ONLY])
def test_item_closure_requires_one_explicit_click_and_keeps_memory(
    mode, qtbot, window, tmp_path, monkeypatch
):
    db = window.db
    pid, rid = completed_items(tmp_path, db, mode)
    window.refresh(pid)
    qtbot.waitUntil(lambda: not window.watching, timeout=20000)
    assert window.rid == rid
    before = db.run(rid)
    branch = db.branch(pid, "main")
    if mode == RANGE:
        assert branch["anchor"] != branch["tip"]
    memory = db.cards(branch["memory"]), db.done(branch["memory"])
    start, confirm = Mock(), Mock(return_value=False)
    monkeypatch.setattr(window, "begin", start)
    monkeypatch.setattr("tracedesk.window.confirm", confirm)
    monkeypatch.setattr("tracedesk.panels.confirm", confirm)
    monkeypatch.setattr(QMessageBox, "exec", lambda _: pytest.fail("unexpected extra dialog"))

    def open_result(button):
        def choose(dlg):
            dlg.show()
            controls = {b.text(): b for b in dlg.findChildren(QPushButton) if b.isVisible()}
            if button:
                assert button in controls
                if button == "確認結案":
                    assert controls[button].objectName() == "primary"
                    assert "確認結案並更新記憶" not in controls
                qtbot.mouseClick(controls[button], Qt.MouseButton.LeftButton)
            else:
                dlg.close()
            assert dlg.action == ("close_items" if button == "確認結案" else "")
            return dlg.result()

        monkeypatch.setattr(ResultDialog, "exec", choose)
        window.result(rid)

    for close in ("關閉", None):
        open_result(close)
        assert db.run(rid) == before
    open_result("確認結案")
    qtbot.waitUntil(lambda: not window.busy, timeout=10000)
    confirm.assert_not_called()
    start.assert_not_called()
    assert len(db.runs(pid)) == 1 and db.branch(pid, "main") == branch
    assert (db.cards(branch["memory"]), db.done(branch["memory"])) == memory
    closed = db.run(rid)
    result = closed["result"]
    assert closed["state"] == "已結案" and result["closure"] == "items"
    assert result["rulings"] == before["result"]["rulings"]
    assert result["rounds"] == before["result"]["rounds"]
    assert not result.get("passed") and not result["rounds"][-1]["ok"]

    reopened = ResultDialog(window, db, rid)
    qtbot.addWidget(reopened)
    reopened.show()
    assert not any(b.text() == "確認結案" for b in reopened.findChildren(QPushButton))
    for text in (reopened.reader.toPlainText(), reopened.technical.toPlainText()):
        assert "已結案" in text and "逐項複核" in text
        assert "審查通過，未發現需要修正的問題" not in text
        assert "整份審查已通過" not in text

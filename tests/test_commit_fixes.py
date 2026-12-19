"""Recheck a single range finding against a pinned commit or the worktree."""

import pytest
import test_branches as branches
import test_engine as cases
from PySide6.QtWidgets import QPushButton

from tracedesk.dispute_ui import CommitFixDialog
from tracedesk.disputes import FIX, describe, unresolved
from tracedesk.engine import RANGE, Pipeline, submit_dispute
from tracedesk.files import capture
from tracedesk.panels import ResultDialog

project = cases.ctx


@pytest.fixture
def history(project):
    c = project
    c.root = branches.make(c.root.parent / "range")

    def change(value):
        branches.put(c.root, "main.py", f"def discount(price):\n    return price - {value}\n")
        return branches.commit(c.root, str(value))

    before = change(1)
    c.end = change(2)
    c.pid = c.db.add(c.root, "優惠", "main", "", capture(c.root, "main"))
    c.rid = c.db.new_run(c.pid, RANGE, "調整折扣", {"interval": [before, c.end]})
    findings = [cases.finding() | {"issue": f"折扣問題 {i}"} for i in range(2)]
    fake = cases.Fake(cases.review(), cases.review("BLOCK", findings))
    c.run = cases.task(c, RANGE, fake, rid=c.rid)
    assert c.run["state"] == "需處理"
    c.keys = list(unresolved(c.run["result"]["rounds"][-1]))
    c.fixed = change(3)
    c.tip = change(4)
    branches.put(c.root, "main.py", "def discount(price):\n    return price - 5\n")
    return c


@pytest.mark.parametrize("workspace", [False, True])
def test_selected_version_only(history, workspace):
    c = history
    target = "workspace" if workspace else c.fixed
    value = 5 if workspace else 3
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "", target)
    fake = cases.Fake(
        dict(outcome="已修正", reason="核對折扣", path="main.py", quote=f"return price - {value}")
    )
    assert Pipeline(c.db, c.rid, client=fake).execute() == "需處理"
    prompt = fake.calls[0][0]
    assert "return price - 2" in prompt and f"return price - {value}" in prompt
    assert all(f"return price - {i}" not in prompt for i in {3, 4, 5} - {value})
    run = c.db.run(c.rid)
    assert run["target"] == c.run["target"]
    result = run["result"]
    assert list(unresolved(result["rounds"][-1])) == c.keys[1:]
    (rule,) = result["rulings"]
    assert rule["outcome"] == "已修正"
    if not workspace:
        assert c.fixed in describe(rule) and c.fixed in prompt
        assert c.db.manifest(rule["reviewed_version"])["rev"] == c.fixed


def test_original_endpoint_cannot_be_submitted_as_fix(history):
    c = history
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "", c.end)
    fake = cases.Fake()
    assert Pipeline(c.db, c.rid, client=fake).execute() == "失敗"
    assert not fake.calls


def test_commit_picker_and_selected_issue(qtbot, history, monkeypatch):
    c = history
    dlg = ResultDialog(None, c.db, c.rid)
    qtbot.addWidget(dlg)
    panel = dlg.disputes
    panel.pick.setCurrentIndex(1)
    panel.note.setPlainText("核對第二項")

    def choose(dialog):
        qtbot.waitUntil(lambda: not dialog.working, timeout=15000)
        assert dialog.pick.currentData() == c.tip
        assert dialog.pick.count() == 2
        dialog.pick.setCurrentIndex(1)
        return 1

    monkeypatch.setattr(CommitFixDialog, "exec", choose)
    next(b for b in panel.findChildren(QPushButton) if b.text() == "複核已提交修正").click()
    assert dlg.dispute == (c.keys[1], FIX, "核對第二項", c.fixed)


def test_no_later_commit_disables_review(qtbot, history):
    c = history
    dialog = CommitFixDialog(None, c.db.project(c.pid), dict(branch="main", end=c.tip))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: not dialog.working, timeout=15000)
    assert not dialog.start.isEnabled() and not dialog.pick.count()


def test_other_branch_rejected_before_model_call(history):
    c = history
    branches.git(c.root, "switch", "-c", "elsewhere")
    unrelated = branches.commit(c.root, "other branch")
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "", unrelated)
    fake = cases.Fake()
    assert Pipeline(c.db, c.rid, client=fake).execute() == "失敗"
    assert not fake.calls

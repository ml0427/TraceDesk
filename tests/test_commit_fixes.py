"""Recheck a single range finding against a pinned commit or the worktree."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.dispute_ui import BatchReviewDialog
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


def test_commit_picker_and_selected_issue(qtbot, history):
    c = history
    dlg = ResultDialog(None, c.db, c.rid)
    qtbot.addWidget(dlg)
    panel = dlg.disputes
    dlg.show()
    assert not panel.targets.started
    dlg.tabs.setCurrentWidget(panel)
    targets = panel.targets
    qtbot.waitUntil(targets.pick.isEnabled, timeout=15000)
    assert targets.pick.currentIndex() == -1 and not targets.start.isEnabled()
    values = [targets.pick.itemData(i) for i in range(targets.pick.count())]
    assert "original" in values and "workspace" in values
    assert [v for v in values if v not in ("original", "workspace")] == [c.tip, c.fixed]
    panel.pick.setCurrentIndex(1)
    panel.note.setPlainText("核對第二項")
    targets.pick.setCurrentIndex(targets.pick.findData(c.fixed))
    assert c.fixed[:10] in targets.pick.currentText()
    assert c.fixed in targets.pick.toolTip() and not dlg.action
    targets.start.click()
    assert dlg.dispute == (c.keys[1], FIX, "核對第二項", c.fixed)


def test_two_range_issues_select_all_on_earlier_commit(qtbot, history, monkeypatch):
    c = history
    dlg = ResultDialog(None, c.db, c.rid)
    qtbot.addWidget(dlg)
    panel = dlg.disputes
    dlg.tabs.setCurrentWidget(panel)
    dlg.show()
    qtbot.waitUntil(panel.targets.pick.isEnabled, timeout=15000)
    assert panel.batch.isVisible() and "全選" in panel.batch.text()
    panel.targets.pick.setCurrentIndex(panel.targets.pick.findData(c.fixed))

    def choose(batch):
        batch.show()
        assert batch.items.count() == 2 and c.fixed[:10] in batch.version.text()
        batch.select_all.click()
        assert not dlg.action and batch.checked() == c.keys and batch.start.isEnabled()
        batch.start.click()
        return batch.result()

    monkeypatch.setattr(BatchReviewDialog, "exec", choose)
    panel.batch.click()
    assert dlg.action == "dispute"
    assert dlg.dispute == (c.keys, FIX, dict.fromkeys(c.keys, ""), c.fixed)


def test_no_later_commit_only_offers_original_and_workspace(qtbot, history):
    c = history
    rid = c.db.new_run(c.pid, RANGE, "核對新版", {"interval": [c.end, c.tip]})
    client = cases.Fake(cases.review("BLOCK", [cases.finding()]), cases.review())
    assert Pipeline(c.db, rid, client=client).execute() == "需處理"
    dlg = ResultDialog(None, c.db, rid)
    qtbot.addWidget(dlg)
    dlg.tabs.setCurrentWidget(dlg.disputes)
    dlg.show()
    targets = dlg.disputes.targets
    qtbot.waitUntil(targets.pick.isEnabled, timeout=15000)
    assert {targets.pick.itemData(i) for i in range(targets.pick.count())} == {
        "original",
        "workspace",
    }
    assert not targets.more.isVisible()


def test_other_branch_rejected_before_model_call(history):
    c = history
    branches.git(c.root, "switch", "-c", "elsewhere")
    unrelated = branches.commit(c.root, "other branch")
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "", unrelated)
    fake = cases.Fake()
    assert Pipeline(c.db, c.rid, client=fake).execute() == "失敗"
    assert not fake.calls

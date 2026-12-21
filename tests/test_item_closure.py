"""Task closure is independent of accepting a complete snapshot."""

from unittest.mock import Mock

import pytest
import test_engine as cases
import test_on_demand as demand
from test_branches import commit, put
from test_item_reports import store_for_review

from tracedesk.disputes import FIX, ROLES, can_close_items, unresolved
from tracedesk.engine import RANGE, REVIEW_ONLY, Pipeline, accept, submit_dispute
from tracedesk.files import Problem

project = cases.ctx
themed_app = demand.themed_app
window = demand.window
opened = demand.opened


def ready(project):
    result = store_for_review(False).run(1)["result"]
    rd = result["rounds"][0]
    rd.update(target=project.base, ok=False, review_complete=True)
    rd["checks"].append(dict(role=ROLES[1], verdict="PASS", findings=[]))
    rid = project.db.new_run(project.pid, REVIEW_ONLY, "調整折扣金額")
    project.db.update(rid, state="單項複核完成", result=result, target=project.base)
    assert can_close_items(project.db.run(rid))
    return rid


@pytest.mark.parametrize(
    "case",
    [
        "pending",
        "fix_queue",
        "fix_total",
        "missing_pins",
        "failed_test",
        "target",
        "incomplete",
        "missing_role",
        "unresolved",
        "open_ruling",
        "missing_ruling",
        "wrong_state",
        "passed",
        "ok",
    ],
)
def test_close_rechecks_saved_results_and_rejects_a_stale_dialog(project, case):
    db = project.db
    rid = ready(project)
    result = db.run(rid)["result"]
    rd = result["rounds"][0]
    if case == "failed_test":
        rd["test"]["code"] = 1
    elif case == "target":
        rd["target"] += 1
    elif case == "incomplete":
        rd["review_complete"] = False
    elif case == "missing_role":
        rd["checks"].pop()
    elif case == "unresolved":
        rd["checks"][0]["resolved"].pop()
    elif case == "open_ruling":
        result["rulings"][-1]["outcome"] = "仍有問題"
    elif case == "missing_ruling":
        result["rulings"].pop()
    elif case == "wrong_state":
        db.update(rid, state="執行中")
    elif case == "ok":
        rd["ok"] = True
    else:
        result[case] = True
    db.update(rid, result=result)
    before = db.run(rid)
    assert not can_close_items(before)
    with pytest.raises(Problem):
        db.close_items(rid)
    assert db.run(rid) == before and not db.events(rid)


def test_item_closure_preserves_original_rulings_and_does_not_publish_history(project):
    db = project.db
    rid = ready(project)
    before = db.run(rid)
    history = db.history(project.pid)
    project.file.write_text("def discount(price): return price - 5\n", encoding="utf8")
    db.close_items(rid)
    after = db.run(rid)
    assert after["state"] == "已結案"
    assert after["result"] == before["result"] | {"closure": "items"}
    assert db.history(project.pid) == history and not db.rulings(project.pid)
    assert not db.related_history(project.pid, ["cart.py"])
    with pytest.raises(Problem):
        db.close_items(rid)
    with pytest.raises(Problem):
        accept(db, rid)
    assert len(db.events(rid)) == 1


def test_closed_findings_leave_full_memory_review_available_only_on_request(
    window, opened, qtbot, monkeypatch
):
    root, _, remote = opened
    w, db, pid = window, window.db, window.pid
    db.configure(pid, {"auto_memory": True})
    put(root, "a.py", "a=2\n")
    commit(root, "change")
    w.watch(force=True)
    demand.idle(qtbot, w)
    branch = db.branch(pid, "main")
    initial = dict(
        interval=[branch["anchor"], branch["tip"]], interval_branch="main", memory_review=True
    )
    rid = db.new_run(pid, RANGE, "", initial)
    finding = cases.finding() | dict(path="a.py", line=1)
    reviewer = cases.Fake(cases.review("BLOCK", [finding]), cases.review())
    assert Pipeline(db, rid, client=reviewer).execute() == "需處理"
    put(root, "a.py", "a=3\n")
    key = next(iter(unresolved(db.run(rid)["result"]["rounds"][-1])))
    submit_dispute(db, rid, key, FIX, "", "workspace")
    reviewer = cases.Fake(dict(outcome="已修正", reason="核對金額", path="a.py", quote="a=3"))
    assert Pipeline(db, rid, client=reviewer).execute() == "單項複核完成"
    start = Mock()
    monkeypatch.setattr(w, "begin", start)
    w.start_pending_memory()
    assert w.notice.rid == rid and "確認結案" in w.notice.heading.text()
    db.close_items(rid)
    w.start_pending_memory()
    assert w.notice.rid is None and w.notice.action.text() == "審查完整範圍"
    assert db.branch(pid, "main") == branch
    start.assert_not_called()
    w.notice.action.click()
    start.assert_called_once_with(RANGE, "", initial=initial)
    remote.assert_not_called()

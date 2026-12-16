"""Selected workspace fixes share one persisted run, never one AI decision."""

import pytest
import test_engine as cases

from tracedesk.disputes import FIX, RECHECK, SKIP, unresolved
from tracedesk.engine import Pipeline, accept, submit_dispute
from tracedesk.files import Problem, Stopped
from tracedesk.single_review import FIX_RESULT
from tracedesk.store import Store

workspace = cases.ctx


def review(workspace, count):
    rid = cases.rejected(
        workspace, *(cases.finding() | {"issue": f"item_{i}"} for i in range(count))
    )
    original = workspace.db.run(rid)
    keys = list(unresolved(original["result"]["rounds"][-1]))
    assert len(keys) == count
    workspace.file.write_text("def discount(price):\n    return price - 3\n", encoding="utf8")
    return rid, keys, original


def answer(outcome="已修正"):
    return dict(outcome=outcome, reason="已核對折扣", path="main.py", quote="return price - 3")


def test_selected_items_continue_after_open_decisions_without_rechecking_others(workspace):
    db = workspace.db
    rid, keys, original = review(workspace, 4)
    selected = [keys[0], keys[2], keys[3]]
    notes = {keys[0]: "note_0", keys[2]: "note_2", keys[3]: ""}
    outcomes = ["仍有問題", "證據不足", "已修正"]
    fake = cases.Fake(*(answer(outcome) for outcome in outcomes))
    submit_dispute(db, rid, selected, FIX, notes)
    assert Pipeline(db, rid, client=fake).execute() == "需處理"
    assert len(fake.calls) == 3
    for (prompt, schema), idx in zip(fake.calls, [0, 2, 3]):
        assert schema == FIX_RESULT and "return price - 3" in prompt
        for i in range(4):
            assert (f"item_{i}" in prompt) == (i == idx)
        for i in (0, 2):
            assert (f"note_{i}" in prompt) == (i == idx)
    current = db.run(rid)
    assert current["target"] == original["target"] and len(db.runs(workspace.pid)) == 1
    result = current["result"]
    assert "pending" not in result and "passed" not in result
    rules = result["rulings"]
    assert [r["key"] for r in rules] == selected
    assert [r["outcome"] for r in rules] == outcomes
    assert all(r["note"] == notes[r["key"]] for r in rules)
    rd = result["rounds"][-1]
    assert list(unresolved(rd)) == keys[:3]
    assert (
        rd["checks"][-1]["findings"] == original["result"]["rounds"][-1]["checks"][-1]["findings"]
    )
    with pytest.raises(Problem):
        accept(db, rid)


@pytest.mark.parametrize("failure,state", [(Stopped("停止"), "已停止"), (Problem("中斷"), "失敗")])
def test_retry_resumes_at_interrupted_item_after_reopening_store(workspace, failure, state):
    db = workspace.db
    rid, keys, _ = review(workspace, 3)
    notes = {k: f"note_{i}" for i, k in enumerate(keys)}
    submit_dispute(db, rid, keys, FIX, notes)
    first = cases.Fake(answer(), failure)
    assert Pipeline(db, rid, client=first).execute() == state
    assert len(first.calls) == 2 and "item_1" in first.calls[1][0]
    partial = db.run(rid)["result"]
    assert [r["key"] for r in partial["rulings"]] == keys[:1]
    assert list(unresolved(partial["rounds"][-1])) == keys[1:]

    reopened = Store(db.folder)
    retry = cases.Fake(answer("已釐清"), answer())
    assert Pipeline(reopened, rid, client=retry).execute() == "單項複核完成"
    assert len(retry.calls) == 2
    for idx, (prompt, schema) in enumerate(retry.calls, 1):
        assert schema == FIX_RESULT and f"item_{idx}" in prompt and f"note_{idx}" in prompt
        assert "item_0" not in prompt
    result = reopened.run(rid)["result"]
    assert result["rulings"][:1] == partial["rulings"]
    assert [r["key"] for r in result["rulings"]] == keys
    assert not unresolved(result["rounds"][-1])
    assert "pending" not in result and "passed" not in result
    with pytest.raises(Problem):
        accept(reopened, rid)


def test_invalid_selection_never_queues_a_partial_batch(workspace):
    db = workspace.db
    rid, keys, original = review(workspace, 3)
    a, b, c = keys
    notes = {a: "", b: ""}
    for selected, action, values in [
        ([], FIX, {}),
        ([a], FIX, {a: ""}),
        ([a, a], FIX, {a: ""}),
        ([a, "missing"], FIX, {a: "", "missing": ""}),
        ([a, b], FIX, {a: ""}),
        ([a, b], FIX, {a: "", c: ""}),
        ([a, b], FIX, {**notes, c: ""}),
        ([a, b], FIX, {a: "", b: "x" * 6001}),
        ([a, b], RECHECK, notes),
        ([a, b], SKIP, notes),
    ]:
        with pytest.raises(Problem):
            submit_dispute(db, rid, selected, action, values)
        assert db.run(rid) == original

    result = original["result"]
    result["scope"]["kind"] = "range"
    db.update(rid, result=result)
    before = db.run(rid)
    with pytest.raises(Problem):
        submit_dispute(db, rid, [a, b], FIX, notes)
    assert db.run(rid) == before

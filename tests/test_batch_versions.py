"""One selected version per batch, one decision and one note per finding."""

import pytest
from test_branches import commit, put
from test_engine import Fake
from test_review_sources import history, ruling

from tracedesk.disputes import FIX, RECHECK, VERDICT, unresolved
from tracedesk.engine import Pipeline, accept, submit_dispute
from tracedesk.files import Problem, Stopped
from tracedesk.single_review import FIX_RESULT
from tracedesk.store import Store


def notes_for(keys):
    return {key: f"本題說明_{i}" for i, key in enumerate(keys)}


def original_answer():
    return dict(outcome="確認誤判", reason="核對原版", path="main.py", quote="return 2")


@pytest.mark.parametrize("route", ["commit", "workspace", "original"])
def test_range_batch_isolates_notes_and_reads_only_selected_version(tmp_path, route):
    c = history(tmp_path, mode="range", pair=True)
    put(c.root, "Calculator.cs", "class Calculator { int value() => 901; }")
    latest = commit(c.root, "later change")
    put(c.root, "Calculator.cs", "class Calculator { int value() => 407; }")
    original = route == "original"
    target = c.fixed if route == "commit" else route
    action = RECHECK if original else FIX
    notes = notes_for(c.keys)
    expected_head = {
        "original": c.run["result"]["scope"]["end"],
        "commit": c.fixed,
        "workspace": latest,
    }[route]
    expected_quote = {"commit": "=> 302", "workspace": "=> 407", "original": "return 2"}[route]
    approvals = []

    def approve(paths):
        approvals.append(paths)
        return {"Calculator.cs"}, {"Skip.cs"}

    submit_dispute(c.db, c.rid, c.keys, action, notes, target)
    client = Fake(*(original_answer() if original else ruling(expected_quote) for _ in c.keys))
    state = Pipeline(c.db, c.rid, client=client, choose=approve).execute()
    run = c.db.run(c.rid)
    result = run["result"]
    assert state == ("待結案" if original else "單項複核完成"), result.get("error")
    assert approvals == ([] if original else [{"Calculator.cs", "Skip.cs"}])
    assert run["target"] == c.run["target"] and result["scope"] == c.run["result"]["scope"]
    assert not unresolved(result["rounds"][-1])
    assert not result.get("pending") and not result.get("fix_queue")
    assert len(c.db.runs(c.pid)) == 1
    for i, ((prompt, schema), rule, key) in enumerate(
        zip(client.calls, result["rulings"], c.keys, strict=True)
    ):
        assert schema == (VERDICT if original else FIX_RESULT)
        assert notes[key] in prompt and notes[c.keys[1 - i]] not in prompt
        assert f"價格不符 {i}" in prompt and f"價格不符 {1 - i}" not in prompt
        assert "return 2" in prompt and expected_quote in prompt
        for text in ("=> 302", "=> 407", "=> 901", "not_visible", "dontSendThisFile"):
            assert (text in prompt) == (text == expected_quote)
        assert rule["key"] == key and rule["note"] == notes[key] and rule["action"] == action
        assert rule["review_branch"] == "main" and rule["review_head"] == expected_head
        assert rule["quote"] == expected_quote
        if original:
            assert rule["original_snapshot"] and "Calculator.value()" not in prompt
        else:
            assert rule["fix_target"] == target
            snapshot = c.db.snapshot(rule["reviewed_version"])
            assert expected_quote in snapshot.files["Calculator.cs"]
    if not original:
        assert "passed" not in result
        with pytest.raises(Problem):
            accept(c.db, c.rid)


@pytest.mark.parametrize("original", [False, True], ids=["commit", "original"])
def test_batch_retry_keeps_completed_item_and_rejects_resubmission(tmp_path, original):
    c = history(tmp_path, mode="range", pair=True)
    action, target = (RECHECK, "original") if original else (FIX, c.fixed)
    notes = notes_for(c.keys)
    submit_dispute(c.db, c.rid, c.keys, action, notes, target)
    quote = "return 2" if original else "return Calculator.value()"

    def answer():
        return (
            original_answer()
            if original
            else dict(outcome="已修正", reason="確認修正", path="main.py", quote=quote)
        )

    first = Fake(answer(), Stopped("使用者停止"))
    assert Pipeline(c.db, c.rid, client=first).execute() == "已停止"
    db = Store(c.db.folder)
    partial = db.run(c.rid)
    result = partial["result"]
    assert [rule["key"] for rule in result["rulings"]] == c.keys[:1]
    assert list(unresolved(result["rounds"][-1])) == c.keys[1:]
    assert result["pending"]["key"] == c.keys[1] and "passed" not in result
    with pytest.raises(Problem):
        submit_dispute(db, c.rid, list(reversed(c.keys)), action, notes, target)
    assert db.run(c.rid) == partial

    put(c.root, "main.py", "def price():\n    return 99999\n")
    retry = Fake(answer())
    state = Pipeline(db, c.rid, client=retry).execute()
    final = db.run(c.rid)["result"]
    assert state == ("待結案" if original else "單項複核完成"), final.get("error")
    ((prompt, _),) = retry.calls
    assert notes[c.keys[1]] in prompt and notes[c.keys[0]] not in prompt
    assert quote in prompt and "return 99999" not in prompt
    assert final["rulings"][:1] == result["rulings"]
    assert [rule["key"] for rule in final["rulings"]] == c.keys
    assert not unresolved(final["rounds"][-1])
    assert not final.get("pending") and not final.get("fix_queue")
    if not original:
        assert "passed" not in final

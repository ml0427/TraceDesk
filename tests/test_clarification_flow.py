"""User clarifications follow the finding, while source evidence stays with its version."""

import pytest
from test_branches import put
from test_engine import Fake
from test_review_sources import history

from tracedesk.disputes import FIX, RECHECK
from tracedesk.engine import Pipeline, submit_dispute


@pytest.mark.parametrize("original", [False, True], ids=["commit", "original"])
def test_clarification_survives_switch_without_other_evidence(tmp_path, original):
    c = history(tmp_path, pair=True)
    clarification = "原始需求只涵蓋舊訂單已匯入的單價，沒有匯入紀錄的訂單不在範圍內。"
    unrelated = "另一項只看退貨運費的計算。"
    workspace_quote = "return 314159"
    workspace_reason = "工作區舊裁決尚未查明單價來自何處。"
    put(c.root, "main.py", f"def price():\n    {workspace_quote}\n")

    # Both findings have the same source path. Their notes must stay separate.
    for key, note in zip(c.keys, [clarification, unrelated], strict=True):
        submit_dispute(c.db, c.rid, key, FIX, note, "workspace")
        reviewer = Fake(
            dict(
                outcome="證據不足",
                reason=workspace_reason,
                path="main.py",
                quote=workspace_quote,
            )
        )
        state = Pipeline(c.db, c.rid, client=reviewer, choose=lambda _: (set(), set())).execute()
        assert state in ("需處理", "待確認"), c.db.run(c.rid)["result"].get("error")
        previous = c.db.run(c.rid)["result"]["rulings"][-1]
        assert previous["outcome"] == "證據不足" and previous["note"] == note
        assert previous["quote"] == workspace_quote and previous["reason"] == workspace_reason

    if original:
        action, target, quote, outcome = RECHECK, "original", "return 2", "確認誤判"
    else:
        action, target, quote, outcome = FIX, c.fixed, "return Calculator.value()", "已修正"
    submit_dispute(c.db, c.rid, c.keys[0], action, "", target)
    reviewer = Fake(dict(outcome=outcome, reason="核對版本內容", path="main.py", quote=quote))
    state = Pipeline(c.db, c.rid, client=reviewer, choose=lambda _: (set(), set())).execute()
    run = c.db.run(c.rid)
    assert state == "待確認", run["result"].get("error")
    assert run["result"]["rulings"][-1]["outcome"] == outcome
    ((prompt, _),) = reviewer.calls
    assert quote in prompt
    assert workspace_quote not in prompt and workspace_reason not in prompt
    assert unrelated not in prompt
    if original:
        assert "Calculator.value()" not in prompt
    assert clarification in prompt

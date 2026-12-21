"""Recover scope from a draft without reinstating edits or treating proposals as facts."""

import pytest
import test_engine as cases
from test_conversation_summary import item, source

from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import REVIEW_ONLY, Pipeline, submit_dispute
from tracedesk.files import Snapshot
from tracedesk.requirements import compose_summary, supporting_quotes
from tracedesk.review_evidence import related_diffs, source_context

project = cases.ctx

ORIGINAL = "只調整舊訂單的折扣金額。過期的規則可以移除嗎？"
OTHER = "寄送通知以後，使用者能下載明細嗎？"


def draft():
    messages = source(
        dict(id="1", turn="a", stamp=None, text=ORIGINAL),
        dict(id="2", turn="b", stamp=None, text=OTHER),
    )
    return compose_summary(
        messages,
        [
            item("只調整舊訂單的折扣金額", text="調整折扣金額。"),
            item("寄送通知以後", text="寄送通知。"),
        ],
        manual=True,
    )


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("action, target", [(FIX, "workspace"), (RECHECK, "original")])
def test_recheck_reads_only_matching_excerpts_of_untouched_draft(project, edited, action, target):
    c = project
    c.file.write_text("def discount(price):\n    return price - 2\n", encoding="utf8")
    request, meta = draft()
    if edited:
        request = "調整折扣金額，寄送通知。"
    rid = c.db.new_run(c.pid, REVIEW_ONLY, request, {"imported": meta | {"edited": edited}})
    client = cases.Fake(cases.review("BLOCK", [cases.finding()]), cases.review())
    state = Pipeline(c.db, rid, client=client).execute()
    assert state == "需處理", c.db.run(rid)["result"].get("error")
    assert len(client.calls) == 2
    for prompt, _ in client.calls:
        assert (ORIGINAL in prompt) is not edited
        assert (OTHER in prompt) is not edited
    rd = c.db.run(rid)["result"]["rounds"][-1]
    submit_dispute(c.db, rid, next(iter(unresolved(rd))), action, "", target)
    reviewer = cases.Fake(dict(outcome="證據不足", reason="尚需核對", path="", quote=""))
    assert Pipeline(c.db, rid, client=reviewer).execute() == "待確認"
    ((prompt, _),) = reviewer.calls
    assert (ORIGINAL in prompt) is not edited
    assert OTHER not in prompt


def test_skip_short_sensitive_or_unverified_excerpts():
    _, meta = draft()
    assert supporting_quotes(meta, "折扣金額") == ""
    meta.update(edited=False, summary=dict(short=[1]), quotes=[ORIGINAL, "折扣金額 密碼=example"])
    assert supporting_quotes(meta, "折扣金額") == ""
    meta.update(summary=dict(short=[]))
    result = supporting_quotes(meta, "折扣金額")
    assert ORIGINAL in result and "example" not in result


def test_large_primary_file_leaves_space_for_related_older_source():
    files = {
        "screen.py": "# screen\n" * 5000,
        "catalog.py": "# catalog\n" * 5000,
        "ledger.py": "def original_price(order): return order.price\n",
    }
    text = source_context(
        Snapshot(files),
        list(files),
        "核對折扣金額",
        12000,
        compare=Snapshot({}),
        finding=dict(path="screen.py", line=1),
    )
    assert "original_price(order)" in text
    assert text.count("--- screen.py ---") == 1


def test_match_relevant_phrase_inside_deleted_validation():
    above = "def lookup(order):\n" + "    # lookup\n" * 20
    old = Snapshot(
        {"ledger.py": "# outdated\n" + above + '    raise ValueError("舊訂單折扣金額尚未匯入")\n'}
    )
    new = Snapshot({"ledger.py": "# changed\n" + above + "    return order.price\n"})
    text = related_diffs(old, new, ["ledger.py"], "原本的折扣金額是否會移除？")
    assert "舊訂單折扣金額尚未匯入" in text
    assert "outdated" not in text
    assert not related_diffs(old, new, ["ledger.py"], "核對寄送通知")

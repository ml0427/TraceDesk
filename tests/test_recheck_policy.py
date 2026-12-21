"""Regression coverage for original-version and post-fix adjudication."""

import pytest
import test_engine as cases

from tracedesk.brief import business_report
from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.recheck_policy import RECHECK_GUIDE
from tracedesk.reports import report

project = cases.ctx
REQUEST = "一般訂單折抵兩元，合併結帳時每筆訂單也都要折抵兩元。"
EXTRA = "同時匯入大量資料才會延遲"
EVIDENCE = "return price - 2"


def start(c):
    c.file.write_text(EVIDENCE, encoding="utf8")
    finding = cases.finding() | dict(
        issue="一般訂單可能沒有折抵。", evidence="結帳時未扣除兩元。", line=1
    )
    run = cases.task(
        c, cases.REVIEW_ONLY, cases.Fake(cases.review("BLOCK", [finding]), cases.review()), REQUEST
    )
    assert run["state"] == "需處理"
    return run["id"]


def respond(c, rid, action, answer, note=""):
    client = cases.Fake(answer)
    state = cases.respond(c, rid, action, client, note)
    assert len(client.calls) == 1 and RECHECK_GUIDE in client.calls[0][0]
    result = c.db.run(rid)["result"]
    return state, result, client.calls[0][0]


def judgment(outcome):
    return cases.ruling_reply(
        outcome=outcome, reason="已核對一般訂單的折抵。", path="main.py", quote=EVIDENCE
    )


def observation():
    return dict(condition=EXTRA, impact="結帳速度可能變慢。", path="main.py", quote=EVIDENCE)


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_extra_conditions_never_reopen_a_resolved_item(project, action):
    c = project
    rid = start(c)
    answer = judgment("已修正" if action == FIX else "確認誤判")
    answer["observations"] = [
        observation(),
        observation() | dict(path="other.py", condition="未提供的檔案"),
        observation() | dict(quote="something unrelated", condition="無法核對的引文"),
    ]
    state, result, _ = respond(c, rid, action, answer)
    assert state == ("單項複核完成" if action == FIX else "待結案")
    assert result["rulings"][-1]["observations"] == [observation()]
    assert not unresolved(result["rounds"][-1])
    for text in (report(c.db, rid), business_report(c.db, rid).text()):
        assert "額外觀察（不阻擋）" in text and EXTRA in text
        assert "無法核對的引文" not in text and "未提供的檔案" not in text


@pytest.mark.parametrize("action", [FIX, RECHECK])
@pytest.mark.parametrize(
    "fields",
    [
        {"quote": "return price - 1"},
        {"quote": ""},
        {"counterexample": ""},
        {"basis": "尚未釐清"},
        {"basis": "違反同一明文要求", "requirement": "所有訂單都要立即完成"},
    ],
)
def test_unverified_block_cannot_stand_or_silently_close(project, action, fields):
    c = project
    rid = start(c)
    answer = judgment("仍有問題" if action == FIX else "原判成立") | fields
    state, result, _ = respond(c, rid, action, answer, "所有訂單都要立即完成")
    assert state == "待確認"
    assert result["rulings"][-1]["outcome"] == "證據不足"
    assert len(unresolved(result["rounds"][-1])) == 1 and "passed" not in result


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_same_requirement_can_cover_a_different_reachable_case(project, action):
    c = project
    rid = start(c)
    answer = judgment("仍有問題" if action == FIX else "原判成立")
    answer.update(
        basis="違反同一明文要求",
        requirement="合併結帳時每筆訂單也都要折抵兩元",
        counterexample="合併兩筆訂單後只扣一次，少折抵兩元。",
        observations=[observation()],
    )
    state, result, _ = respond(c, rid, action, answer)
    assert state == "需處理" and len(unresolved(result["rounds"][-1])) == 1
    rule = result["rulings"][-1]
    assert rule["outcome"] == answer["outcome"]
    assert rule["counterexample"] in report(c.db, rid)
    assert rule["requirement"] in report(c.db, rid)
    state, result, prompt = respond(c, rid, action, judgment("證據不足"))
    assert EXTRA not in prompt and EXTRA not in report(c.db, rid)
    assert REQUEST in prompt and "一般訂單可能沒有折抵" in prompt


def test_conflicting_fix_is_not_closed_on_a_quote_alone(project):
    c = project
    rid = start(c)
    answer = judgment("已修正") | dict(counterexample="原操作仍失敗。")
    state, result, _ = respond(c, rid, FIX, answer)
    assert state == "待確認" and unresolved(result["rounds"][-1])


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_unclear_result_cannot_display_an_unverified_counterexample(project, action):
    rid = start(project)
    answer = judgment("證據不足") | dict(
        quote="invented code", counterexample="無法重現的例子", requirement="自行推論的規範"
    )
    state, result, _ = respond(project, rid, action, answer)
    assert state == "待確認"
    ruling = result["rulings"][-1]
    assert not any(ruling.get(k) for k in ("path", "quote", "counterexample", "requirement"))


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_original_failure_still_blocks_without_a_separate_requirement(project, action):
    rid = start(project)
    answer = judgment("仍有問題" if action == FIX else "原判成立")
    answer.update(requirement="另加的要求", observations=[observation()])
    state, result, _ = respond(project, rid, action, answer)
    assert state == "需處理"
    ruling = result["rulings"][-1]
    assert ruling["counterexample"] and not ruling["requirement"]
    assert ruling["observations"] == [observation()]

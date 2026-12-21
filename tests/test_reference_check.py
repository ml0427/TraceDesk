"""The initial review may request a single source lookup without rerunning any other item."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.disputes import unresolved
from tracedesk.engine import RANGE, REVIEW_ONLY
from tracedesk.files import Stopped, capture
from tracedesk.knowledge import REVIEW
from tracedesk.reference_check import REFERENCE_DECISION
from tracedesk.reports import report

project = cases.ctx
MAIN = "Rates.java"
CLIENT = "Customer.java"
BEFORE = "class Rates {\n public boolean valid(int amount) { return amount > 0; }\n}"
AFTER = "class Rates {\n public String quoteFor(int amount) { return amount > 0 ? name : null; }\n}"
CALL = "class Customer { String s = rates.quoteFor(8); }"
ORIGINAL = "class Customer { boolean ok = rates.valid(8); }"


def workspace(c, stale=False):
    for path, text in ((MAIN, BEFORE), (CLIENT, ORIGINAL), ("Skip.java", "rates.valid(PRIVATE);")):
        branches.put(c.root, path, text)
    c.pid = c.db.add(c.root, "定價", "v1", "/Skip.java", capture(c.root, patterns="/Skip.java"))
    branches.put(c.root, MAIN, AFTER)
    if not stale:
        branches.put(c.root, CLIENT, CALL)


def inquiry(**fields):
    return (
        cases.finding()
        | dict(
            path=MAIN,
            line=2,
            level="待查引用",
            issue="原本的訂價功能可能無法使用。",
            evidence="valid(int) 改成 quoteFor(int)，無法確認其他呼叫端。",
            fix="核對舊名稱。",
            action="請提供完整使用清單。",
            question="其他功能是否仍在使用舊方法？",
        )
        | fields
    )


def decision(**fields):
    return (
        dict(
            outcome="疑慮排除",
            reason="原本的客戶訂價功能已一起更新，未見漏改。",
            path=CLIENT,
            quote="rates.quoteFor(8)",
            issue="",
            action="",
            question="",
        )
        | fields
    )


@pytest.mark.parametrize("level", ["待查引用", "待確認"])
def test_only_query_can_clear_and_does_not_reappear_as_summary(project, level):
    c = project
    workspace(c)
    item = inquiry(level=level)
    initial = cases.review("UNCERTAIN", [item])
    initial["summary"] = initial["reader"]["concern"] = "請列出呼叫端清單"
    client = cases.Fake(cases.review(), initial, decision())
    run = cases.task(c, REVIEW_ONLY, client)
    assert run["state"] == "待結案" and run["result"]["calls"] == 3
    assert [s for _, s in client.calls] == [REVIEW, REVIEW, REFERENCE_DECISION]
    for prompt, _ in client.calls:
        assert "改動前 4 檔、待審查版本 4 檔" in prompt
        assert "待審查版本　0 個宣告、0 個呼叫形式" in prompt
        assert "PRIVATE" not in prompt and "Skip.java" not in prompt
        assert "rates.quoteFor(8)" in prompt
        assert len(prompt) <= 115000
    rd = run["result"]["rounds"][-1]
    assert rd["ok"] and not unresolved(rd)
    assert not rd["checks"][1]["reader"]["concern"]
    assert rd["checks"][1]["verdict"] == "PASS"
    assert rd["checks"][1]["findings"] == []
    rendered = report(c.db, run["id"])
    assert "Customer.java:1" in rendered and "呼叫端清單" not in rendered
    assert not run["result"].get("rulings")


def test_only_one_of_many_items_is_rechecked_and_others_keep_their_severity(project):
    workspace(project)
    others = [cases.finding() | dict(path=MAIN, issue=f"其他第{i}項") for i in range(12)]
    business = inquiry(level="待確認", question="這次允許免收費用嗎？", action="請確認新規則。")
    initial = cases.review("BLOCK", [*others, inquiry(), business])
    client = cases.Fake(initial, decision(), cases.review())
    run = cases.task(project, REVIEW_ONLY, client)
    assert run["state"] == "需處理" and len(client.calls) == 3
    checks = run["result"]["rounds"][-1]["checks"]
    assert checks[0]["verdict"] == "BLOCK"
    assert checks[0]["findings"] == others + [business]
    assert "其他第" not in client.calls[1][0] and "允許免收" not in client.calls[1][0]
    assert "原本的客戶訂價" not in client.calls[2][0]


def test_residual_call_in_unchanged_file_can_be_reported_but_cannot_be_silently_cleared(project):
    workspace(project, stale=True)
    original = cases.review("UNCERTAIN", [inquiry()])
    evidence = decision(
        outcome="確認問題",
        reason="原方法已移除，仍有一處舊用法。",
        quote="rates.valid(8)",
        issue="訂價仍使用舊方式，可能無法建置。",
        action="請同步調整訂價功能。",
    )
    fake = cases.Fake(original, evidence, cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "需處理"
    item = run["result"]["rounds"][-1]["checks"][0]["findings"][0]
    assert item["level"] == "阻擋" and item["path"] == MAIN
    assert "Customer.java:1" in item["evidence"]
    fake = cases.Fake(original, decision(path=MAIN, quote="quoteFor(int amount)"), cases.review())
    retry = cases.task(project, REVIEW_ONLY, fake)
    assert retry["state"] == "待確認" and "仍有呼叫" in report(project.db, retry["id"])


@pytest.mark.parametrize(
    "answer",
    [
        decision(quote="rates.different(8)"),
        decision(quote="quoteFor"),
        decision(reason=""),
        decision(path="Skip.java", quote="rates.valid(PRIVATE)"),
        decision(path=MAIN, quote="rates.quoteFor(8)"),
        decision(outcome="待確認", action="請提供使用清單。", question="還有哪些呼叫端？"),
    ],
)
def test_bad_proof_does_not_clear_or_ask_for_a_list_again(project, answer):
    workspace(project)
    fake = cases.Fake(cases.review("UNCERTAIN", [inquiry()]), answer, cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認" and len(fake.calls) == 3
    entry = run["result"]["rounds"][-1]["checks"][0]
    assert entry["verdict"] == "UNCERTAIN" and entry["findings"][0]["level"] == "待確認"
    assert "清單" not in entry["findings"][0]["action"]


def test_business_intent_is_not_a_request_to_list_callers(project):
    workspace(project)
    finding = inquiry(
        level="待確認", question="優惠是否也開放其他會員使用？", action="請確認折扣適用的會員。"
    )
    fake = cases.Fake(cases.review("UNCERTAIN", [finding]), cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認" and len(fake.calls) == 2
    assert run["result"]["rounds"][-1]["checks"][0]["findings"] == [finding]


def test_business_question_precedes_a_technical_action_and_evidence(project):
    workspace(project)
    item = inquiry(level="待確認", question="是否允許其他部門呼叫此服務？")
    fake = cases.Fake(cases.review("UNCERTAIN", [item]), cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認" and len(fake.calls) == 2
    assert run["result"]["rounds"][-1]["checks"][0]["findings"] == [item]


def test_retry_after_stop_only_executes_missing_lookup(project):
    workspace(project)
    first = cases.Fake(cases.review(), cases.review("UNCERTAIN", [inquiry()]), Stopped("停止"))
    run = cases.task(project, REVIEW_ONLY, first)
    assert run["state"] == "已停止"
    second = cases.Fake(decision())
    resumed = cases.task(project, REVIEW_ONLY, second, rid=run["id"])
    assert resumed["state"] == "待結案" and len(second.calls) == 1
    assert second.calls[0] == first.calls[-1]
    assert resumed["result"]["calls"] == 3
    assert resumed["result"]["usage"]["input_tokens"] == 1200


def test_frozen_commit_pair_does_not_consult_current_worktree(project):
    c = project
    root = branches.make(c.root.parent / "range")
    branches.put(root, MAIN, BEFORE)
    branches.put(root, CLIENT, ORIGINAL)
    start = branches.commit(root, "first")
    branches.put(root, MAIN, AFTER)
    branches.put(root, CLIENT, CALL)
    end = branches.commit(root, "last")
    c.pid = c.db.add(root, "範圍", "main", "", capture(root, "main"))
    rid = c.db.new_run(c.pid, RANGE, "", {"interval": [start, end]})
    branches.put(root, CLIENT, "rates.valid(WORKTREE);")
    fake = cases.Fake(cases.review("UNCERTAIN", [inquiry()]), decision(), cases.review())
    run = cases.task(c, RANGE, fake, rid=rid)
    assert run["state"] == "待結案"
    for prompt, _ in fake.calls:
        assert "rates.valid(8)" in prompt and "rates.quoteFor(8)" in prompt
        assert "WORKTREE" not in prompt
    assert "WORKTREE" in (root / CLIENT).read_text()


def test_deletion_with_no_remaining_usage_can_be_verified_by_base_declaration(project):
    c = project
    branches.put(c.root, MAIN, BEFORE)
    c.pid = c.db.add(c.root, "刪除", "v1", "", capture(c.root))
    branches.put(c.root, MAIN, "class Rates {}")
    item = inquiry(evidence="移除 valid(int)，是否還有人使用？")
    answer = decision(
        reason="舊的判定已移除，索引沒有殘留使用。",
        path=MAIN,
        quote="public boolean valid(int amount)",
    )
    fake = cases.Fake(cases.review("UNCERTAIN", [item]), answer, cases.review())
    run = cases.task(c, REVIEW_ONLY, fake)
    assert run["state"] == "待結案" and "改動前" in report(c.db, run["id"])


def test_same_name_but_caller_still_uses_old_arity_is_not_cleared(project):
    workspace(project, stale=True)
    branches.put(project.root, MAIN, BEFORE.replace("int amount", "int amount, int currency"))
    item = inquiry(evidence="valid(int) 多了一個參數，其他使用者是否已同步？")
    answer = decision(quote="rates.valid(8)", reason="同名方法仍在。")
    fake = cases.Fake(cases.review("UNCERTAIN", [item]), answer, cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認" and "參數數量已改變" in report(project.db, run["id"])


def test_a_business_usage_list_is_not_a_caller_lookup(project):
    workspace(project)
    finding = inquiry(
        level="待確認",
        question="折價券使用清單應包含退款嗎？",
        action="確認業務規則。",
        evidence="新需求只提到折價券兌換。",
        fix="需釐清退款。",
    )
    fake = cases.Fake(cases.review("UNCERTAIN", [finding]), cases.review())
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待確認" and len(fake.calls) == 2
    assert run["result"]["rounds"][-1]["checks"][0]["findings"] == [finding]

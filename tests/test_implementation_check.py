"""Exercise implementation follow-ups from indexed snapshots through the final report."""

from pathlib import Path

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import Stopped, capture
from tracedesk.knowledge import REVIEW
from tracedesk.reference_check import IMPLEMENTATION_DECISION
from tracedesk.reports import report

project = cases.ctx
CONTROLLER = "api/Controller.java"
FORM = "app/Forms.java"
SERVICE = "app/OrderService.java"
STORE = "app/OrderStore.java"
EXCLUDED = "Skip.java"
FIELD = "@NotBlank String number;"
SAVE = "return database.insert(order.number);"


@pytest.fixture
def indexed(project, monkeypatch):
    root = project.root
    controller = """import app.Forms.Order;
class Controller {
    private final OrderService service;
    boolean submit(@Valid Order order) {
        return service.place(order);
    }
}"""
    branches.put(root, CONTROLLER, controller.replace("service.place(order)", "false"))
    branches.put(root, FORM, f"class Forms {{ public static class Order {{ {FIELD} }} }}")
    branches.put(
        root,
        SERVICE,
        """class OrderService {
    private final OrderStore store;
    boolean place(Order order) { return store.save(order); }
}""",
    )
    branches.put(root, STORE, f"class OrderStore {{ boolean save(Order order) {{ {SAVE} }} }}")
    skip = branches.put(root, EXCLUDED, "class Order { String OMITTED_SECRET; }")
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path == skip:
            pytest.fail("read an excluded file")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    snapshot = capture(root, patterns="/" + EXCLUDED)
    assert EXCLUDED not in snapshot.files
    project.pid = project.db.add(root, "訂單", "v1", "/" + EXCLUDED, snapshot)
    branches.put(root, CONTROLLER, controller)
    return project


def initial():
    item = cases.finding() | dict(
        path=CONTROLLER,
        line=5,
        level="待查實作",
        issue="訂單編號空白時也可能寫入。",
        evidence="請查 submit() 的輸入驗證和後續寫入流程。",
        action="請提供輸入欄位的完整實作。",
        fix="檢查編號。",
    )
    return cases.review("UNCERTAIN", [item])


def decision(**fields):
    return (
        dict(
            outcome="疑慮排除",
            reason="訂單編號已有必填檢核。",
            path=FORM,
            quote=FIELD,
            issue="",
            action="",
            question="",
        )
        | fields
    )


def review(c, answer):
    client = cases.Fake(initial(), answer, cases.review())
    run = cases.task(c, REVIEW_ONLY, client, request="收到訂單後寫入資料庫")
    assert [schema for _, schema in client.calls] == [REVIEW, IMPLEMENTATION_DECISION, REVIEW]
    assert all(EXCLUDED not in p and "OMITTED_SECRET" not in p for p, _ in client.calls)
    rd = run["result"]["rounds"][-1]
    return run["state"], rd, rd["checks"][0], client.calls[1][0], report(c.db, run["id"])


def test_nested_input_validation_and_two_indirect_calls_clear_one_question(indexed):
    state, rd, check, prompt, rendered = review(indexed, decision())
    for match in (
        CONTROLLER,
        "service.place(order)",
        FORM,
        FIELD,
        SERVICE,
        "return store.save(order);",
        STORE,
        SAVE,
    ):
        assert match in prompt
    assert state == "待結案" and rd["ok"] and not unresolved(rd)
    assert check["verdict"] == "PASS" and not check["findings"] and not check["limitations"]
    assert FORM in rendered and FIELD in rendered and "請提供輸入欄位" not in rendered


def test_partial_evidence_is_a_visible_scope_limitation_and_not_a_blocker(indexed):
    reason = "查過欄位與寫入方法，無法核對執行環境的驗證設定。"
    answer = decision(outcome="查證受限", reason=reason, path="", quote="")
    state, rd, check, _, rendered = review(indexed, answer)
    assert state == "待結案" and rd["ok"] and not unresolved(rd)
    assert check["verdict"] == "PASS" and not check["findings"]
    assert len(check["limitations"]) == 1 and reason in check["limitations"][0]
    assert "查證範圍" in rendered and reason in rendered and "請提供輸入欄位" not in rendered


@pytest.mark.parametrize("quote", [FIELD, "fabricated()"])
def test_implementation_decision_can_mention_callers(indexed, quote):
    question = "是否要讓其他系統呼叫這個寫入功能？"
    answer = decision(
        outcome="業務選擇",
        quote=quote,
        question=question,
        issue="寫入功能的開放範圍待確認。",
        action="請核對呼叫端。",
    )
    state, rd, check, _, _ = review(indexed, answer)
    assert state == "待確認" and unresolved(rd)
    assert check["findings"][0]["question"] == question
    assert check["findings"][0]["reference_only"] is False
    if quote != FIELD:
        assert "證據不足" in check["findings"][0]["evidence"]
        assert quote not in check["findings"][0]["evidence"]
    assert not check["limitations"]


@pytest.mark.parametrize(
    "business,state,verdict,level",
    [(True, "待確認", "UNCERTAIN", "待確認"), (False, "需處理", "BLOCK", "阻擋")],
)
def test_verified_behavior_can_raise_a_business_question_or_a_defect(
    indexed, business, state, verdict, level
):
    answer = decision(
        outcome="業務選擇" if business else "確認問題",
        path=STORE,
        quote=SAVE,
        reason="寫入時沿用原始編號。",
        issue="同一編號前後有空白時可能重複建單。",
        action="" if business else "請在寫入前統一移除前後空白。",
        question="訂單編號前後的空白應保留嗎？" if business else "",
    )
    actual, rd, check, _, rendered = review(indexed, answer)
    assert actual == state and not rd["ok"] and unresolved(rd)
    assert check["verdict"] == verdict and not check["limitations"]
    [item] = check["findings"]
    assert item["level"] == level and item["path"] == CONTROLLER
    assert item["question"] == answer["question"] and item["issue"] == answer["issue"]
    assert SAVE in item["evidence"] and STORE in item["evidence"]
    assert (answer["question"] or answer["action"]) in rendered
    assert "請提供輸入欄位" not in rendered


@pytest.mark.parametrize("answer", [decision(quote="fabricated()"), decision(path=STORE)])
def test_wrong_or_misattributed_quote_is_not_proof_of_resolution(indexed, answer):
    state, _, check, _, rendered = review(indexed, answer)
    assert state == "待結案" and check["limitations"]
    assert "查證範圍" in rendered and answer["reason"] not in rendered
    assert "補查已排除疑慮" not in rendered


def test_unverified_defect_is_not_silently_cleared_or_promoted_to_blocker(indexed):
    answer = decision(outcome="確認問題", quote="fabricated()", issue="重複寫入", action="避免重複")
    state, rd, check, _, rendered = review(indexed, answer)
    assert state == "待確認" and unresolved(rd)
    assert check["verdict"] == "UNCERTAIN" and check["findings"][0]["level"] == "待確認"
    assert "fabricated" not in rendered


def test_stopped_follow_up_retries_only_the_pending_implementation(indexed):
    first = cases.Fake(cases.review(), initial(), Stopped("中止"))
    run = cases.task(indexed, REVIEW_ONLY, first, request="收到訂單後寫入資料庫")
    assert run["state"] == "已停止" and first.calls[-1][1] == IMPLEMENTATION_DECISION
    retry = cases.Fake(decision())
    resumed = cases.task(indexed, REVIEW_ONLY, retry, rid=run["id"])
    assert resumed["state"] == "待結案" and retry.calls == first.calls[-1:]
    assert resumed["result"]["calls"] == 3 and resumed["result"]["usage"]["input_tokens"] == 1200


@pytest.mark.parametrize("action", [RECHECK, FIX])
def test_old_source_question_can_be_rechecked_without_supplying_proof(indexed, action):
    # Recreate a stored question from an earlier version, before implementation lookups.
    first = cases.review(
        "UNCERTAIN",
        [
            initial()["findings"][0]
            | dict(level="待確認", question="訂單編號是否必填？", action="請確認是否必填。")
        ],
    )
    run = cases.task(indexed, REVIEW_ONLY, cases.Fake(first, cases.review()))
    assert run["state"] == "待確認"
    data = run["result"]
    item = data["rounds"][0]["checks"][0]["findings"][0]
    item.update(question="", action="由循跡補查收件驗證與資料流。")
    indexed.db.update(run["id"], result=data)
    fake = cases.Fake(
        dict(outcome="查證受限", reason="無法由靜態檢查確認外部設定。", path="", quote="")
    )
    assert cases.respond(indexed, run["id"], action, fake, note="") == (
        "待結案" if action == RECHECK else "單項複核完成"
    )
    [(prompt, _)] = fake.calls
    assert FIELD in prompt and SAVE in prompt and EXCLUDED not in prompt
    saved = indexed.db.run(run["id"])["result"]
    assert saved["rulings"][-1]["outcome"] == "查證受限"
    assert not unresolved(saved["rounds"][-1])


@pytest.mark.parametrize("blocking", [True, False])
def test_limited_scope_cannot_dismiss_a_defect_or_business_decision(indexed, blocking):
    item = initial()["findings"][0] | dict(
        level="阻擋" if blocking else "待確認", question="" if blocking else "是否允許無編號訂單？"
    )
    run = cases.task(
        indexed, REVIEW_ONLY, cases.Fake(cases.review("BLOCK", [item]), cases.review())
    )
    fake = cases.Fake(dict(outcome="查證受限", reason="執行環境不明。", path="", quote=""))
    cases.respond(indexed, run["id"], RECHECK, fake, note="")
    assert unresolved(indexed.db.run(run["id"])["result"]["rounds"][-1])

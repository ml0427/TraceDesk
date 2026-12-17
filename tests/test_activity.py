"""Execution history uses facts available during the run, including failed/retried lookups."""

from concurrent.futures import ThreadPoolExecutor

import test_engine as cases
import test_reference_check as refs

from tracedesk.activity import batch_result, concern, lookup_focus, question
from tracedesk.bridge import Control
from tracedesk.disputes import RECHECK, unresolved
from tracedesk.engine import REVIEW_ONLY, Pipeline
from tracedesk.files import Stopped

project = cases.ctx


def test_progress_precedes_model_and_keeps_the_same_goal_across_lookups(project):
    refs.workspace(project)
    rid = project.db.new_run(project.pid, REVIEW_ONLY, "")
    emitted = []

    def respond(stage, answer):
        def result():
            assert emitted[-1] == ("waiting", True)
            current = next(e for kind, e in reversed(emitted) if kind == "activity")
            assert current["stage"] == stage and not current["outcome"]
            return answer

        return result

    model = cases.Fake(
        respond("初審", cases.review("UNCERTAIN", [refs.inquiry()])),
        respond(
            "補查引用",
            refs.decision(
                outcome="待確認",
                reason="需核對輸入驗證。",
                action="核對實作",
                question="核對實作是否處理空值？",
            ),
        ),
        respond(
            "補查實作", refs.decision(outcome="疑慮排除", path=refs.MAIN, quote="return amount > 0")
        ),
        respond("初審", cases.review()),
    )
    state = Pipeline(
        project.db, rid, emit=lambda k, m: emitted.append((k, m)), client=model
    ).execute()
    assert state == "待結案"
    assert [e for k, e in emitted if k == "waiting"] == [True, False] * 4
    [comparison] = [e for k, e in emitted if k == "comparison"]
    assert comparison["changes"] == 2 and comparison["before"] == comparison["after"] == 4
    timeline = project.db.run(rid)["result"]["activity"]
    assert timeline == [e for k, e in emitted if k == "activity"]
    assert refs.MAIN in next(e["focus"] for e in timeline if e["stage"] == "初審")
    lookups = [e for e in timeline if e["stage"].startswith("補查")]
    assert len({e["goal"] for e in lookups}) == len({e["title"] for e in lookups}) == 1
    assert all(e["part"] == e["total"] == 1 and e["stamp"] for e in lookups)
    assert all(e["path"] == refs.MAIN and e["line"] == 2 and not e["key"] for e in lookups)
    assert lookups[0]["title"].endswith("？") and "訂價" in lookups[0]["title"]
    assert "quoteFor" in lookups[0]["detail"] and "原本的客戶訂價" not in str(lookups[0])
    assert refs.inquiry()["question"] in lookups[0]["focus"]
    assert "核對實作是否處理空值" in lookups[2]["focus"]
    assert [e["outcome"] for e in lookups] == ["", "待確認", "", "已排除"]
    assert "呼叫形式" in lookups[1]["scope"] and "4 檔" in lookups[1]["scope"]
    assert "return amount" in lookups[-1]["result"] and "節錄" in lookups[-1]["scope"]
    assert "候選檔案" in lookups[-1]["scope"] and "第 2 行" in lookups[-1]["scope"]
    assert "Skip.java" not in str(timeline) and "PRIVATE" not in str(timeline)


def test_fallback_preserves_long_concerns_and_avoids_requests_for_source_code():
    item = refs.inquiry(issue="很長的描述" * 30 + "勿忽略這個條件。")
    assert question(item) == item["question"] and item["issue"] in concern(item)
    item["question"] = "請提供呼叫端清單。"
    assert item["issue"] in question(item)
    assert "請提供" not in lookup_focus(item) and "quoteFor" in lookup_focus(item)


def test_batch_status_matches_first_visible_issue_without_changing_the_original_review():
    check = cases.review(
        "BLOCK",
        [
            refs.inquiry(level="待確認", issue="規則待確認"),
            refs.inquiry(level="阻擋", issue="清單空白"),
        ],
    )
    check["summary"] = "補查已排除疑慮　別的問題已釐清"
    assert batch_result(check) == "1 則需修正，1 則待確認 · 清單空白"
    check["verdict"] = "UNCERTAIN"
    check["findings"].pop()
    assert batch_result(check) == "1 則待確認 · 規則待確認"
    assert check["summary"] == "補查已排除疑慮　別的問題已釐清"


def test_filtered_position_recheck_and_unverifiable_quote(project):
    refs.workspace(project)
    model = cases.Fake(
        cases.review("UNCERTAIN", [refs.inquiry(), refs.inquiry()]),
        refs.decision(),
        refs.decision(quote="invented()"),
        cases.review(),
    )
    run = cases.task(project, REVIEW_ONLY, model)
    [key] = unresolved(run["result"]["rounds"][-1])
    ended = [e for e in run["result"]["activity"] if e["stage"] == "補查引用" and e["outcome"]]
    assert [e["key"] for e in ended] == ["", key]
    assert ended[0]["goal"] != ended[1]["goal"]
    assert ended[1]["outcome"] == "待確認" and "invented" not in str(ended[1])
    recheck = cases.Fake(dict(outcome="證據不足", reason="仍無法確認。", path="", quote=""))
    cases.respond(project, run["id"], RECHECK, recheck)
    result = project.db.run(run["id"])["result"]
    decision = result["activity"][-1]
    assert decision["key"] == key and decision["title"] == ended[1]["title"]
    assert decision["outcome"] == "證據不足"
    assert "原審查快照節錄" in decision["scope"] and refs.MAIN in decision["scope"]
    assert decision["attempt"] == ended[1]["attempt"] and decision["goal"] != ended[1]["goal"]


def test_retry_preserves_the_unfinished_lookup_and_skips_waiting_for_cached_checks(project):
    refs.workspace(project)
    item = refs.inquiry(level="待查實作")
    first = cases.Fake(cases.review(), cases.review("UNCERTAIN", [item]), Stopped("停止"))
    run = cases.task(project, REVIEW_ONLY, first)
    history = run["result"]["activity"]
    assert run["state"] == "已停止" and history[-1]["stage"] == "補查實作"
    assert not history[-1]["outcome"]
    events = []
    model = cases.Fake(refs.decision(outcome="查證受限", reason="只看得到節錄。"))
    rid = run["id"]
    state = Pipeline(
        project.db, rid, emit=lambda k, m: events.append((k, m)), client=model
    ).execute()
    assert state == "待結案"
    assert [e for k, e in events if k == "waiting"] == [True, False]
    result = project.db.run(rid)["result"]
    timeline = result["activity"]
    assert timeline[: len(history)] == history
    retry = [e for e in timeline if e["stage"] == "補查實作"][-1]
    assert retry["attempt"] == result["rounds"][-1]["attempt"] == history[-1]["attempt"] + 1
    assert retry["goal"] != history[-1]["goal"]
    assert retry["outcome"] == "查證受限" and retry["result"] == "只看得到節錄。"
    batch = [e for e in timeline if e["stage"] == "初審"][-1]
    assert batch["outcome"] == "通過" and "查證受限" in batch["result"]


def test_pause_request_is_distinct_from_an_actual_pause():
    control = Control()
    control.pause.set()
    assert not control.paused.is_set()
    with ThreadPoolExecutor() as executor:
        pending = executor.submit(control.boundary)
        try:
            assert control.paused.wait(3)
        finally:
            control.pause.clear()
        pending.result(timeout=3)
    assert not control.paused.is_set()

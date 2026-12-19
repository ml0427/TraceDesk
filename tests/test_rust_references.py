"""Exercise the same visibility change across initial, original and fix reviews."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.declarations import code_only, declarations
from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import RANGE, REVIEW_ONLY, Pipeline, submit_dispute
from tracedesk.files import Snapshot, capture
from tracedesk.reference_check import REFERENCE_DECISION
from tracedesk.references import (
    CALL,
    DECLARATION,
    METHOD_REFERENCE,
    TEXT,
    ReferenceSearch,
    changed_names,
    finding_names,
)

project = cases.ctx
MAIN = "items.rs"
BEFORE = """pub async fn get_items() {
    query_items(pool, page, size, None).await;
}
pub(super) async fn query_items(
    pool: &Pool, page: i64, size: i64, ids: Option<Vec<i64>>,
) {}
"""
AFTER = """pub async fn get_items() {
    query_items(pool, page, size, filter).await;
}
struct TagFilter {}

async fn query_items(
    pool: &Pool, page: i64, size: i64, filter: TagFilter,
) {}
#[cfg(test)]
mod query_tests {
    async fn sample() { query_items(pool, 0, 1, TagFilter {}).await; }
}
"""
ISSUE = cases.finding() | dict(
    path=MAIN,
    line=5,
    issue="查詢功能的使用範圍縮小，其他地方是否沿用舊介面？",
    evidence="query_items由 pub(super) 改為私有函式，第四個參數改為 TagFilter。get_items 已同步調整。",
    fix="請確認其他呼叫點。",
)
GAP = dict(
    outcome="證據不足",
    reason="沒有列出 query_items 的引用統計，無法確認呼叫端。",
    path="",
    quote="",
)


def test_rust_visibility_lifetimes_and_non_code():
    source = """/* outer /* fn masked() {} */ fn still_hidden() {} */
pub(in crate::data) async unsafe fn query_items<'a, T: Fn(&'a str) -> bool>(
    arg: &'a T, buf: [u8; 4],
) -> &'a str where T: Sync {
    let x = r###" " } fn pretend() { query_items(); } "###;
    let c = '}';
    // query_items()
    module::query_items::<T>(arg, buf);
    let cb = module::query_items;
    "ok"
}
trait Reader { fn read(&self); }
"""
    masked = code_only(MAIN, source)
    assert len(masked) == len(source) and masked.count("\n") == source.count("\n")
    first, second = declarations(MAIN, source)
    assert first.name == "query_items" and second.name == "read"
    assert source[first.start : first.end].endswith('"ok"\n}')
    old = Snapshot({MAIN: source})
    new = Snapshot({MAIN: source.replace("pub(in crate::data) ", "")})
    assert changed_names(old, new, [MAIN]) == ["query_items"]
    search = ReferenceSearch.collect(old, new, ["query_items"])
    assert search.results[1]["query_items"].counts == {
        DECLARATION: 1,
        CALL: 1,
        METHOD_REFERENCE: 1,
        TEXT: 2,
    }


def test_explicit_name_before_neighbouring_struct_and_visibility():
    a, b = Snapshot({MAIN: BEFORE}), Snapshot({MAIN: AFTER})
    assert finding_names(a, b, ISSUE) == ["query_items", "get_items"]
    text = ReferenceSearch.collect(a, b, ["query_items"]).render()
    assert "待審查版本　1 個宣告、2 個呼叫形式" in text
    assert "ids: Option<Vec<i64>>" in text and "filter: TagFilter" in text
    assert "query_items(pool, 0, 1" in text


def folder(c):
    branches.put(c.root, MAIN, BEFORE)
    branches.put(c.root, "client.rs", "fn idle() {}")
    branches.put(c.root, "excluded.rs", "fn private() { query_items(hidden); }")
    c.pid = c.db.add(c.root, "查詢", "v1", "/excluded.rs", capture(c.root, patterns="/excluded.rs"))
    branches.put(c.root, MAIN, AFTER)


def test_initial_reference_followup(project):
    folder(project)
    lookup = ISSUE | dict(level="待查引用")
    answer = dict(
        outcome="疑慮排除",
        reason="呼叫已更新",
        path=MAIN,
        quote="query_items(pool, page, size, filter)",
        issue="",
        action="",
        question="",
    )
    fake = cases.Fake(cases.review(), cases.review("UNCERTAIN", [lookup]), answer)
    run = cases.task(project, REVIEW_ONLY, fake)
    assert run["state"] == "待結案"
    assert fake.calls[-1][1] == REFERENCE_DECISION
    for prompt, _ in fake.calls:
        assert "query_items" in prompt and "1 個宣告、2 個呼叫形式" in prompt
        assert "pub  命中" not in prompt and "query_items(hidden)" not in prompt


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_reference_gap_gets_one_followup_only(project, action):
    folder(project)
    initial = cases.Fake(cases.review(), cases.review("BLOCK", [ISSUE]))
    rid = cases.task(project, REVIEW_ONLY, initial)["id"]
    if action == FIX:
        branches.put(project.root, "client.rs", "fn client() { query_items(new_caller); }")
        branches.put(project.root, "unapproved.rs", "fn client() { query_items(unapproved); }")
    fake = cases.Fake(GAP.copy(), GAP.copy())
    assert cases.respond(project, rid, action, fake, "") == "待確認"
    assert len(fake.calls) == 2
    for prompt, _ in fake.calls:
        assert "query_items  命中" in prompt and "query_items(hidden)" not in prompt
        assert "query_items(unapproved)" not in prompt
        assert ("query_items(new_caller)" in prompt) == (action == FIX)
    assert "上次待查原因" in fake.calls[1][0]
    result = project.db.run(rid)["result"]
    assert len(result["rulings"]) == 1 and unresolved(result["rounds"][-1])


@pytest.mark.parametrize("action", [FIX, RECHECK])
def test_extra_lookup_finds_named_helper_and_records_only_verified_decision(project, action):
    folder(project)
    branches.put(project.root, MAIN, AFTER + "fn check_scope() -> bool { true }\n")
    first = cases.Fake(cases.review(), cases.review("BLOCK", [ISSUE]))
    rid = cases.task(project, REVIEW_ONLY, first)["id"]
    missing = GAP | {"reason": "還缺少 check_scope 的引用統計。"}
    answer = dict(
        outcome="已釐清" if action == FIX else "確認誤判",
        reason="已核對原文",
        path=MAIN,
        quote="fn check_scope() -> bool { true }",
    )
    fake = cases.Fake(missing, answer)
    cases.respond(project, rid, action, fake, "")
    assert len(fake.calls) == 2
    assert "check_scope  命中" not in fake.calls[0][0]
    assert "check_scope  命中" in fake.calls[1][0]
    result = project.db.run(rid)["result"]
    assert [r["outcome"] for r in result["rulings"]] == [answer["outcome"]]
    assert not unresolved(result["rounds"][-1])


def test_workspace_new_caller_during_review_invalidates_result(project):
    folder(project)
    initial = cases.Fake(cases.review(), cases.review("BLOCK", [ISSUE]))
    rid = cases.task(project, REVIEW_ONLY, initial)["id"]

    def edit():
        branches.put(project.root, "client.rs", "fn changed() { query_items(stale_args); }")
        return dict(outcome="已修正", reason="已核對", path=MAIN, quote="async fn query_items(")

    assert cases.respond(project, rid, FIX, cases.Fake(edit), "") == "失敗"
    assert not project.db.run(rid)["result"].get("rulings")


def test_commit_only_caller_change_uses_whole_approved_index(project):
    c = project
    root = branches.make(c.root.parent / "commit")
    branches.put(root, MAIN, BEFORE)
    branches.put(root, "client.rs", "fn idle() {}")
    branches.put(root, "excluded.rs", "fn private() { query_items(hidden); }")
    start = branches.commit(root, "old")
    branches.put(root, MAIN, AFTER)
    end = branches.commit(root, "review")
    c.pid = c.db.add(root, "查詢", "main", "/excluded.rs", capture(root, "main", "/excluded.rs"))
    rid = c.db.new_run(c.pid, RANGE, "調整查詢", {"interval": [start, end]})
    fake = cases.Fake(cases.review(), cases.review("BLOCK", [ISSUE]))
    run = cases.task(c, RANGE, fake, rid=rid)
    (key,) = unresolved(run["result"]["rounds"][-1])
    branches.put(root, "client.rs", "fn caller() { query_items(stale_args); }")
    branches.put(root, "outside.rs", "fn outside() { query_items(unapproved); }")
    fix = branches.commit(root, "new caller")
    branches.put(root, "client.rs", "fn caller() { query_items(uncommitted); }")
    submit_dispute(c.db, rid, key, FIX, "", fix)
    answer = dict(
        outcome="仍有問題", reason="存在舊呼叫", path="client.rs", quote="query_items(stale_args)"
    )
    fake = cases.Fake(answer)
    assert Pipeline(c.db, rid, client=fake).execute() == "需處理"
    [(prompt, _)] = fake.calls
    assert (
        "所選提交核准索引 2 檔" in prompt and "所選提交核准索引　1 個宣告、3 個呼叫形式" in prompt
    )
    assert "query_items(stale_args)" in prompt
    assert all(f"query_items({s})" not in prompt for s in ("uncommitted", "unapproved", "hidden"))
    assert c.db.run(rid)["target"] == run["target"]

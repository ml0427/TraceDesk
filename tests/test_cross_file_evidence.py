"""Recheck references across language boundaries, including older review snapshots."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import Snapshot, capture
from tracedesk.reference_check import REFERENCE_DECISION, _proof, source_lookup
from tracedesk.references import COMMAND, TEXT, ReferenceSearch, finding_names, search_hints
from tracedesk.reports import report
from tracedesk.review_evidence import related_diffs, source_context

project = cases.ctx
ROUTER = "server/__init__.py"
SERVICE = "server/pricing.py"
CLIENT = "web/bridge.ts"
USE = "return ipc.invoke<number>('price_order', id);"
QUESTION = cases.finding() | dict(
    path=ROUTER,
    line=1,
    level="待查引用",
    issue="訂價入口是否還在？",
    evidence="請查核其他檔案內 price_order 的命令字串。",
    fix="核對前端封裝與後端註冊。",
    action="",
    question="",
)
LIMIT = dict(outcome="查證受限", reason="只有執行時才知道的外部設定。", path="", quote="")


def review(project, stale=False, *, source="return cachedTotal;", finding=QUESTION, **changes):
    root = project.root
    branches.put(root, ROUTER, "from . import pricing\n")
    branches.put(root, SERVICE, "def price_order(order):\n    return order.total\n")
    branches.put(root, CLIENT, USE)
    branches.put(root, "hidden.ts", "invoke('price_order', excluded)")
    project.pid = project.db.add(
        root, "測試", "v1", "/hidden.ts", capture(root, patterns="/hidden.ts")
    )
    branches.put(root, ROUTER, "# local pricing removed\n")
    (root / SERVICE).unlink()
    if not stale:
        branches.put(root, CLIENT, source)
    answer = (
        dict(
            outcome="疑慮排除",
            path=SERVICE,
            quote="def price_order(order):",
            reason="新版本已移除服務與入口。",
            issue="",
            action="",
            question="",
        )
        | changes
    )
    client = cases.Fake(cases.review("UNCERTAIN", [finding]), answer, cases.review())
    run = cases.task(project, REVIEW_ONLY, client)
    prompt, schema = client.calls[1]
    assert schema == REFERENCE_DECISION
    assert USE in prompt and "excluded" not in prompt
    assert "price_order" in prompt and "1 個命令或事件字串形式" in prompt
    return run


def test_export_and_foreign_command_removed_together(project):
    assert review(project)["state"] == "待結案"


@pytest.mark.parametrize(
    "source,state",
    [
        ("invoke('price_order' + '_preview')", "待結案"),
        ("invoke('price_order' + suffix)", "待確認"),
        ("invoke('price_order' + '')", "待確認"),
        ("invoke('price_order' + '_preview'); invoke('price_order')", "待確認"),
        ("invoke('price_order' + '_preview'); invoke('price_order' + suffix)", "待確認"),
    ],
)
def test_only_proven_distinct_literal_prefixes_can_retire_a_deleted_command(project, source, state):
    run = review(project, source=source)
    assert run["state"] == state


@pytest.mark.parametrize(
    "source,state",
    [
        ("invoke('price_order' + '_preview')", "待確認"),
        ("invoke('price_order_preview')", "待確認"),
        ("invoke('price_order')", "需處理"),
    ],
)
def test_transport_name_cannot_substitute_for_command_evidence(project, source, state):
    run = review(
        project,
        source=source,
        finding=QUESTION | dict(evidence="請搜尋 invoke('price_order')。"),
        outcome="確認問題",
        path=CLIENT,
        quote=source,
        reason="後端已移除。",
        issue="前端仍在使用舊服務。",
        action="調整前端。",
    )
    assert run["state"] == state


def test_surviving_dispatch_cannot_be_dismissed_by_a_deleted_declaration(project):
    run = review(project, stale=True)
    assert run["state"] == "待確認"
    assert cases.respond(project, run["id"], RECHECK, cases.Fake(LIMIT)) == "待確認"
    assert unresolved(project.db.run(run["id"])["result"]["rounds"][-1])


def test_concrete_ipc_failure_requires_a_real_caller_quote(project):
    run = review(
        project,
        stale=True,
        outcome="確認問題",
        path=CLIENT,
        quote=USE,
        reason="服務已移除，仍會送出命令。",
        issue="無法取得金額。",
        action="移除舊入口。",
    )
    assert run["state"] == "需處理"
    assert not source_lookup(next(iter(unresolved(run["result"]["rounds"][0]).values()))[1])


@pytest.mark.parametrize("action", [RECHECK, FIX])
def test_lookup_survives_a_followup_without_repeating_the_name(project, action):
    run = review(project, outcome="待確認", reason="還有外部設定待查。", path="", quote="")
    assert run["state"] == "待確認"
    assert QUESTION["evidence"] in report(project.db, run["id"])
    fake = cases.Fake(LIMIT)
    cases.respond(project, run["id"], action, fake, note="")
    [(prompt, _)] = fake.calls
    assert "price_order  命中 0 個檔案" in prompt and "excluded" not in prompt
    result = project.db.run(run["id"])["result"]
    assert result["rulings"][-1]["outcome"] == "查證受限"
    assert not unresolved(result["rounds"][-1])


def test_user_decision_and_unverified_defect_remain_open(project):
    run = review(
        project,
        outcome="待確認",
        reason="是否保留外部報價？",
        question="是否保留外部報價？",
        path="",
        quote="",
    )
    assert cases.respond(project, run["id"], RECHECK, cases.Fake(LIMIT)) == "待確認"
    assert not source_lookup(QUESTION | {"level": "阻擋", "reference_only": True})


@pytest.mark.parametrize("action", [RECHECK, FIX])
@pytest.mark.parametrize(
    "question,followup",
    [
        ("是否允許其他部門呼叫此服務？", ""),
        ("哪些角色可以呼叫報價功能？", "請提供完整使用清單。"),
        ("列出呼叫端後，是否應開放其他通路？", "請補查程式碼。"),
        ("核對實作是否處理空值，是否應允許其他部門呼叫？", "核對實作"),
        ("Should callers outside this team have access?", ""),
    ],
)
def test_business_decision_survives_limited_review(project, action, question, followup):
    run = review(
        project,
        outcome="待確認",
        reason="目前只開放財務部門。",
        question=question,
        action=followup,
        path="",
        quote="",
    )
    assert run["state"] == "待確認"
    item = next(iter(unresolved(run["result"]["rounds"][-1]).values()))[1]
    assert item["question"] == question and item["reference_only"] is False
    assert not source_lookup(item | {"reference_only": True})
    cases.respond(project, run["id"], action, cases.Fake(LIMIT), note="")
    saved = project.db.run(run["id"])["result"]
    assert saved["rulings"][-1]["outcome"] == "證據不足"
    assert unresolved(saved["rounds"][-1])


def test_only_a_caller_list_can_be_treated_as_a_lookup(project):
    run = review(
        project,
        outcome="待確認",
        reason="索引範圍有限。",
        question="還有哪些呼叫端？",
        action="請提供完整使用清單。",
        path="",
        quote="",
    )
    item = next(iter(unresolved(run["result"]["rounds"][-1]).values()))[1]
    assert not item["question"] and source_lookup(item)
    assert cases.respond(project, run["id"], RECHECK, cases.Fake(LIMIT)) == "待結案"


def test_missing_reason_does_not_erase_a_decision(project):
    question = "是否授權其他組織呼叫報價服務？"
    run = review(
        project,
        outcome="待確認",
        reason="",
        question=question,
        action="請提供完整使用清單。",
        path="",
        quote="",
    )
    item = next(iter(unresolved(run["result"]["rounds"][-1]).values()))[1]
    assert item["question"] == question and item["reference_only"] is False
    assert "證據不足" in item["evidence"] and "清單" not in item["action"]


def test_legacy_no_target_diagnostic_does_not_reclassify_other_findings():
    legacy = QUESTION | dict(
        level="待確認",
        evidence="無法在問題位置辨識要查的識別字。",
        fix="索引內的靜態證據不足以確定影響，未據此要求修改。",
        action="目前尚未確認實際影響，未要求修改程式。",
    )
    assert source_lookup(legacy)
    for fields in (
        dict(evidence="實際已發生資料遺失。"),
        dict(level="阻擋"),
        dict(question="是否允許此行為？"),
        dict(path=""),
    ):
        assert not source_lookup(legacy | fields)


def test_named_channel_in_another_language_is_not_a_comment_or_example():
    old = Snapshot({ROUTER: "from . import pricing"})
    new = Snapshot(
        {
            ROUTER: "",
            CLIENT: """// invoke('invoice:print')
const title = 'invoice:print';
bridge.send("invoice:print", order);
bridge.send('invoice:print-old', order);""",
        }
    )
    names = finding_names(old, new, QUESTION, "補查 'invoice:print' 跟 sendInvoice")
    assert {"invoice:print", "price_order", "sendInvoice"} <= set(names)
    results = ReferenceSearch.collect(old, new, names).results[1]
    assert results["invoice:print"].counts == {COMMAND: 1, TEXT: 2}


@pytest.mark.parametrize(
    "source,name",
    [
        ("invoke('price_order' + '_preview')", "price_order"),
        ("bridge.send('invoice:print' /* mode */ + suffix, id)", "invoice:print"),
        ("emit(\x60order-created\x60.trim(), event)", "order-created"),
        ("dispatch('order_created' || fallback)", "order_created"),
        ("request('order' 'status')", "order"),
        ("request('order' 'status')", "status"),
        ("invoke('order_created' as string)", "order_created"),
        ("invoke('price_order'", "price_order"),
    ],
)
def test_expression_fragment_never_proves_a_dispatch(source, name):
    old = Snapshot({SERVICE: "def price_order(order): return order"})
    new = Snapshot({CLIENT: source})
    search = ReferenceSearch.collect(old, new, [name])
    excerpts = {}
    search.render(excerpts=excerpts)
    assert search.results[1][name].counts == {TEXT: 1}
    assert not _proof(search, excerpts, CLIENT, source, "確認問題")


def test_quote_must_match_the_dispatch_on_a_line_with_two_calls():
    static = "invoke('price_order', order)"
    dynamic = "invoke('price_order' + suffix)"
    new = Snapshot({CLIENT: static + "; " + dynamic})
    search = ReferenceSearch.collect(Snapshot(), new, ["price_order"])
    excerpts = {}
    search.render(excerpts=excerpts)
    assert search.results[1]["price_order"].counts == {COMMAND: 1, TEXT: 1}
    assert not _proof(search, excerpts, CLIENT, dynamic, "確認問題")
    assert _proof(search, excerpts, CLIENT, static, "確認問題")


@pytest.mark.parametrize(
    "source",
    [
        "emit(\x60order-created\x60)",
        "bridge.send('order-created' /* event */, id)",
        'ipc.invoke<Result>( /* event */ "order-created", id)',
    ],
)
def test_static_channel_with_trivia_remains_verifiable(source):
    search = ReferenceSearch.collect(Snapshot(), Snapshot({CLIENT: source}), ["order-created"])
    excerpts = {}
    search.render(excerpts=excerpts)
    assert search.results[1]["order-created"].counts == {COMMAND: 1}
    assert _proof(search, excerpts, CLIENT, source, "確認問題")


def test_escaped_channel_and_path_hints_share_punctuation_decoding():
    query = "請核對 \\\x60order-created\\\x60、&#96;item\\_changed&#96;，web\\bridge\\.ts:702"
    assert {"order-created", "item_changed"} <= set(search_hints(query))
    source = "unrelated();\n" * 701 + "emit('order-created')\n" + "unrelated();\n" * 400
    snap = Snapshot({CLIENT: source})
    assert "web/bridge.ts:702" in source_context(snap, [CLIENT], query, 1600)
    names = finding_names(Snapshot(), snap, QUESTION, query)
    assert (
        ReferenceSearch.collect(Snapshot(), snap, names).results[1]["order-created"].counts[COMMAND]
        == 1
    )
    assert "web/bridge" not in search_hints("'web\\bridge'")


@pytest.mark.parametrize(
    "citation",
    [
        "UI/Menu.ts:702-703",
        "Menu.ts#L702-L703",
        r"Menu\.ts 第 702–703 行",
        "Menu.ts 第 702、703 行",
    ],
)
def test_line_references_beat_a_long_unrelated_file(citation):
    long = "unrelated();\n" * 2000
    snap = Snapshot(
        {"long.ts": long, "UI/Menu.ts": ("line();\n" * 701) + "selected();\nnext();\n" + long}
    )
    text = source_context(snap, list(snap.files), citation, 2400)
    assert "selected();\nnext();" in text and len(text) <= 2400


def test_matching_removed_ui_text_beats_import_and_wrong_path():
    path = "web/Dialog.vue"
    body = "unchanged\n" * 500
    old = Snapshot(
        {path: "import HelpPanel from './HelpPanel.vue'\n" + body + "<button>線上說明</button>\n"}
    )
    new = Snapshot({path: body, "other/Dialog.vue": "wrong\n" * 800})
    query = "HelpPanel.vue 的「線上說明」在 web/Dialog.vue:250"
    old.files["first.vue"] = "const title = HelpPanel;\n" * 100
    excerpt = related_diffs(old, new, ["first.vue", path], query, limit=700)
    assert len(excerpt) <= 700
    assert "-<button>線上說明</button>" in excerpt
    text = source_context(new, list(new.files), query, 1000)
    assert "web/Dialog.vue:250" in text and "other/Dialog.vue:250" not in text

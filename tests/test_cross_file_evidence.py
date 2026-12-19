"""Recheck references across language boundaries, including older review snapshots."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import Snapshot, capture
from tracedesk.reference_check import REFERENCE_DECISION, source_lookup
from tracedesk.references import COMMAND, TEXT, ReferenceSearch, finding_names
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


def review(project, stale=False, **changes):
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
        branches.put(root, CLIENT, "return cachedTotal;")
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
    client = cases.Fake(cases.review("UNCERTAIN", [QUESTION]), answer, cases.review())
    run = cases.task(project, REVIEW_ONLY, client)
    prompt, schema = client.calls[1]
    assert schema == REFERENCE_DECISION
    assert USE in prompt and "excluded" not in prompt
    assert "price_order" in prompt and "1 個命令或事件字串形式" in prompt
    return run


def test_export_and_foreign_command_removed_together(project):
    assert review(project)["state"] == "待結案"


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

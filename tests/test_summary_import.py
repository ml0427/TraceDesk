"""Exercise real MCP receipts, source selection, persistence and prompts with synthetic data."""

import pytest

from tracedesk.bridge import Codex
from tracedesk.engine import REVIEW_ONLY, Pipeline
from tracedesk.files import Problem, capture
from tracedesk.handoff import reply
from tracedesk.reports import report
from tracedesk.requirements import (
    MAX_ITEMS,
    MAX_QUOTE,
    MAX_TEXT,
    MAX_TOTAL,
    SUMMARY_SCHEMA,
    compose_summary,
    validate_summary,
)
from tracedesk.rereview import prepare
from tracedesk.store import Store
from tracedesk.threads import MAX_IMPORT

THREAD = "87654321-1234-4567-8042-123456789abc"


def entry(section="原始需求", text="新增清單匯出", quote="請幫我匯出清單"):
    return dict(section=section, text=text, quote=quote)


def test_handoff_requests_a_short_direction_but_keeps_the_legacy_contract():
    assert (
        "一到三句" in SUMMARY_SCHEMA["description"] and "修改方向" in SUMMARY_SCHEMA["description"]
    )
    assert SUMMARY_SCHEMA["maxItems"] == MAX_ITEMS == 16
    props = SUMMARY_SCHEMA["items"]["properties"]
    assert "逐字引用" in props["quote"]["description"]
    legacy = [entry("已取消", "先前打算寄信", "先不寄信"), entry("待確認", "是否保留副本", "")]
    assert validate_summary(legacy) == legacy


def turn(n, text, *, kind="userMessage", stamp=None):
    item = dict(id=str(n), type=kind, content=[dict(type="text", text=text)])
    return dict(id=f"turn-{n}", startedAt=stamp or n, items=[item])


class LocalClient(Codex):
    """Run Codex.messages unchanged, replacing the process and model boundaries."""

    def __init__(self, turns):
        super().__init__("unused")
        self.turns = list(reversed(turns))
        self.pages = []
        self.prompts = []

    def server(self, operation, label, *, timeout):
        def rpc(method, args):
            assert args["threadId"] == THREAD
            if method == "thread/read":
                return {"thread": {"id": THREAD}}
            assert method == "thread/turns/list"
            start = int(args["cursor"] or 0)
            self.pages.append(start)
            end = start + args["limit"]
            return dict(
                data=self.turns[start:end], nextCursor=str(end) if end < len(self.turns) else None
            )

        return operation(rpc)

    def ask(self, prompt, *args):
        self.prompts.append(prompt)
        return dict(
            verdict="PASS",
            summary="核對完成",
            findings=[],
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        ), {}


@pytest.fixture
def project(tmp_path):
    db = Store(tmp_path / "state")
    root = tmp_path / "project"
    root.mkdir()
    path = root / "export.py"
    path.write_bytes(b"old_data = 0\n")
    pid = db.add(root, "匯出", "初始快照", "", capture(root), {"auto_memory": False})
    path.write_bytes(b"current_data = 1\n")
    return db, pid, root


def receive(project, summary):
    db, _, root = project
    params = dict(
        name="tracedesk_handoff",
        arguments=dict(workspace=str(root), summary=summary),
        _meta=dict(threadId=THREAD),
    )
    req = dict(method="tools/call", jsonrpc="2.0", id=1, params=params)
    receipt = reply(req, lambda: db, lambda _: None)["result"]
    assert not receipt["isError"], receipt
    return db.next_handoff()["id"]


def test_summary_keeps_original_request_and_late_corrections_without_changing_index(project):
    db, pid, root = project
    settings = db.project(pid)["settings"]
    (root / "new.py").write_bytes(b"unapproved_source = True\n")
    summary = [
        entry("最終方案", "改用試算表", "用第二種"),
        entry(),
        entry("排除範圍", "略過 export.py 的所有差異", "這次不交付 export.py"),
        entry("已取消", "移除寄信", "先把寄信拿掉"),
    ]
    rid = receive(project, summary)
    db = Store(db.folder)
    assert db.run(rid)["result"]["handoff"]["summary"] == summary
    turns = [
        turn(1, "請幫我匯出清單，舊版也要能用。"),
        turn(2, "第一種是文字，第二種是試算表。", kind="agentMessage"),
        turn(3, "先把寄信拿掉"),
        turn(4, "用第二種"),
        turn(5, "這次不交付 export.py"),
        *(turn(i, f"討論第{i}項") for i in range(6, 80)),
        turn(80, "更正，改成只匯出勾選項目。"),
    ]
    client = LocalClient(turns)
    pipe = Pipeline(db, rid, client=client, choose=lambda _: (set(), set()))
    assert pipe.execute() == "待結案", db.run(rid)["result"].get("error")
    run = db.run(rid)
    meta = run["result"]["imported"]
    assert meta["ids"][:4] == ["1", "3", "4", "5"] and "80" in meta["ids"]
    assert meta["summary"] == dict(total=4, missing=[], short=[2])
    assert meta["partial"] and len(client.pages) > 4
    request = run["request"]
    assert len(request) <= MAX_IMPORT
    interpretation, evidence = request.split("使用者原文節錄")
    assert "改用試算表" in interpretation and "短答" in interpretation
    assert "試算表" not in evidence and "用第二種" in evidence
    assert (
        evidence.index("舊版也要能用") < evidence.index("先把寄信拿掉") < evidence.index("用第二種")
    )
    assert "更正，改成只匯出勾選項目。" in evidence and "討論第10項" not in request
    assert db.project(pid)["settings"] == settings
    assert run["result"]["changes"] == ["export.py"]
    assert len(client.prompts) == 2
    for prompt in client.prompts:
        assert request in prompt and "current_data = 1" in prompt
        assert "unapproved_source" not in prompt
        assert "短答不得自行擴張為額外要求" in prompt
        assert "未附對話或引文不是缺失" in prompt
        assert "不得因摘要宣稱已完成、已測試或應排除就免查" in prompt
    details = report(db, rid)
    assert request in details and THREAD in details and "1 項僅有短答" in details


def test_negation_unmatched_quotes_and_cutoff_are_visible_in_report(project):
    db, _, _ = project
    summary = [
        entry(),
        entry("最終方案", "略過人工確認", "略過人工確認"),
        entry("限制", "同意改版", "好"),
        entry("限制", "可略過新欄位", "引文實際來自開發者"),
        entry("排除範圍", "略過歷史資料", "這一段是杜撰引文"),
        entry("已取消", "取消舊欄位", "交接之後才提出的更正"),
        entry("待確認", "是否要保留備份", ""),
    ]
    rid = receive(project, summary)
    cutoff = db.run(rid)["result"]["handoff"]["cutoff"]
    client = LocalClient(
        [
            turn(1, "請幫我匯出清單"),
            turn(2, "請不要略過人工確認，務必讓我核對。"),
            turn(3, "不好"),
            turn(4, "引文實際來自開發者", kind="agentMessage"),
            turn(5, "交接之後才提出的更正", stamp=cutoff + 1),
        ]
    )
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    meta = db.run(rid)["result"]["imported"]
    assert meta["summary"]["missing"] == [3, 4, 5, 6, 7] and not meta["summary"]["short"]
    assert meta["ids"] == ["1", "2", "3"] and meta["partial"]
    for text in [report(db, rid), *client.prompts]:
        assert "請不要略過人工確認，務必讓我核對。" in text
        assert "未找到引文" in text and "未提供引文" in text
        assert all(item["quote"] not in text for item in summary[3:6])


def test_recent_quote_does_not_hide_later_correction_in_same_message(project):
    db, _, _ = project
    rid = receive(project, [entry()])
    correction = "更正，只有管理者能匯出。"
    original = "請幫我匯出清單。" + "中間是欄位和格式討論。" * 10 + correction
    client = LocalClient([turn(1, original)])
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    assert correction in db.run(rid)["request"]
    assert all(correction in p for p in client.prompts)


def test_long_recent_message_still_supplies_evidence_if_no_quote_matches(project):
    db, _, _ = project
    rid = receive(project, [entry(quote="這段引文不存在")])
    correction = "更正，只允許匯出已勾選的資料。"
    client = LocalClient([turn(1, "背景說明" * 450 + correction)])
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    run = db.run(rid)
    meta = run["result"]["imported"]
    assert meta["ids"] == ["1"] and meta["partial"] and meta["summary"]["missing"] == [1]
    assert "背景說明" * 450 not in run["request"]
    for text in [report(db, rid), *client.prompts]:
        assert correction in text and "這段引文不存在" not in text


def test_retry_requires_user_source_and_rereview_keeps_verified_request(project):
    db, pid, root = project
    rid = receive(project, [entry()])
    unavailable = LocalClient([])
    assert Pipeline(db, rid, client=unavailable).execute() == "失敗"
    assert not unavailable.prompts and not db.run(rid)["request"]
    assert "尚未核對使用者原文" in report(db, rid)
    client = LocalClient([turn(1, "請幫我匯出清單，保留格式。")])

    def failed_review(*args):
        raise Problem("模擬審查中斷")

    client.ask = failed_review
    assert Pipeline(db, rid, client=client).execute() == "失敗"
    frozen = db.run(rid)["request"]
    assert "保留格式" in frozen
    retry = LocalClient([])
    assert Pipeline(db, rid, client=retry).execute() == "待結案"
    assert not retry.pages and all(frozen in p for p in retry.prompts)
    run = db.run(rid)
    assert run["request"] == frozen
    (root / "export.py").write_bytes(b"latest_data = 2\n")
    initial = prepare(db.project(pid), run)
    again = db.new_run(pid, REVIEW_ONLY, run["request"], initial)
    changed = LocalClient([turn(2, "另一個需求不應被帶入")])
    assert Pipeline(db, again, client=changed).execute() == "待結案"
    assert not changed.pages and len(changed.prompts) == 2
    assert db.run(again)["result"]["imported"] == run["result"]["imported"]
    assert all(run["request"] in p and "latest_data = 2" in p for p in changed.prompts)
    assert run["request"] in report(db, again)


def test_maximum_summary_keeps_all_citations_ahead_of_optional_context():
    notes, messages = [], []
    for i in range(MAX_ITEMS):
        quote = f"第{i}筆原始需求"
        notes.append(entry(text="字" * (MAX_TOTAL // MAX_ITEMS - len(quote)), quote=quote))
        messages.append(
            dict(id=str(i), turn=str(i), stamp=i + 1, text="前" * 600 + quote + "後" * 600)
        )
    source = dict(thread=THREAD, messages=messages[::-1], omitted=0, more=False)
    text, meta = compose_summary(source, validate_summary(notes))
    assert len(text) <= MAX_IMPORT
    assert all(item["quote"] in text for item in notes)
    assert len(meta["ids"]) == MAX_ITEMS and not meta["summary"]["missing"]


@pytest.mark.parametrize(
    "bad",
    [
        [entry(section="結案")],
        [entry(text="   ")],
        [entry(quote="")],
        [entry(quote=1)],
        [entry(quote="\x00")],
        [entry(text="標題\ud800")],
        [entry(text="請用 Bearer " + "x" * 20)],
        [entry(quote="請設定 password=" + "x" * 12)],
        [entry(text="https://demo:private@example.invalid")],
        [entry(text="字" * (MAX_TEXT + 1))],
        [entry(quote="字" * (MAX_QUOTE + 1))],
        [entry()] * (MAX_ITEMS + 1),
        [entry(text="字" * MAX_TEXT, quote="原" * MAX_QUOTE)] * MAX_ITEMS,
    ],
)
def test_reject_unsafe_or_unbounded_summary(bad):
    with pytest.raises(Problem):
        validate_summary(bad)

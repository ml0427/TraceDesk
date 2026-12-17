"""Exercise source selection, imported review history and prompts with synthetic data."""

import pytest

from tracedesk.bridge import Codex
from tracedesk.engine import REVIEW_ONLY, Pipeline, accept
from tracedesk.files import Problem, capture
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
from tracedesk.threads import MAX_IMPORT, compose, read_turns, thread_id

THREAD = "87654321-1234-4567-8042-123456789abc"


def entry(section="原始需求", text="新增清單匯出", quote="請幫我匯出清單"):
    return dict(section=section, text=text, quote=quote)


def test_summary_requests_a_short_direction_but_keeps_the_legacy_contract():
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


def imported_review(project, summary, client, cutoff=100):
    """Simulate an already imported review without any external transport."""
    db, pid, _ = project
    source = client.messages(THREAD, cutoff, quotes=[i["quote"] for i in summary])
    text, meta = compose_summary(source, validate_summary(summary))
    return db.new_run(pid, REVIEW_ONLY, text, {"imported": meta})


def test_legacy_queue_is_stopped_without_reading_a_thread_or_losing_history(project):
    db, pid, root = project
    assert not db.all("SELECT name FROM sqlite_master WHERE name='handoffs'")
    assert "handoff" not in db.project(pid)["settings"]
    old = dict(thread=THREAD, cutoff=5, stamp="2025-01-01", summary=[entry()])
    rid = db.new_run(pid, REVIEW_ONLY, "", dict(handoff=old))
    target = db.save(pid, capture(root))
    db.update(rid, state="排隊中", source=target, target=target)
    other = db.new_run(pid, REVIEW_ONLY, "keep")
    db.update(other, state="完成")
    before = db.run(other)
    db = Store(db.folder)
    run = db.run(rid)
    assert run["state"] == "已停止" and "貼上 Codex 對話連結" in run["result"]["error"]
    assert run["result"]["handoff"] == old and run["target"] == target
    assert db.run(other) == before
    assert Store(db.folder).run(rid) == run
    assert "尚未核對使用者原文" in report(db, rid)
    from tracedesk.brief import headline

    assert "貼上 Codex 對話連結" in headline(run, {})
    client = LocalClient([turn(1, "不要自動取用此資料")])
    assert Pipeline(db, rid, client=client).execute() == "已停止"
    assert not client.pages and not client.prompts and not db.run(rid)["request"]
    db.configure(pid, {}, patterns="*.log")
    db.delete_run(pid, rid)
    assert db.run(other) == before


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
    rid = imported_review(project, summary, client)
    db = Store(db.folder)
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
    cutoff = 100
    client = LocalClient(
        [
            turn(1, "請幫我匯出清單"),
            turn(2, "請不要略過人工確認，務必讓我核對。"),
            turn(3, "不好"),
            turn(4, "引文實際來自開發者", kind="agentMessage"),
            turn(5, "交接之後才提出的更正", stamp=cutoff + 1),
        ]
    )
    rid = imported_review(project, summary, client, cutoff)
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
    correction = "更正，只有管理者能匯出。"
    original = "請幫我匯出清單。" + "中間是欄位和格式討論。" * 10 + correction
    client = LocalClient([turn(1, original)])
    rid = imported_review(project, [entry()], client)
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    assert correction in db.run(rid)["request"]
    assert all(correction in p for p in client.prompts)


def test_long_recent_message_still_supplies_evidence_if_no_quote_matches(project):
    db, _, _ = project
    correction = "更正，只允許匯出已勾選的資料。"
    client = LocalClient([turn(1, "背景說明" * 450 + correction)])
    rid = imported_review(project, [entry(quote="這段引文不存在")], client)
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    run = db.run(rid)
    meta = run["result"]["imported"]
    assert meta["ids"] == ["1"] and meta["partial"] and meta["summary"]["missing"] == [1]
    assert "背景說明" * 450 not in run["request"]
    for text in [report(db, rid), *client.prompts]:
        assert correction in text and "這段引文不存在" not in text


def test_retry_requires_user_source_and_rereview_keeps_verified_request(project):
    db, pid, root = project
    unavailable = LocalClient([])
    with pytest.raises(Problem):
        imported_review(project, [entry()], unavailable)
    assert not unavailable.prompts and not db.runs(pid)
    client = LocalClient([turn(1, "請幫我匯出清單，保留格式。")])
    rid = imported_review(project, [entry()], client)
    # A legacy run which already saved its verified source can be retried offline.
    result = db.run(rid)["result"]
    result["handoff"] = dict(thread=THREAD, cutoff=100, stamp="2025-01-01")
    db.update(rid, result=result)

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


def message(n, text, stamp=None):
    return dict(
        type="userMessage",
        id=str(n),
        content=[dict(type="text", text=text)],
        startedAtMs=(stamp or n) * 1000,
    )


def source(tid, cutoff):
    def rpc(method, args):
        assert args["threadId"] == tid
        if method == "thread/read":
            assert not args["includeTurns"]
            return {"thread": {"id": tid, "preview": "不應匯入的摘要", "turns": []}}
        assert method == "thread/turns/list" and args["itemsView"] == "summary"
        assert args["sortDirection"] == "desc"
        if args["cursor"] is None:
            return {
                "data": [
                    dict(
                        id="b",
                        startedAt=10,
                        items=[
                            message(9, "後來的修正"),
                            dict(
                                type="agentMessage",
                                content=[dict(type="text", text="開發者宣稱已完成")],
                            ),
                            message(10, "x" * 6600),
                            message(11, "password=" + "x" * 24),
                            message(12, "截止後的要求", 100),
                        ],
                    )
                ],
                "nextCursor": "older",
            }
        return {
            "data": [
                dict(id="a", startedAt=2, items=[message(1, "原本的需求"), message(2, "第二點")])
            ]
        }

    return read_turns(rpc, tid, cutoff)


def test_read_user_only_bounds_and_cutoff():
    data = source(THREAD, 20)
    text, meta = compose(data)
    assert meta["ids"] == ["1", "2", "9"] and meta["partial"]
    assert meta["turns"] == ["a", "b"]
    assert all(t not in text for t in ("開發者", "摘要", "password", "截止後", "xxxx"))
    assert text.index("原本") < text.index("後來")
    assert "原本" not in compose(data, {"2"})[0]
    with pytest.raises(Problem):
        compose(data, set())


def test_scope_and_explicit_custom_selection():
    src = dict(
        thread=THREAD,
        messages=[
            dict(text=f"需求 {i}", stamp=i, id=str(i), turn=str(i)) for i in range(20, 0, -1)
        ],
        more=False,
        omitted=0,
    )
    _, meta = compose(src)
    assert meta["ids"] == [str(i) for i in range(13, 21)]
    assert compose(src, {"1", "20"})[1]["ids"] == ["1", "20"]
    for m in src["messages"]:
        m["text"] = "abc" * 1000
    assert len(compose(src)[1]["ids"]) == 1
    with pytest.raises(Problem):
        compose(src, {"2", "4"})


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        None,
        123,
        "codex://threads/not-an-id",
        "https://host/" + THREAD,
        THREAD + "?extra=1",
        "../" + THREAD,
    ],
)
def test_only_local_thread_links(invalid):
    with pytest.raises(Problem):
        thread_id(invalid)
    assert thread_id("codex://threads/" + THREAD + "/") == THREAD


@pytest.mark.parametrize("legacy", [True, False])
def test_legacy_approval_keeps_history_without_messaging_origin(project, legacy):
    db, pid, _ = project
    text, meta = compose(source(THREAD, 20))
    initial = dict(imported=meta, notify_import=True)
    if legacy:
        initial.update(
            handoff=dict(thread=THREAD, stamp="2025-01-01", notify=True),
            delivery_code="waiting",
            delivery="未能確認送達",
        )
    rid = db.new_run(pid, REVIEW_ONLY, text, initial)
    client = LocalClient([])
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    accept(db, rid)
    assert not client.pages and len(client.prompts) == 2
    assert db.run(rid)["state"] == "已結案"
    assert THREAD in report(db, rid)
    assert ("未能確認送達" in report(db, rid)) == legacy
    assert not any("靜默回報" in e["message"] for e in db.events(rid))

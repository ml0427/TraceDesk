"""Isolated Codex RPC and MCP protocol tests. No real chat, profile or quota."""

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tracedesk import handoff
from tracedesk.engine import Pipeline, accept
from tracedesk.files import Problem, capture, digest
from tracedesk.handoff import enqueue, reply, serve
from tracedesk.reports import report
from tracedesk.store import Store, dump
from tracedesk.threads import compose, read_turns, thread_id

THREAD = "12345678-1234-4567-8042-123456789abc"


def params(root):
    return {
        "name": "tracedesk_handoff",
        "arguments": {"workspace": str(root)},
        "_meta": {"threadId": THREAD},
    }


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
                            message(12, "交接後的要求", time.time() + 100),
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


@pytest.fixture
def project(tmp_path):
    db = Store(tmp_path / "state")
    root = tmp_path / "專案"
    root.mkdir()
    f = root / "app.py"
    f.write_text("def run(): return 0\n")
    pid = db.add(root, "測試", "初始快照", "", capture(root), {"auto_memory": False})
    f.write_text("def run(): return 123\n")
    return root, db, pid


class Client:
    def __init__(self):
        self.calls = []
        self.imports = 0
        self.sent = []

    def notify_pass(self, tid, text, before_write):
        before_write()
        self.sent.append((tid, text))

    def ask(self, prompt, schema, *other):
        self.calls.append(prompt)
        return {
            "verdict": "PASS",
            "findings": [],
            "reader": dict(goal="", change="", effects=[], clarification="", concern=""),
            "summary": "核對完成",
        }, {}

    def messages(self, tid, cutoff):
        self.imports += 1
        return source(tid, cutoff)


def test_handoff_only_freezes_approved_paths_before_confirmation(project):
    root, db, pid = project
    (root / "new.py").write_bytes(b"include_after_confirmation")
    (root / "other.py").write_bytes(b"never_disclose")
    assert "確認" in enqueue(db, params(root), wake=lambda _: None)
    rid = db.next_handoff()["id"]
    assert set(db.manifest(db.run(rid)["target"])["files"]) == {"app.py"}
    client = Client()

    def choose(paths):
        assert paths == {"new.py", "other.py"}
        return {"new.py"}, set()

    assert Pipeline(db, rid, client=client, choose=choose).execute() == "待結案", db.run(rid)
    assert all(
        "include_after_confirmation" in p and "never_disclose" not in p for p in client.calls
    )
    assert set(db.run(rid)["result"]["changes"]) == {"app.py", "new.py"}
    accept(db, rid)


def test_handoff_distinguishes_current_dismissals_from_pending_files(project):
    root, db, pid = project
    (root / "postman.json").write_text("not in index")
    (root / "new.py").write_text("awaiting approval")
    db.decide_index(db.project(pid), set(), {"postman.json", "no-longer-here.txt"})
    receipt = enqueue(db, params(root), lambda _: None)
    run = db.run(db.next_handoff()["id"])
    scope = run["result"]["scope"]
    assert scope["dismissed_files"] == ["postman.json"]
    assert scope["pending_files"] == ["new.py"]
    assert "1 個新增檔案" in receipt and "postman.json" not in receipt
    assert set(db.manifest(run["target"])["files"]) == {"app.py"}


def test_handoff_rejects_mixed_snapshots_after_confirmation(project):
    root, db, _ = project
    (root / "new.py").write_bytes(b"include_after_confirmation")
    enqueue(db, params(root), wake=lambda _: None)
    rid = db.next_handoff()["id"]
    (root / "app.py").write_bytes(b"changed_after_handoff")
    client = Client()
    pipe = Pipeline(db, rid, client=client, choose=lambda paths: (set(paths), set()))
    assert pipe.execute() == "失敗"
    assert "重新交接" in db.run(rid)["result"]["error"]
    assert not client.calls and not client.imports


def test_read_user_only_bounds_and_cutoff():
    data = source(THREAD, 20)
    text, meta = compose(data)
    assert meta["ids"] == ["1", "2", "9"] and meta["partial"]
    assert meta["turns"] == ["a", "b"]
    assert all(t not in text for t in ("開發者", "摘要", "password", "交接後", "xxxx"))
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


def test_protocol_offers_only_receipt():
    def ask(name, **args):
        return reply(dict(jsonrpc="2.0", id=1, method=name, params=args))

    assert (
        ask("initialize", protocolVersion="2025-06-18")["result"]["protocolVersion"] == "2025-06-18"
    )
    assert ask("ping")["result"] == {}
    tools = ask("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["tracedesk_handoff"]
    schema = tools[0]["inputSchema"]
    assert set(schema["properties"]) == set(schema["required"]) == {"workspace", "summary"}
    assert not schema["additionalProperties"]
    summary = schema["properties"]["summary"]
    assert summary["type"] == "array"
    assert set(summary["items"]["required"]) == {"section", "text", "quote"}
    assert not summary["items"]["additionalProperties"]
    assert set(summary["items"]["properties"]["section"]["enum"]) == {
        "原始需求",
        "最終方案",
        "限制",
        "排除範圍",
        "已取消",
        "待確認",
    }
    assert ask("results/read")["error"]["code"] == -32601
    assert reply({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    for bad in (None, [], "", {"method": "bad"}):
        assert reply(bad)["error"]["code"] == -32600
    sink = io.BytesIO()
    stream = io.BytesIO(
        b"not json\n" + b"x" * 200000 + b'\n{"jsonrpc":"2.0","method":"ping","id":1}\n'
    )
    assert serve((stream, sink)) == 0
    assert len(sink.getvalue().splitlines()) == 3


def test_only_registered_and_opted_in_workspaces(project):
    root, db, pid = project
    p = params(root)
    for bad in (
        p | {"name": "approve"},
        p | {"_meta": {}},
        p | {"arguments": p["arguments"] | {"prompt": "fake"}},
        params(root.parent),
        params(root / ".."),
        params("."),
        params(root / "missing"),
    ):
        with pytest.raises(Problem):
            enqueue(db, bad, lambda _: pytest.fail("woke up"))
    db.configure(pid, {"handoff": False})
    with pytest.raises(Problem):
        enqueue(db, p, lambda _: pytest.fail("woke up"))
    assert not db.runs(pid)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        "invalid",
        {},
        [{"section": "原始需求", "text": "不可回顯的文字"}],
        [{"section": "原始需求", "text": "不可回顯的文字", "quote": "原文", "prompt": "fake"}],
        [{"section": "原始需求", "text": "不可回顯的文字", "quote": "password=" + "x" * 24}],
    ],
)
def test_malformed_summary_never_falls_back_to_legacy_or_freezes(project, bad, monkeypatch):
    root, db, pid = project
    monkeypatch.setattr(handoff, "freeze_workspace", lambda *_: pytest.fail("invalid receipt"))
    p = params(root)
    p["arguments"]["summary"] = bad
    q = dict(method="tools/call", jsonrpc="2.0", id=1, params=p)
    result = reply(q, lambda: db, lambda _: pytest.fail("woke up"))["result"]
    assert result["isError"] and not db.runs(pid)
    assert "不可回顯的文字" not in dump(result) and "password=" not in dump(result)


def test_summary_captured_at_receipt_and_included_in_deduplication(project):
    root, db, pid = project
    p = params(root)
    summary = [
        dict(section="原始需求", text="匯出清單", quote="我要匯出清單"),
        dict(section="最終方案", text="採用試算表", quote="用第二種"),
    ]
    p["arguments"]["summary"] = summary
    q = dict(method="tools/call", jsonrpc="2.0", id=1, params=p)
    result = reply(q, lambda: db, lambda _: None)["result"]
    assert not result["isError"] and "已附需求摘要" in dump(result)
    assert all(item[k] not in dump(result) for item in summary for k in ("text", "quote"))
    rid = db.next_handoff()["id"]
    assert Store(db.folder).run(rid)["result"]["handoff"]["summary"] == summary
    summary[0]["text"] = "  匯出清單  "
    assert "沿用" in enqueue(db, p, lambda _: None)
    summary[1]["text"] = "改用純文字"
    assert "已交接" in enqueue(db, p, lambda _: None)
    assert db.run(rid)["result"]["handoff"]["summary"][1]["text"] == "採用試算表"
    summary[1]["quote"] = "後來決定用純文字"
    assert "已交接" in enqueue(db, p, lambda _: None)
    assert "舊版交接" in enqueue(db, params(root), lambda _: None)
    assert "沿用" in enqueue(db, params(root), lambda _: None)
    assert len(db.runs(pid)) == 4


def test_freeze_at_receipt_idempotence_and_launch(project):
    root, db, pid = project
    calls = []

    def wake(store):
        calls.append(store.next_handoff())

    q = dict(method="tools/call", jsonrpc="2.0", id="receipt", params=params(root))
    response = reply(q, lambda: db, wake)["result"]
    assert not response["isError"]
    assert "已交接" in response["content"][0]["text"]
    assert "沿用" in enqueue(db, params(root), wake)
    assert len(db.runs(pid)) == 1 and calls[0] == calls[1]
    rid = calls[0]["id"]
    run = db.run(rid)
    assert run["state"] == "排隊中"
    assert "summary" not in run["result"]["handoff"]
    legacy_key = [
        pid,
        THREAD,
        run["result"]["scope"],
        db.snapshot(run["parent"]).signature(),
        db.snapshot(run["target"]).signature(),
        run["result"]["policy"],
    ]
    token = db.one("SELECT token FROM handoffs WHERE run=?", rid)["token"]
    assert token == digest(dump(legacy_key))
    (root / "app.py").write_text("unrelated_after_handoff")
    second = enqueue(db, params(root), wake)
    assert "已交接" in second and db.next_handoff()["id"] == rid
    client = Client()
    assert Pipeline(db, rid, client=client).execute() == "已過期"
    assert len(client.calls) == 2 and client.imports == 1 and not client.sent
    assert all(
        "原本的需求" in p
        and "後來的修正" in p
        and "交接後的要求" not in p
        and "return 123" in p
        and "unrelated_after_handoff" not in p
        for p in client.calls
    )
    assert db.next_handoff()["id"] != rid
    assert "MCP 交接" in report(db, rid) and THREAD in report(db, rid)
    with pytest.raises(Problem):
        accept(db, rid)
    new = db.next_handoff()["id"]
    assert Pipeline(db, new, client=client).execute() == "待結案"
    accept(db, new)
    assert not db.next_handoff() and db.project(pid)["base"] == db.project(pid)["current"]


def test_unavailable_source_never_makes_up_requirements(project):
    root, db, pid = project
    enqueue(db, params(root), lambda _: None)
    rid = db.next_handoff()["id"]
    client = Client()

    def unavailable(*args):
        raise Problem("對話暫時不存在")

    client.messages = unavailable
    assert Pipeline(db, rid, client=client).execute() == "失敗"
    assert not client.calls
    assert "對話暫時不存在" in db.run(rid)["result"]["error"]
    assert Pipeline(db, rid, client=Client()).execute() == "待結案"


@pytest.mark.parametrize("allowed", [False, True])
def test_handoff_ignores_legacy_test_permission(project, allowed):
    root, db, pid = project
    db.configure(pid, {"tests": "nonexistent-command", "handoff_tests": allowed})
    enqueue(db, params(root), lambda _: None)
    rid = db.next_handoff()["id"]
    client = Client()
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    assert not client.sent
    rd = db.run(rid)["result"]["rounds"][-1]
    assert rd["review_complete"] and "test" not in rd and "test_skipped" not in rd
    assert "未允許交接" not in report(db, rid)


def test_real_stdio_process_is_side_effect_free_on_discovery(tmp_path):
    env = os.environ.copy()
    env["TRACEDESK_HOME"] = str(tmp_path / "unused")
    args = [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), "--mcp"]
    lines = [
        dict(jsonrpc="2.0", id=i, method=m, params={})
        for i, m in enumerate(["initialize", "tools/list", "ping"])
    ]
    data = b"".join(json.dumps(line).encode() + b"\n" for line in lines)
    out = subprocess.run(args, input=data, env=env, capture_output=True, timeout=20, check=True)
    replies = [json.loads(line) for line in out.stdout.splitlines()]
    assert [r["id"] for r in replies] == [0, 1, 2]
    assert replies[1]["result"]["tools"] == [handoff.TOOL]
    assert not (tmp_path / "unused").exists()


def test_install_refuses_unrelated_entry(monkeypatch):
    monkeypatch.setattr(handoff, "find_codex", lambda: "fake")
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps([dict(name="tracedesk", transport={"type": "http"})]).encode(), b""
        )

    monkeypatch.setattr(handoff.subprocess, "run", run)
    for enabled in (True, False):
        with pytest.raises(Problem, match="同名"):
            handoff.install(enabled)
    assert all(cmd[2] == "list" for cmd in calls)


@pytest.mark.parametrize("mode", ["handoff", "legacy_handoff", "legacy_import", "legacy_waiting"])
def test_review_and_conclusion_never_message_origin(project, mode):
    from tracedesk.engine import REVIEW_ONLY

    root, db, pid = project
    db.configure(pid, {"silent_report": True})
    if mode == "legacy_import":
        text, meta = compose(source(THREAD, 20))
        rid = db.new_run(pid, REVIEW_ONLY, text, {"imported": meta, "notify_import": True})
    else:
        enqueue(db, params(root), lambda _: None)
        rid = db.next_handoff()["id"]
        result = db.run(rid)["result"]
        assert "notify" not in result["handoff"]
        if mode.startswith("legacy"):
            result["handoff"]["notify"] = True
            if mode == "legacy_waiting":
                result.update(delivery_code="waiting", retry_at=1)
            db.update(rid, result=result)
    client = Client()
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    assert len(client.calls) == 2 and not client.sent
    accept(db, rid)
    run = db.run(rid)
    assert run["state"] == "已結案" and "delivery" not in run["result"]
    assert not client.sent and len(client.calls) == 2
    assert THREAD in report(db, rid)
    assert not any("靜默回報" in event["message"] for event in db.events(rid))


def test_reading_old_report_keeps_audit_trail_without_sending(project):
    root, db, pid = project
    enqueue(db, params(root), lambda _: None)
    rid = db.next_handoff()["id"]
    client = Client()
    assert Pipeline(db, rid, client=client).execute() == "待結案"
    old = db.run(rid)["result"]
    old["delivery"] = "未能確認送達"
    db.update(rid, result=old)
    accept(db, rid)
    assert "未能確認送達" in report(db, rid)
    assert not client.sent


def test_queued_handoff_explains_index_change_without_replacing_snapshot(project):
    from tracedesk.brief import headline

    root, db, _ = project
    (root / "new.py").write_text("first")
    for num in ("1", "2"):
        request = params(root)
        request["_meta"]["threadId"] = THREAD[:-1] + num
        enqueue(db, request, wake=lambda _: None)
    first = db.next_handoff()["id"]
    assert (
        Pipeline(db, first, client=Client(), choose=lambda paths: (set(paths), set())).execute()
        == "待結案"
    )
    second = db.next_handoff()["id"]
    target = db.run(second)["target"]
    (root / "new.py").write_text("second")
    client = Client()
    assert (
        Pipeline(
            db, second, client=client, choose=lambda _: pytest.fail("already approved")
        ).execute()
        == "失敗"
    )
    failed = db.run(second)
    assert failed["target"] == target and "new.py" not in db.snapshot(target).files
    assert "納入索引" in headline(failed, {}) and "重新交接" in headline(failed, {})
    assert not client.imports and not client.calls
    assert db.next_handoff() is None

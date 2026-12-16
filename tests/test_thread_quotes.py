"""Synthetic local thread pages. No Codex process, account or conversation data."""

import pytest

from tracedesk.bridge import Codex
from tracedesk.files import Problem
from tracedesk.threads import compose, quote_matches, read_turns

THREAD = "98765432-1234-4567-8042-123456789abc"


def turn(n, text, *, kind="userMessage", stamp=None, content="text"):
    item = dict(id=str(n), type=kind, content=[dict(type=content, text=text)])
    return dict(id=f"turn-{n}", startedAt=stamp, items=[item])


def paged(turns, calls):
    def rpc(method, args):
        if method == "thread/read":
            assert args == {"threadId": THREAD, "includeTurns": False}
            return {"thread": {"id": THREAD, "preview": "不能引用對話摘要"}}
        assert method == "thread/turns/list"
        cursor = args["cursor"]
        assert args == dict(
            threadId=THREAD, itemsView="summary", limit=12, sortDirection="desc", cursor=cursor
        )
        calls.append(cursor)
        start = int(cursor or 0)
        end = start + 12
        return dict(data=turns[start:end], nextCursor=str(end) if end < len(turns) else None)

    return rpc


@pytest.mark.parametrize(
    "quote, text, expected",
    [
        ("", "同意", False),
        ("   ", "不要", False),
        ("好", "不好", False),
        ("用第二種", "不要用第二種", False),
        ("用第二種", " 用第二種 ", True),
        ("保留舊版 API", "這次保留舊版 api", False),
        ("保留舊版 API", "這次保留舊版 API", True),
    ],
)
def test_literal_quote_matching(quote, text, expected):
    assert quote_matches(quote, text) is expected


def test_deep_quotes_keep_recent_context_and_only_cited_older_turns(monkeypatch):
    turns = [turn(i, f"訊息 {i}", stamp=i) for i in range(100, 0, -1)]
    turns[49] = turn(51, "本次保留既有流程，改用新的代碼。", stamp=51)
    turns[50] = turn(50, "保留既有流程", stamp=50)
    turns[55] = turn(45, "好", stamp=45)
    calls = []
    client = Codex("unused")

    def local(operation, label, *, timeout):
        assert timeout == 45
        return operation(paged(turns, calls))

    monkeypatch.setattr(client, "server", local)
    src = client.messages(THREAD, 100, quotes=["保留既有流程", "改用新的代碼", "好", "好"])
    assert calls == [None, "12", "24", "36", "48"]
    assert [m["id"] for m in src["messages"]] == [*(str(i) for i in range(100, 92, -1)), "51", "45"]
    assert src["more"] and src["omitted"] == 0
    calls.clear()
    legacy = read_turns(paged(turns, calls), THREAD, 100)
    assert len(legacy["messages"]) == 24 and calls == [None, "12"]
    assert compose(legacy)[1]["ids"] == [str(i) for i in range(93, 101)]


def test_quoted_text_never_bypasses_source_or_time_filters():
    quote = "保留原本流程"
    unsafe = turn(9, quote, stamp=5)
    unsafe["items"][0]["startedAtMs"] = 10001
    turns = [
        turn(10, quote + " password=" + "x" * 12, stamp=10),
        unsafe,
        turn(8, quote, stamp=11),
        turn(7, quote),
        turn(6, quote, kind="agentMessage", stamp=6),
        turn(5, quote, kind="toolResult", stamp=5),
        turn(4, quote, content="image", stamp=4),
        turn(3, quote + "\npassword=" + "x" * 20, stamp=3),
        turn(2, quote + " bearer " + "x" * 20, stamp=2),
        turn(1, quote + "x" * 5500, stamp=1),
    ]
    with pytest.raises(Problem, match="沒有可匯入"):
        read_turns(paged(turns, []), THREAD, 10, quotes=[quote])
    turns.append(turn(0, "其他文字", stamp=1))
    src = read_turns(paged(turns, []), THREAD, 10, quotes=[quote])
    assert [m["text"] for m in src["messages"]] == ["其他文字"]
    assert src["omitted"] == 5


def test_unmatched_search_stops_at_bound_and_reports_partial_history():
    calls = []
    turns = [turn(i, f"訊息 {i}", stamp=i) for i in range(600, 0, -1)]
    src = read_turns(paged(turns, calls), THREAD, 600, quotes=["沒有這則訊息"])
    assert len(calls) == 48 and src["more"] and len(src["messages"]) == 8


def test_overlapping_pages_with_repeating_cursor_stop_and_deduplicate():
    calls = []

    def rpc(method, args):
        if method == "thread/read":
            return {"thread": {"id": THREAD}}
        calls.append(args["cursor"])
        return dict(data=[turn(3, "第一次", stamp=3)], nextCursor="repeat")

    src = read_turns(rpc, THREAD, 3, quotes=["不存在"])
    assert calls == [None, "repeat"] and len(src["messages"]) == 1 and src["more"]


def test_unavailable_older_page_does_not_turn_into_an_unverified_success():
    def rpc(method, args):
        if method == "thread/read":
            return {"thread": {"id": THREAD}}
        if args["cursor"]:
            raise Problem("連線中斷")
        return dict(data=[turn(2, "近期訊息", stamp=2)], nextCursor="older")

    with pytest.raises(Problem, match="連線中斷"):
        read_turns(rpc, THREAD, 3, quotes=["較早的需求"])

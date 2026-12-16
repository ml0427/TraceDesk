"""Local full-turn import. Synthetic RPC pages only, no account or model."""

import pytest

from tracedesk import threads
from tracedesk.bridge import Codex, Control
from tracedesk.files import Problem, Stopped
from tracedesk.threads import compose, manual_sensitive, read_conversation

TID = "98765432-1234-4567-8042-123456789abc"


def user(n, text, *, kind="text"):
    return dict(id=f"u{n}", type="userMessage", content=[dict(type=kind, text=text)])


def reply(text, phase="final_answer", **extra):
    return dict(id="assistant", type="agentMessage", text=text, phase=phase, **extra)


def turn(n, *items, status="completed"):
    return dict(id=f"t{n}", items=items, startedAt=n, status=status)


def test_only_inline_assignments_in_context_can_be_masked():
    context = "先檢查格式與長度。\n範例 token=abc 或 token=xyz\n兩項都要嗎？"
    pages = [[turn(2, user(2, "移除兩項")), turn(1, user(1, context), reply(context))]]
    result = read_conversation(fake(pages, []), TID)
    assert len(result["messages"]) == 1 and result["omitted"] == 1
    assert result["messages"][0]["context"] == (
        "先檢查格式與長度。\n〔已隱藏含敏感內容的一行〕\n兩項都要嗎？"
    )
    for unsafe in (
        "token=\nabc",
        "a@example.org",
        "password=abcdef12345",
        "-----BEGIN CERTIFICATE-----",
    ):
        assert not threads._final_context(reply("說明\n" + unsafe), turn(1))


def fake(pages, calls, *, repeated=False):
    def rpc(method, args):
        if method == "thread/read":
            assert args == dict(threadId=TID, includeTurns=False)
            return dict(thread=dict(id=TID, preview="Do not use this summary"))
        assert method == "thread/turns/list"
        cursor = args["cursor"]
        assert args == dict(
            threadId=TID, itemsView="full", sortDirection="desc", limit=12, cursor=cursor
        )
        calls.append(cursor)
        pos = int(cursor or "0")
        return dict(
            data=pages[pos],
            nextCursor="1" if repeated else str(pos + 1) if pos + 1 < len(pages) else None,
        )

    return rpc


def test_local_full_turns_cover_user_corrections_and_cross_page_answers(monkeypatch):
    replies = [turn(n, user(n, f"需求{n}"), reply(f"說明{n}")) for n in range(30, 0, -1)]
    replies[11] = turn(
        19,
        user(19, "先保留"),
        reply("中間進度", "commentary"),
        user("19b", "改用第二種"),
        reply("說明19"),
    )
    pages = [replies[n : n + 12] for n in range(0, len(replies), 12)]
    calls = []
    client = Codex("unused")

    def server(operation, label, *, timeout, control):
        assert timeout == 45
        return operation(fake(pages, calls))

    monkeypatch.setattr(client, "server", server)
    src = client.conversation("codex://threads/" + TID)
    assert calls == [None, "1", "2"]
    assert not src["more"] and src["omitted"] == src["context_omitted"] == 0
    messages = src["messages"]
    assert len(messages) == 31
    assert messages[0] == dict(id="u30", turn="t30", stamp=30, text="需求30", context="說明29")
    assert messages[10]["context"] == "說明19"
    assert "context" not in messages[11] and messages[11]["text"] == "改用第二種"
    assert messages[12]["context"] == "說明18"
    assert "context" not in messages[-1]
    assert "說明30" not in str(src) and "中間進度" not in str(src)
    text, metadata = compose(src, {"u30", "u19"})
    assert text.index("先保留") < text.index("需求30")
    assert "說明" not in text + str(metadata)


@pytest.mark.parametrize(
    "answer",
    [
        reply("進度", phase="commentary"),
        reply("不完整", phase="partial_answer"),
        reply("密碼=abc"),
        reply("私密", moderation={"moderated": True}),
        reply("隱藏", moderation={"display": {"mode": "hide"}}),
        reply("未顯示", moderation={"display": {"mode": "block"}}),
        reply("非正式", delivery="async"),
        reply("長" * (threads.MAX_CONTEXT + 1)),
        dict(type="toolResult", text="工具回傳"),
        dict(type="reasoning", text="推理內容"),
        dict(type="agentMessage", text="舊格式"),
    ],
)
def test_only_safe_final_answers_are_eligible(answer):
    rows = [
        turn(2, user(2, "照做")),
        turn(1, user(1, "原需求"), answer, dict(type="toolResult", text="無關")),
    ]
    data = read_conversation(fake([rows], []), TID)
    assert all("context" not in m for m in data["messages"])
    assert not data["omitted"]


def test_legacy_terminal_text_requires_a_completed_turn():
    rows = [
        turn(4, user(4, "ok")),
        turn(3, user(3, "three"), reply("interrupted", None), status="interrupted"),
        turn(2, user(2, "two"), reply("final", None)),
        turn(1, user(1, "one"), reply("working"), status="inProgress"),
    ]
    data = read_conversation(fake([rows], []), TID)
    assert [m.get("context") for m in data["messages"]] == [None, "final", None, None]
    assert data["context_omitted"] == 2


def test_skipped_turns_and_rejected_replies_never_inherit_an_earlier_answer():
    rows = [
        turn(6, user(6, "好")),
        turn(5, user(5, "附件內容", kind="image")),
        turn(4, user(4, "再看"), reply("錯誤配對")),
        turn(3, user(3, "password=123456"), reply("不能傳 token=YZ4")),
        turn(2, user(2, "文" * (threads.MAX_MESSAGE + 1))),
        turn(1, user(1, "原需求"), reply("更早的答案")),
    ]
    data = read_conversation(fake([rows], []), TID)
    assert [m["id"] for m in data["messages"]] == ["u6", "u4", "u1"]
    assert all("context" not in m for m in data["messages"])
    assert data["omitted"] == 3 and data["context_omitted"] == 1


def test_provenance_and_attachments_and_capped_pages(monkeypatch):
    msg = user(3, "導出 CSV")
    msg["startedAtMs"] = 123456
    msg["content"].append(dict(type="image", url="hidden"))
    rows = [turn(3, msg), turn(2, user(2, "商議"), reply("兩個選項"))]
    calls = []
    data = read_conversation(fake([[rows[0]], [rows[0], rows[1]]], calls, repeated=True), TID)
    assert calls == [None, "1"] and data["more"]
    assert data["messages"][0]["context"] == "兩個選項"
    assert len(data["messages"]) == 2 and data["messages"][0]["stamp"] == 123.456
    assert "hidden" not in str(data)
    monkeypatch.setattr(threads, "QUOTE_PAGES", 1)
    data = read_conversation(fake([[rows[0]], [rows[1]]], []), TID)
    assert data["more"] and len(data["messages"]) == 1


def test_long_content_and_unsupported_view_show_partial(monkeypatch):
    rows = [
        turn(3, user(3, "後續")),
        turn(2, user(2, "原文"), reply("第一種")),
        turn(1, user(1, "其他")),
    ]
    partial = rows[1] | {"itemsView": "summary"}
    data = read_conversation(fake([[rows[0], partial, rows[2]]], []), TID)
    assert data["more"] and len(data["messages"]) == 3 and "context" not in data["messages"][0]
    monkeypatch.setattr(threads, "MAX_CONVERSATION", 4)
    data = read_conversation(fake([rows], []), TID)
    assert data["more"] and data["context_omitted"] == 1 and len(data["messages"]) == 2


@pytest.mark.parametrize(
    "text", ["\x00", "密碼＝12345", "test@example.com", "Bearer 1234567890", "0912-345-678"]
)
def test_safety_applies_before_preview(text):
    assert manual_sensitive(text)
    with pytest.raises(Problem, match="沒有可匯入"):
        read_conversation(fake([[turn(1, user(1, text))]], []), TID)


def test_read_cancel_or_mismatched_id_stops_before_next_page():
    control = Control()

    def rpc(method, args):
        if method == "thread/read":
            control.stop.set()
            return {"thread": {"id": TID}}
        pytest.fail("continued after cancellation")

    with pytest.raises(Stopped):
        read_conversation(rpc, TID, control=control)
    with pytest.raises(Problem, match="不符"):
        read_conversation(lambda *_: {"thread": {"id": "wrong"}}, TID)

"""Bounded read-only imports of real user messages from a local Codex thread."""

from __future__ import annotations

import re
from datetime import datetime

from .files import SECRET, Problem

ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
LINK = "codex://threads/"
MAX_MESSAGE = 5500
MAX_IMPORT = 5700


def thread_id(value):
    if not isinstance(value, str):
        raise Problem("找不到 Codex 對話識別碼。")
    raw = value.strip().removeprefix(LINK).removesuffix("/")
    if not ID.fullmatch(raw):
        raise Problem("請貼上本機 Codex 對話連結，例如 codex://threads/…")
    return raw.lower()


def read_turns(rpc, thread, cutoff=None):
    """No resume, tool output, conversation summary, attachments or assistant text."""
    tid = thread_id(thread)
    info = rpc("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
    if info.get("id") != tid:
        raise Problem("來源對話與連結不符。")
    messages = []
    seen = set()
    cursor = None
    omitted = 0
    for _ in range(4):
        page = rpc(
            "thread/turns/list",
            dict(threadId=tid, itemsView="summary", sortDirection="desc", limit=12, cursor=cursor),
        )
        for turn in page["data"]:
            for item in reversed(turn["items"]):
                if item.get("type") != "userMessage":
                    continue
                stamp = (item.get("startedAtMs") or 0) / 1000 or turn.get("startedAt")
                if cutoff is not None and (not stamp or stamp > cutoff):
                    continue
                key = item.get("id") or turn["id"]
                if key in seen:
                    continue
                seen.add(key)
                text = "\n".join(
                    c["text"] for c in item["content"] if c.get("type") == "text"
                ).strip()
                if (
                    not text
                    or len(text) > MAX_MESSAGE
                    or "\x00" in text
                    or SECRET.search(text)
                    or re.search(r"(?i)bearer\s+[a-z0-9._=-]{10,}|://\S+:\S+@", text)
                ):
                    omitted += 1
                    continue
                messages.append(dict(id=key, turn=turn["id"], text=text, stamp=stamp))
        cursor = page.get("nextCursor")
        if not cursor or len(messages) >= 24:
            break
    if not messages:
        raise Problem("這個對話沒有可匯入的使用者文字。過長、含疑似密鑰或只有附件的訊息會略過。")
    return dict(
        thread=tid, messages=messages[:24], omitted=omitted, more=bool(cursor or len(messages) > 24)
    )


def message_label(message):
    if message["stamp"]:
        return datetime.fromtimestamp(message["stamp"]).strftime("%m/%d %H:%M")
    return "使用者"


def compose(source, selected=None):
    """Return a small chronological extract. Store provenance, never the rest of the chat."""
    chosen = []
    length = 0
    for item in source["messages"]:
        if selected is not None and item["id"] not in selected:
            continue
        if selected is None and len(chosen) == 8:
            break
        line = "〔" + message_label(item) + "〕 " + item["text"]
        if length + len(line) + 2 > MAX_IMPORT:
            if selected is not None:
                raise Problem("選取內容過長，請減少勾選的訊息。")
            break
        chosen.append((item, line))
        length += len(line) + 2
    if not chosen:
        raise Problem("請至少選一則使用者訊息。")
    chosen.reverse()
    text = "\n\n".join(line for _, line in chosen)
    meta = dict(
        thread=source["thread"],
        ids=[i["id"] for i, _ in chosen],
        turns=list(dict.fromkeys(i["turn"] for i, _ in chosen)),
        partial=bool(source["omitted"] or source["more"] or len(chosen) < len(source["messages"])),
    )
    return text, meta

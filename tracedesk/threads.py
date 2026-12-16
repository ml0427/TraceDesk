"""Bounded read-only imports of real user messages from a local Codex thread."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from .files import SECRET, Problem

ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
LINK = "codex://threads/"
MAX_MESSAGE = 5500
MAX_IMPORT = 5700
RECENT_MESSAGES = 8
QUOTE_PAGES = 48
MAX_CONTEXT = 12000
MAX_CONVERSATION = 2_000_000
MAX_MANUAL_MESSAGES = 1200
_SENSITIVE = re.compile(
    r"(?i)bearer\s+[a-z0-9._=-]{10,}|://\S+:\S+@"
    r"|(?:api[_-]?key|password|access_token|client_secret|secret_key|auth_token)\s*['\"]?\s*[:=]\s*['\"]?\S{8,}"
)


_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_PRIVATE = re.compile(
    r"(?<![a-z0-9])[a-z][1289]\d{8}(?![a-z0-9])"
    r"|(?<!\d)(?:0|\+?886[ -]?)9\d{2}[ -]?\d{3}[ -]?\d{3}(?!\d)"
    r"|[a-z0-9._%+-]{1,64}@[a-z0-9.-]{1,253}\.[a-z]{2,63}"
    r"|-----BEGIN [A-Z0-9 ]*CERTIFICATE-----"
    r"|\b(?:Bearer|Authorization\s*:\s*Basic)\s+[a-z0-9+/_.=-]{8,}"
    r"|\beyJ[\w-]{6,}\.eyJ[\w-]{6,}\.[\w-]+"
    r"""|(?:password|passwd|api[_-]?key|token|client[_-]?secret|secret[_-]?key"""
    r"""|密碼|權杖|金鑰)["']?\s*(?::|=(?!=|>))\s*["']?[a-z0-9+/_.=-]+""",
    re.IGNORECASE,
)


def invalid_text(value):
    return bool(_INVALID.search(value))


def manual_sensitive(text):
    """Conservative local check before preview or model submission."""
    normalized = unicodedata.normalize("NFKC", text)
    return bool(invalid_text(text) or sensitive_text(normalized) or _PRIVATE.search(normalized))


def sensitive_text(value):
    return bool(SECRET.search(value) or _SENSITIVE.search(value))


def thread_id(value):
    if not isinstance(value, str):
        raise Problem("找不到 Codex 對話識別碼。")
    raw = value.strip().removeprefix(LINK).removesuffix("/")
    if not ID.fullmatch(raw):
        raise Problem("請貼上本機 Codex 對話連結，例如 codex://threads/…")
    return raw.lower()


def quote_matches(quote, text):
    """Short replies must stand alone, e.g. 「好」 must not match 「不好」."""
    quote = quote.strip()
    return bool(quote) and (quote == text.strip() if len(quote) <= 4 else quote in text)


def read_turns(rpc, thread, cutoff=None, *, quotes=None):
    """No resume, tool output, conversation summary, attachments or assistant text."""
    tid = thread_id(thread)
    info = rpc("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
    if info.get("id") != tid:
        raise Problem("來源對話與連結不符。")
    messages = []
    seen = set()
    cursor = None
    cursors = set()
    omitted = 0
    remaining = {quote.strip() for quote in quotes or () if quote.strip()}
    searching = bool(remaining)
    limit = RECENT_MESSAGES if searching else 24
    skipped = False
    for _ in range(QUOTE_PAGES if searching else 4):
        page = rpc(
            "thread/turns/list",
            dict(threadId=tid, itemsView="summary", sortDirection="desc", limit=12, cursor=cursor),
        )
        for turn in page["data"]:
            for item in reversed(turn["items"]):
                if item.get("type") != "userMessage":
                    continue
                stamp = (item.get("startedAtMs") or 0) / 1000 or turn.get("startedAt")
                if not stamp and (searching or cutoff is not None):
                    continue
                if cutoff is not None and stamp > cutoff:
                    continue
                key = item.get("id") or turn["id"]
                if key in seen:
                    continue
                seen.add(key)
                text = "\n".join(
                    c["text"] for c in item["content"] if c.get("type") == "text"
                ).strip()
                if not text or len(text) > MAX_MESSAGE or "\x00" in text or sensitive_text(text):
                    omitted += 1
                    continue
                # Only retain recent context and the newest source of each quote.
                # The app-server receives only the thread ID and pagination details.
                hits = {q for q in remaining if quote_matches(q, text)}
                remaining.difference_update(hits)
                if len(messages) < limit or hits:
                    messages.append(dict(id=key, turn=turn["id"], text=text, stamp=stamp))
                else:
                    skipped = True
        cursor = page.get("nextCursor")
        if not cursor or cursor in cursors or (not remaining and len(messages) >= limit):
            break
        cursors.add(cursor)
    if not messages:
        raise Problem("這個對話沒有可匯入的使用者文字。過長、含疑似密鑰或只有附件的訊息會略過。")
    return dict(thread=tid, messages=messages, omitted=omitted, more=bool(cursor or skipped))


def _final_context(item, turn):
    # Never recover hidden text, interrupted responses or async updates.
    moderation = item.get("moderation") or {}
    if (
        turn.get("status", "completed") != "completed"
        or item.get("delivery") == "async"
        or moderation.get("moderated")
        or (moderation.get("display") or {}).get("mode") in ("block", "hide")
    ):
        return ""
    raw = item.get("text")
    if not isinstance(raw, str) or len(raw) > MAX_CONTEXT:
        return ""
    if not manual_sensitive(raw):
        return raw.strip()
    # Only salvage explanations around self-contained inline assignments.
    # Omit the entire reply for keys, personal data or multi-line matches.
    normalized = unicodedata.normalize("NFKC", raw)
    if invalid_text(raw) or sensitive_text(normalized) or "-----BEGIN" in normalized:
        return ""
    matches = list(_PRIVATE.finditer(normalized))
    if not matches or any(
        not re.fullmatch(r"""[\w-]+["']?[ \t]*=[ \t]*["']?[a-zA-Z0-9+/_.=-]+""", m[0])
        for m in matches
    ):
        return ""
    lines = raw.splitlines()
    retained = [line for line in lines if not manual_sensitive(line)]
    if len(retained) == len(lines) or not any(line.strip() for line in retained):
        return ""
    context = "\n".join(
        "〔已隱藏含敏感內容的一行〕" if manual_sensitive(line) else line for line in lines
    ).strip()
    return context if len(context) <= MAX_CONTEXT and not manual_sensitive(context) else ""


def read_conversation(rpc, thread, *, control=None):
    """Read full turns locally, projecting only user text and preceding replies.

    Walking backward makes the newest user item the next recipient of an older
    final reply, even at page boundaries. Every user item ends that pairing,
    including omitted items. AI text never enters the user's text or metadata.
    """
    tid = thread_id(thread)
    if control:
        control.check()
    info = rpc("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
    if info.get("id") != tid:
        raise Problem("來源對話與連結不符。")

    messages = []
    seen_users = set()
    seen_turns = set()
    cursors = set()
    cursor = pending = None
    omitted = context_omitted = 0
    room = MAX_CONVERSATION
    limited = incomplete = False
    for _ in range(QUOTE_PAGES):
        if control:
            control.check()
        # The summary view can omit follow-up user messages in the same turn.
        page = rpc(
            "thread/turns/list",
            dict(threadId=tid, itemsView="full", sortDirection="desc", limit=12, cursor=cursor),
        )
        if control:
            control.check()
        for turn in page["data"]:
            if turn["id"] in seen_turns:
                continue
            seen_turns.add(turn["id"])
            if turn.get("itemsView", "full") != "full":
                # A legacy server may have collapsed intermediate user messages.
                # Keep the visible requests, but do not pair them across that gap.
                incomplete = True
                pending = None
            for i, item in enumerate(reversed(turn["items"])):
                kind = item.get("type")
                if kind == "agentMessage" and pending is not None:
                    # Legacy providers omit phase. Only consider the final item
                    # in that case; partial answers and commentary never qualify.
                    phase = item.get("phase")
                    if phase != "final_answer" and not (phase is None and i == 0):
                        continue
                    context = _final_context(item, turn)
                    if context and len(context) <= room:
                        pending["context"] = context
                        room -= len(context)
                    else:
                        context_omitted += 1
                    pending = None
                if kind != "userMessage":
                    continue
                pending = None
                key = item["id"]
                if key in seen_users:
                    continue
                seen_users.add(key)
                raw = "\n".join(c["text"] for c in item["content"] if c.get("type") == "text")
                if len(raw) > MAX_MESSAGE or manual_sensitive(raw) or not (text := raw.strip()):
                    omitted += 1
                    continue
                if len(messages) >= MAX_MANUAL_MESSAGES or len(text) > room:
                    limited = True
                    break
                stamp = (item.get("startedAtMs") or 0) / 1000 or turn.get("startedAt")
                pending = dict(id=key, turn=turn["id"], text=text, stamp=stamp)
                messages.append(pending)
                room -= len(text)
            if turn.get("itemsView", "full") != "full":
                pending = None
            if limited:
                break
        cursor = page.get("nextCursor")
        del page
        if limited or not cursor or cursor in cursors:
            break
        cursors.add(cursor)
    if not messages:
        raise Problem("這個對話沒有可匯入的使用者文字。過長、敏感或只有附件的訊息會略過。")
    return dict(
        thread=tid,
        messages=messages,
        omitted=omitted,
        context_omitted=context_omitted,
        more=bool(cursor or limited or incomplete),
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
        if selected is None and len(chosen) == RECENT_MESSAGES:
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

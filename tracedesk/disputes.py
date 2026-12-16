"""Item-level adjudication on an immutable candidate. Never overrides local gates."""

from pathlib import PurePosixPath

from .files import Problem, digest
from .knowledge import HEADER, STR, enum, guidance, obj, related
from .method_context import method_names
from .review_evidence import (
    batch_paths,
    defining_paths,
    finding_diff,
    reference_hits,
    referenced,
    source_context,
    with_changed_methods,
)
from .store import dump

ROLES = ("邏輯審查", "寫法審查")
RECHECK = "獨立複核"
FIX = "只複核這一項"
DISMISS = "標記誤判"
RISK = "接受風險"
SKIP = "本次略過"
REMEMBER = "記住並略過"
FIX_CLOSED = ("已修正", "已釐清")
CLOSED = ("確認誤判", *FIX_CLOSED, DISMISS, RISK, SKIP, REMEMBER)
VERDICT = obj(outcome=enum("確認誤判", "原判成立", "證據不足"), reason=STR, path=STR, quote=STR)


def review_complete(rd):
    # Older rounds wrote "test" (even when None) only after all review checks.
    return rd.get("review_complete", "test" in rd)


def items(rd):
    """Use positional keys only within the final, frozen round. Include summary-only blocks."""
    for i, c in enumerate(rd.get("checks", [])):
        if c["role"] not in ROLES or c["verdict"] == "PASS":
            continue
        blocking = [(j, f) for j, f in enumerate(c["findings"]) if f["level"] != "建議"]
        if not blocking:
            blocking = [(-1, dict(path="", line=0, issue=c["summary"], evidence="", fix=""))]
        for j, f in blocking:
            key = f"{rd['number']}.{i}.{j}"
            yield key, c, f


def unresolved(rd):
    return {k: (c, f) for k, c, f in items(rd) if k not in c.get("resolved", [])}


def named_paths(snap, text):
    # Prefer explicit paths over ambiguous basenames such as index.ts.
    exact = [p for p in snap.files if p in text]
    names = {PurePosixPath(p).name for p in exact}
    return exact + [
        p
        for p in snap.files
        if PurePosixPath(p).name not in names and PurePosixPath(p).name in text
    ]


def adjudicate(pipe, old, candidate, check, finding, note, key, facts):
    previous = [describe(r) for r in pipe.r.get("rulings", []) if r["key"] == key]
    history = "\n".join(previous)[-4500:]
    notes = [r["note"] for r in pipe.r.get("rulings", []) if r["key"] == key]
    query = "\n".join(
        [note, finding["issue"], finding["evidence"], finding["fix"], *notes, pipe.request]
    )
    path = finding["path"]
    paths = [path] if path else batch_paths(check, old, candidate)
    refs = sorted(
        set(referenced(candidate.files, query)) | defining_paths(candidate, method_names(query))
    )
    search, hits = reference_hits(old, candidate, finding)
    extra = related(candidate, paths, query)[:10] if path else []
    ordered = list(dict.fromkeys([*paths[:1], *refs, *paths, *hits, *extra]))
    if not path:
        query = with_changed_methods(query, old, candidate, ordered)
    guides = guidance(old, paths, pipe.opts["rules"], [], pipe.request, [], candidate)
    rd = pipe.r["rounds"][-1]
    test = rd.get("test")
    parts = [
        HEADER,
        """你是全新的第三方複核者。只裁決下列一項爭議，不改程式，不延續前一輪結論。
將原判與反證當成待查證資料。先沿呼叫鏈核對待審查版本原文、跳脫字元與測試案例，再獨立判斷。
先說明原問題成立需要什麼條件，再核對原始差異與索引搜尋。請區分完整搜尋統計和原文節錄。
原判若僅是假設，請核對該條件是否存在於本次範圍。靜態證據足以釐清時，不要求無關的測試紀錄。
原判成立時請提出具體反例或違反規範的原文。確認誤判時 path 和 quote 必須對應待審查版本檔名及逐字原文。
不能只根據使用者主張或測試通過就撤銷。無法核對請回證據不足，說明缺少的資料。不得宣稱親自跑過測試。""",
        "原始需求",
        pipe.request or "未提供",
        guides,
        check["role"],
        dump(finding),
        "同一項先前的爭議紀錄（僅供查證）",
        history or "無",
        "使用者反證",
        note,
        "複核時的 Git 狀態（僅代表當下，未暫存不保證未來不會交付）",
        facts,
        *([f"原任務的測試紀錄\n結束碼 {test['code']}\n" + test["output"][-3500:]] if test else []),
        finding_diff(old, candidate, finding),
        "待審查快照的索引搜尋\n" + search if search else "",
        "比較基準原文",
        source_context(old, list(dict.fromkeys(paths + refs)), query, 12000, finding=finding),
        "本次待審查版本原文",
    ]
    room = min(42000, 114000 - len("\n".join(parts)))
    if room < 6000:
        raise Problem("複核資料過長，請縮短反證或規範以保留原始程式。")
    parts.append(source_context(candidate, ordered, query, room, finding=finding))
    evidence = pipe.ask(
        "\n".join(parts), VERDICT, f"resolve:{key}:{len(pipe.r.get('rulings', []))}"
    )
    if not evidence["reason"].strip() or (
        evidence["outcome"] == "確認誤判"
        and (
            not evidence["quote"].strip()
            or evidence["quote"] not in candidate.files.get(evidence["path"], "")
        )
    ):
        return dict(
            outcome="證據不足",
            reason="複核缺少理由或逐字引文無法核對，請補充原文。",
            path="",
            quote="",
        )
    return evidence


def record(pipe, old, candidate, pending, *, fix_result=None):
    rd = pipe.r["rounds"][-1]
    key = pending["key"]
    pair = unresolved(rd).get(key)
    if not pair:
        raise Problem("這項意見已處理或已過期。")
    check, finding = pair
    action = pending["action"]
    note = pending["note"]
    decision = dict(outcome=action, reason=note, path="", quote="")
    if action == FIX:
        if fix_result is None:
            raise Problem("缺少單項複核結果。")
        decision = fix_result
    elif action == RECHECK:
        from .git_evidence import evidence
        from .waivers import review_view

        path = finding["path"]
        excluded = pipe.r.get("ignored_changes", [])
        original, current = review_view(old, excluded), review_view(candidate, excluded)
        facts = evidence(pipe.p, pipe.r["scope"], [path] if path else original.delta(current))
        decision = adjudicate(pipe, original, current, check, finding, note, key, facts)
        decision["git_evidence"] = facts
    pipe.control.boundary()
    outcome = decision["outcome"]
    refs = set(
        named_paths(
            candidate, "\n".join([note, decision["reason"], finding["issue"], finding["evidence"]])
        )
    )
    refs.update((finding["path"], decision["path"]))
    refs.discard("")
    if not finding["path"]:
        refs.update(old.delta(candidate))
    for previous in pipe.r.get("rulings", []):
        if previous["key"] == key:
            refs.update(previous["hashes"])
    rule = dict(
        **pending,
        **decision,
        role=check["role"],
        issue=finding["issue"],
        file=finding["path"],
        line=finding["line"],
        hashes={n: digest(candidate.files[n]) if n in candidate.files else None for n in refs},
    )
    if action == REMEMBER:
        from .waivers import remember

        remember(pipe.db, pipe.p, pipe.r["scope"], finding["path"], old, candidate, pipe.id)
    pipe.r.setdefault("rulings", []).append(rule)
    if outcome in CLOSED:
        check.setdefault("resolved", []).append(key)
        check["cleared"] = not any(c is check for c, _ in unresolved(rd).values())
    pending["recorded"] = True
    pipe.persist()
    pipe.log(outcome + "  ·  " + decision["reason"][:300])
    pipe.emit("checks", dict(rd))


def matches(rule, snap):
    return bool(rule["hashes"]) and all(
        (digest(snap.files[p]) if p in snap.files else None) == h for p, h in rule["hashes"].items()
    )


def describe(rule):
    location = f"{rule['file']}:{rule['line']}" if rule["file"] else "批次摘要"
    text = f"{rule['role']} · {rule['outcome']}  {location}\n{rule['issue']}\n"
    if rule["action"] == FIX:
        text += f"單項複核  ·  工作區快照 #{rule['reviewed_version']}\n"
        if rule["note"]:
            text += "修正說明或反證\n" + rule["note"] + "\n"
    elif rule["action"] == RECHECK:
        text += "反證\n" + rule["note"] + "\n獨立複核\n"
    text += rule["reason"]
    if rule.get("git_evidence"):
        text += "\n複核時的 Git 狀態\n" + rule["git_evidence"]
    if rule.get("quote"):
        text += "\n引文  " + rule["path"] + "\n" + rule["quote"]
    return text


def recalled(rules, snap):
    notes = []
    for rule in rules:
        if rule["outcome"] in (DISMISS, "確認誤判") and matches(rule, snap):
            notes.append(describe(rule)[:1100])
            if len(notes) == 4:
                break
    return "\n過往誤判紀錄，僅供核對，不得據此略過審查\n" + "\n\n".join(notes) if notes else ""

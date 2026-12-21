"""Item-level adjudication on an immutable candidate. Never overrides local gates."""

from pathlib import PurePosixPath

from .activity import path_list
from .files import Problem, digest
from .knowledge import FIRST_REVIEW, HEADER, guidance, related
from .method_context import method_names
from .recheck_policy import RECHECK_GUIDE, checked_decision, decision_schema, original_requirements
from .reference_check import missing_references, source_lookup
from .requirements import supporting_quotes
from .review_evidence import (
    batch_paths,
    defining_paths,
    finding_diff,
    reference_hits,
    referenced,
    related_diffs,
    source_context,
    with_changed_methods,
)
from .rule_context import format_shared_rules, manifest_paths
from .store import dump
from .waivers import review_view

ROLES = ("邏輯審查", "寫法審查")
RECHECK = "獨立複核"
FIX = "只複核這一項"
CONFIRM = "確認符合需求"
DISMISS = "標記誤判"
RISK = "接受風險"
SKIP = "本次略過"
REMEMBER = "記住並略過"
FIX_CLOSED = ("已修正", "已釐清")
LIMITED = "查證受限"
CLOSED = ("確認誤判", *FIX_CLOSED, CONFIRM, DISMISS, RISK, SKIP, REMEMBER, LIMITED)
VERDICT = decision_schema("確認誤判", "原判成立", "證據不足", LIMITED)


ITEMS_DONE = "單項複核完成"
WAITING = "待確認"
ACTION_STATES = ("需處理", WAITING)


def classify(check, paths, old, new):
    """Require a reviewable location and evidence. Missing evidence is a question."""
    invalid = False
    lengths = {}
    for f in check["findings"]:
        path = f["path"]
        if path in paths and path not in lengths:
            lengths[path] = max(len(s.files.get(path, "").splitlines()) for s in (old, new))
        if (
            f["path"] not in paths
            or not 1 <= f["line"] <= lengths[path]
            or not all(f[k].strip() for k in ("issue", "evidence", "fix"))
        ):
            invalid = True
            # Never let an invented path select a different file when disputed.
            if f["path"] not in paths:
                f["path"] = ""
                f["line"] = 0
            f["level"] = WAITING
            f["issue"] = f["issue"].strip() or check["summary"]
    if invalid:
        check["summary"] = "有無法核對的問題位置或證據。" + check["summary"]
    levels = {f["level"] for f in check["findings"]}
    if "阻擋" in levels:
        check["verdict"] = "BLOCK"
    elif WAITING in levels:
        check["verdict"] = "UNCERTAIN"
    # Keep summary-only concerns actionable, including legacy batches.


def latest_rulings(rules):
    # Some legacy reports have no positional key. Never merge them by issue text.
    return {r.get("key", i): r for i, r in enumerate(rules)}


def item_level(check, finding, latest=None):
    if latest and latest["outcome"] == "證據不足":
        return WAITING
    return finding.get("level") or ("阻擋" if check["verdict"] == "BLOCK" else WAITING)


def open_levels(rd, rules=()):
    """Resolved errors cannot make a remaining question look like a confirmed error."""
    latest = latest_rulings(rules)
    levels = {}
    for key, (check, finding) in unresolved(rd).items():
        level = item_level(check, finding, latest.get(key))
        levels.setdefault(check["role"], set()).add(level)
    return levels


def only_questions(result):
    rd = (result.get("rounds") or [{}])[-1]
    if result.get("missing_pins") or (rd.get("test") and rd["test"]["code"]):
        return False
    levels = open_levels(rd, result.get("rulings", []))
    return bool(levels) and all(values == {WAITING} for values in levels.values())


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


def item_numbers(rd):
    return {key: i for i, (key, _, _) in enumerate(items(rd), 1)}


def unresolved(rd):
    return {k: (c, f) for k, c, f in items(rd) if k not in c.get("resolved", [])}


def display_state(state):
    # Older records use the same intermediate state as new item-only reviews.
    return "待結案" if state == ITEMS_DONE else state


def can_close_items(run):
    """Only the original findings are closed. No claim is made about a whole revision."""
    if run["state"] != ITEMS_DONE or not run.get("target"):
        return False
    result = run["result"]
    rd = (result.get("rounds") or [{}])[-1]
    if (
        (run["mode"], result.get("scope", {}).get("kind"))
        not in (("審查變更", "workspace"), ("審查提交", "range"))
        or not review_complete(rd)
        or rd.get("target") != run["target"]
        or rd.get("ok")
        or result.get("passed")
        or result.get("pending")
        or result.get("fix_queue")
        or result.get("fix_total")
        or result.get("missing_pins")
        or (rd.get("test") and rd["test"]["code"])
        or not set(ROLES).issubset(c["role"] for c in rd.get("checks", []))
    ):
        return False
    latest = latest_rulings(result.get("rulings", []))
    keys = item_numbers(rd)
    return (
        bool(keys)
        and not unresolved(rd)
        and all(latest.get(key, {}).get("outcome") in CLOSED for key in keys)
    )


def named_paths(snap, text):
    # Prefer explicit paths over ambiguous basenames such as index.ts.
    exact = [p for p in snap.files if p in text]
    names = {PurePosixPath(p).name for p in exact}
    return exact + [
        p
        for p in snap.files
        if PurePosixPath(p).name not in names and PurePosixPath(p).name in text
    ]


def review_history(prior, *, target=None, limit=5000):
    """Keep same-item user clarifications even when the evidence version changes."""
    notes = []
    judgments = []
    for rule in prior:
        note = (rule.get("note") or "").strip()
        if note and rule["action"] in (FIX, RECHECK):
            notes.append(note)
        if rule["action"] == FIX and rule.get("fix_target", "workspace") != target:
            continue
        judgments.append(describe(rule | {"note": ""}))
    parts = []
    if notes:
        # Scope clarifications must not get pushed out by long, repeated model verdicts.
        recent = []
        remaining = 6000
        for note in dict.fromkeys(reversed(notes)):
            if len(note) > remaining:
                break
            recent.append(note)
            remaining -= len(note) + 2
        text = "\n\n".join(reversed(recent))
        parts.append(
            "同一項先前的使用者說明（由舊到新，可能來自其他版本）\n"
            "僅用來釐清原問題指的是哪個對象、前提與範圍。"
            "說明內的程式、測試與建議結論不能當成本次版本的證據，請核對本次原文。\n" + text
        )
    if judgments:
        parts.append("可供參考的先前裁決（不得沿用結論）\n" + "\n".join(judgments)[-limit:])
    return "\n".join(parts)


def adjudicate(
    pipe, old, candidate, check, finding, note, key, facts, *, activity=None, lookup_reason=""
):
    prior = [r for r in pipe.r.get("rulings", []) if r["key"] == key]
    history = review_history(prior, limit=4500)
    notes = [r["note"] for r in prior]
    query = "\n".join(
        [
            note,
            finding.get("reference_request", ""),
            lookup_reason,
            finding["issue"],
            finding["evidence"],
            finding["fix"],
            finding.get("question", ""),
            finding.get("action", ""),
            *notes,
            pipe.request,
        ]
    )
    path = finding["path"]
    paths = [path] if path else batch_paths(check, old, candidate)
    prepared = getattr(pipe, "item_references", {}).get(key)
    partial = pipe.r.get("scope", {}).get("kind") == "workspace"
    rules = pipe.r.get("shared_rules", [])
    selected = prepared[1] if prepared is not None else paths
    shared = format_shared_rules(rules, old, candidate, selected, partial=partial)
    if partial and rules:
        # Added ancestor manifests provide bounded evidence only. Do not let
        # related() turn them into generic source excerpts or allowable quotes.
        hints = set(manifest_paths(selected, old.files, candidate.files)).difference(selected)
        old, candidate = review_view(old, hints), review_view(candidate, hints)
    refs = sorted(
        set(referenced(candidate.files, query)) | defining_paths(candidate, method_names(query))
    )
    # Workspace rechecks have already searched the eligible frozen snapshots.
    # Commit ranges still carry both full snapshots here.
    search, hits = prepared or reference_hits(
        old,
        candidate,
        finding,
        query="\n".join([note, lookup_reason, *notes]),
        limit=20000 if lookup_reason else 7000,
        check=pipe.control.check if hasattr(pipe, "control") else lambda: None,
    )
    extra = related(candidate, paths, query)[:10] if path else []
    ordered = list(dict.fromkeys([*paths[:1], *refs, *paths, *hits, *extra]))
    if not path:
        query = with_changed_methods(query, old, candidate, ordered)
    guides = guidance(old, paths, pipe.opts["rules"], [], pipe.request, [], candidate)
    guides += shared
    rd = pipe.r["rounds"][-1]
    test = rd.get("test")
    before = source_context(old, list(dict.fromkeys(paths + refs)), query, 12000, finding=finding)
    parts = [
        HEADER,
        FIRST_REVIEW if pipe.r.get("scope", {}).get("first_review") else "",
        """你是全新的第三方複核者。只裁決下列一項爭議，不改程式，不延續前一輪結論。
將原判與反證當成待查證資料。先沿呼叫鏈核對待審查版本原文、跳脫字元與測試案例，再獨立判斷。
先說明原問題成立需要什麼條件，再核對原始差異與索引搜尋。請區分完整搜尋統計和原文節錄。
先查核所列的兩版引用與實際使用處，不要求使用者重新列出已提供的呼叫端。
原判若僅是假設，請核對該條件是否存在於本次範圍。靜態證據足以釐清時，不要求無關的測試紀錄。
原判成立或確認誤判時，path 和 quote 必須對應待審查版本檔名及逐字原文。
reason 先用白話交代對使用者的影響及實際依據。若只是缺少需求，列出要確認的一個問題，不推論程式一定有錯。
原問題若只是未看到實作，請先核對本次補上的欄位、呼叫與方法。沒有具體錯誤且只剩靜態查證限制時回查證受限，說明核對範圍，不要求使用者補程式或測試。
不能只根據使用者主張或測試通過就撤銷。已有具體錯誤仍無法核對，或仍需確認業務選擇時回證據不足。不得宣稱親自跑過測試。""",
        RECHECK_GUIDE,
        "原始需求",
        pipe.request or "未提供",
        supporting_quotes(pipe.r.get("imported"), finding),
        guides,
        check["role"],
        dump(finding),
        "同一項先前的爭議紀錄（僅供查證）",
        history or "無",
        "使用者補充（可留空，不影響獨立查證）",
        note or "無",
        "複核時的 Git 狀態（僅代表當下，未暫存不保證未來不會交付）",
        facts,
        *([f"原任務的測試紀錄\n結束碼 {test['code']}\n" + test["output"][-3500:]] if test else []),
        finding_diff(old, candidate, finding),
        related_diffs(old, candidate, ordered[1:], query),
        "上次待查原因（只供定位，請依本次統計及逐字原文重新核對）\n" + lookup_reason
        if lookup_reason
        else "",
        "原審查快照的索引搜尋（僅代表當時兩版的核准範圍）\n" + search if search else "",
        "比較基準原文",
        before,
        "本次待審查版本原文",
    ]
    room = min(42000, 114000 - len("\n".join(parts)))
    if room < 6000:
        raise Problem("複核資料過長，請縮短反證或規範以保留原始程式。")
    after = source_context(candidate, ordered, query, room, finding=finding)
    parts.append(after)
    if activity:
        activity.scope = (
            f"原審查快照節錄（含標題）　比較基準 {len(before):,} 字、待審查版本 {len(after):,} 字。"
            f"候選檔案（不代表已逐檔查閱）　{path_list(ordered)}"
        )
    evidence = pipe.ask(
        "\n".join(parts), VERDICT, f"resolve:{key}:{len(pipe.r.get('rulings', []))}"
    )

    def cited(name, quote):
        return (
            name in ordered
            and quote.strip()
            and quote in candidate.files.get(name, "")
            and (quote in after or quote in search)
        )

    rules_snapshot = candidate if pipe.r.get("scope", {}).get("first_review") else old
    return checked_decision(
        evidence, cited=cited, requirements=original_requirements(pipe, rules_snapshot, paths)
    )


def record(pipe, old, candidate, pending, *, activity, fix_result=None, scope=None):
    rd = pipe.r["rounds"][-1]
    key = pending["key"]
    pair = unresolved(rd).get(key)
    if not pair:
        raise Problem("這項意見已處理或已過期。")
    check, finding = pair
    action = pending["action"]
    verification = pending
    note = pending["note"]
    decision = dict(outcome=action, reason=note, path="", quote="")
    if action == FIX:
        if fix_result is None:
            raise Problem("缺少單項複核結果。")
        decision = fix_result
    elif action == RECHECK:
        from .git_evidence import evidence

        path = finding["path"]
        excluded = pipe.r.get("ignored_changes", [])
        original, current = review_view(old, excluded), review_view(candidate, excluded)
        if pending.get("original_snapshot"):
            facts = "只核對原審查快照，不推論目前工作區的提交或暫存狀態。"
        else:
            facts = evidence(pipe.p, scope, [path] if path else original.delta(current))
        decision = adjudicate(
            pipe, original, current, check, finding, note, key, facts, activity=activity
        )
        if path and missing_references(decision):
            pipe.log("補查引用  ·  原審查快照")
            reason = decision["reason"][:1800]
            verification = pending | {"lookup_reason": reason}
            paths, verified = pipe.verify_item(verification)
            if verified != scope:
                raise Problem("複核期間工作分支已變動，請重試這一項。")
            if paths is not None:
                old = pipe.db.snapshot(pipe.run["parent"], paths=paths)
                candidate = pipe.db.snapshot(pipe.run["target"], paths=paths)
                original, current = review_view(old, excluded), review_view(candidate, excluded)
            decision = adjudicate(
                pipe,
                original,
                current,
                check,
                finding,
                note,
                key,
                facts,
                activity=activity,
                lookup_reason=reason,
            )
        decision = dict(decision, git_evidence=facts)
        if pending.get("original_snapshot"):
            decision["review_branch"] = (
                scope.get("target_branch") or scope.get("branch", "")
                if scope["kind"] == "range"
                else scope.get("unborn_branch") or scope.get("head", "")
            )
            decision["review_head"] = scope.get("end") or scope.get("tip", "")
    # check_one has already crossed its last pause point and reread the live files.
    if action != FIX:
        # Pause can last longer than the model call. Verify after resuming.
        pipe.control.boundary()
        if pipe.verify_item(verification)[1] != scope:
            raise Problem("複核期間工作分支已變動，請重試這一項。")
    pipe.control.check()
    outcome = decision["outcome"]
    if outcome == LIMITED:
        # A coverage note can retire a source lookup, never a concrete
        # regression, a missing lock, or a decision about business policy.
        if not source_lookup(finding):
            decision["outcome"] = outcome = "證據不足"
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

        remember(pipe.db, pipe.p, scope, finding["path"], old, candidate, pipe.id)
    pipe.r.setdefault("rulings", []).append(rule)
    if outcome in CLOSED:
        check.setdefault("resolved", []).append(key)
        check["cleared"] = not any(c is check for c, _ in unresolved(rd).values())
    pending["recorded"] = True
    activity.finish(outcome, decision["reason"])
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
        target = rule.get("fix_target", "workspace")
        source = "工作區" if target == "workspace" else "提交 " + target + " "
        text += f"單項複核  ·  {source}快照 #{rule['reviewed_version']}\n"
        if rule["note"]:
            text += "修正說明或反證\n" + rule["note"] + "\n"
    elif rule["action"] == RECHECK and rule["note"]:
        text += "反證\n" + rule["note"] + "\n獨立複核\n"
    elif version := rule.get("decision_version"):
        text += f"依單項複核快照 #{version} 處理\n"
    if branch := rule.get("review_branch"):
        oid = rule.get("review_head", "")
        text += f"核對分支　{branch}" + (f"　{oid}" if oid else "") + "\n"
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

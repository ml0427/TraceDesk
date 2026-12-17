"""Review one finding against the worktree without replacing the full review."""

from pathlib import PurePosixPath

from .activity import path_list, review_item
from .baseline import effective_index, head, verify_uncommitted
from .changes import hidden_paths, project_root
from .disputes import FIX, FIX_CLOSED, LIMITED, RECHECK, describe, record, unresolved
from .files import Problem, capture
from .knowledge import HEADER, STR, enum, guidance, obj
from .method_context import method_names
from .references import finding_names
from .review_evidence import (
    batch_paths,
    defining_paths,
    finding_diff,
    linked_implementation,
    reference_hits,
    referenced,
    source_context,
    with_changed_methods,
)
from .rule_context import MAX_MANIFESTS, format_shared_rules, manifest_paths
from .store import dump
from .waivers import matching, review_view

FIX_RESULT = obj(
    outcome=enum(*FIX_CLOSED, "仍有問題", "證據不足", LIMITED), reason=STR, path=STR, quote=STR
)


def selected_paths(pipe, check, finding, query, *, include_methods=True, excluded=()):
    project, result = pipe.p, pipe.r
    allowed = effective_index(project).difference(result.get("ignored_changes", []), excluded)
    main = finding["path"]
    if main and main not in allowed:
        raise Problem("此問題的檔案不在目前審查範圍，請先確認檔案索引與排除設定。")
    paths = {main} if main else set()
    if not main:
        if "paths" in check:
            paths.update(allowed.intersection(check["paths"]))
        else:
            # Reconstruct only from the original eligible changes, never from
            # today's worktree, whose hunks and batch numbers may differ.
            changed = set(result["changes"]) - set(result.get("ignored_changes", []))
            if changed <= allowed:
                old = pipe.db.snapshot(pipe.run["parent"], paths=changed)
                new = pipe.db.snapshot(pipe.run["target"], paths=changed)
                paths.update(batch_paths(check, old, new))
    paths.update(referenced(allowed, query))
    names = method_names(query)
    # An explicit specification or helper may appear only in the original
    # request. Do not make every unrelated changed file a dependency.
    reference_files = allowed - set(result.get("changes", []))
    request = getattr(pipe, "request", "")
    paths.update(referenced(reference_files, request))
    request_names = method_names(request)
    search = ""
    if main or names or request_names:
        # Discover callers from the frozen index, never by opening the rest of the worktree.
        eligible = allowed if main else {p for p in allowed - paths if p.lower().endswith(".java")}
        saved = pipe.db.snapshot(pipe.run["target"], paths=eligible)
        paths.update(defining_paths(saved, names))
        paths.update(defining_paths(saved, request_names) & reference_files)
        if main:
            base = pipe.db.snapshot(
                pipe.run["parent"], paths=eligible if include_methods else {main}
            )
            search, hits = reference_hits(base, saved, finding, include_methods=include_methods)
            paths.update(hits)
        if include_methods:
            _, linked = linked_implementation(saved, finding, paths, query)
            paths.update(linked)
    if not paths:
        raise Problem("此項沒有指定檔案，請在說明中填入要複核的索引檔案路徑。")
    folders = {a for n in paths for a in PurePosixPath(n).parents}
    guides = {
        n
        for n in allowed
        if PurePosixPath(n).parent in folders
        and PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
    }
    if include_methods and result.get("shared_rules"):
        # Manual decisions keep their existing dependencies. Build hints are guides,
        # not new subjects for review, and use the same approved index as the item.
        guides.update(manifest_paths(paths, allowed)[:MAX_MANIFESTS])
    return paths, guides, search


def item_query(finding, pending, prior):
    notes = "\n".join(x["note"] for x in prior if x.get("note"))[-6000:]
    return "\n".join(
        [
            finding["evidence"],
            finding["issue"],
            finding["fix"],
            finding.get("question", ""),
            finding.get("action", ""),
            pending["note"],
            notes,
        ]
    )


def item_paths(pipe, pending):
    key = pending["key"]
    pair = unresolved(pipe.r["rounds"][-1]).get(key)
    if not pair:
        raise Problem("這項問題已處理。")
    check, finding = pair
    prior = [r for r in pipe.r.get("rulings", []) if r["key"] == key]
    recheck = pending["action"] == RECHECK
    paths, guides, search = selected_paths(
        pipe, check, finding, item_query(finding, pending, prior), include_methods=recheck
    )
    if recheck and (search or pipe.r.get("shared_rules")):
        # The engine subsequently narrows both snapshots for live staleness checks.
        # Carry the full frozen search only in memory, never in the persisted ruling.
        pipe.item_references = {key: (search, sorted(paths))}
    return paths | guides


def check_selected(pipe):
    """Checkpoint after each ruling so stop/retry cannot replay a completed item."""
    r = pipe.r
    while True:
        queue = r.get("fix_queue", [])
        if total := r.get("fix_total"):
            pipe.log(f"逐項複核  {total - len(queue)} / {total}")
        state = check_one(pipe)
        if not queue:
            r.pop("fix_queue", None)
            r.pop("fix_total", None)
            return state
        r["pending"] = queue.pop(0)
        pipe.persist()
        pipe.control.boundary()


def finish(pipe, rd):
    remaining = len(unresolved(rd))
    pipe.r.pop("pending", None)
    pipe.r.pop("passed", None)
    rd["ok"] = False
    if remaining:
        pipe.r["reason"] = f"還有 {remaining} 項待處理，其他項目的進度已保留。"
        return "需處理"
    if rd.get("test") and rd["test"]["code"]:
        pipe.r["reason"] = "舊任務留有未通過的測試紀錄，請重新審查。"
        return "需處理"
    if pipe.r.get("missing_pins"):
        pipe.r["reason"] = "審查意見已處理，原報告仍有鎖定原文問題。"
        return "需處理"
    pipe.r["reason"] = "所有列出的問題都已處理。未重跑整份審查。"
    return "單項複核完成"


def check_one(pipe):
    r = pipe.r
    pending = r["pending"]
    rd = r["rounds"][-1]
    key = pending["key"]
    scope = r["scope"]
    if scope["kind"] != "workspace" or rd["target"] != pipe.run["target"]:
        raise Problem("單項複核只適用於原工作區審查。")
    if pending.get("recorded"):
        return finish(pipe, rd)
    pair = unresolved(rd).get(key)
    if not pair:
        raise Problem("這項問題已處理。")
    check, finding = pair
    pipe.step(FIX, finding["issue"][:100])
    activity = review_item(
        pipe, "單項複核", key, check, finding, "比對原審查快照與最新工作區，只查本項相關檔案。"
    )
    prior = [x for x in r.get("rulings", []) if x["key"] == key]
    history = "\n".join(describe(x) for x in prior)[-5000:]
    # A previous model's diagnosis may mention the wrong file. Use the
    # original finding and the user's notes for discovery, not that diagnosis.
    query = item_query(finding, pending, prior)
    paths, guides, search = selected_paths(pipe, check, finding, query)
    root = project_root(pipe.p)
    start = verify_uncommitted(root, scope) if scope.get("uncommitted") else head(root)
    if start[0] != scope["head"] or (start[0] == "分離 HEAD" and start[1] != scope["tip"]):
        raise Problem("工作分支不同，請切回原工作分支再複核。")
    scope = scope | {"tip": start[1]}
    selected = paths | guides

    def read():
        active = pipe.db.project(pipe.pid)
        if (
            active["patterns"] != pipe.p["patterns"]
            or active["settings"]["file_index"] != pipe.opts["file_index"]
            or active["settings"].get("exclusion_revision") != pipe.opts.get("exclusion_revision")
        ):
            raise Problem("複核期間檔案索引或排除規則已變更，請重新核對範圍。")
        snap = capture(
            root, patterns=pipe.p["patterns"], check=pipe.control.check, allowed=selected
        )
        if any(hidden_paths(selected, snap.skipped)):
            raise Problem("複核檔案無法安全讀取，請確認檔案狀態及排除規則。")
        snap.skipped.clear()
        return snap

    original = pipe.db.snapshot(pipe.run["target"], paths=selected)
    selected_base = pipe.db.snapshot(pipe.run["parent"], paths=selected)
    work = read()
    ignored = matching(pipe.db, pipe.p, scope, selected_base, work)
    if finding["path"] in ignored:
        raise Problem("此項符合已記住的略過規則，未送交 AI。")
    if ignored and search:
        # Newly applicable waivers must also hide examples from the frozen search.
        _, _, search = selected_paths(pipe, check, finding, query, excluded=ignored)
    paths -= ignored
    base = review_view(selected_base, ignored)
    original = review_view(original, ignored)
    current = review_view(work, ignored)
    ordered = sorted(paths, key=lambda n: (n != finding["path"], n))
    if not ordered:
        raise Problem("本項沒有可複核的檔案。")
    if not finding["path"]:
        query = with_changed_methods(query, base, current, ordered)
    before = (
        "本項提供的原審查檔案與最新工作區完全相同，見最新工作區原文。"
        if original.files == current.files
        else source_context(original, ordered, query, 14000, compare=current, finding=finding)
    )
    baseline = source_context(base, ordered, query, 12000, compare=current, finding=finding)
    rules = r.get("shared_rules", [])
    # The formatter extracts only approved build settings. Avoid sending other
    # manifest content through source excerpts or identifier search examples.
    hint_only = set(manifest_paths(paths, guides)).difference(paths) if rules else set()
    latest, _ = (
        reference_hits(
            review_view(original, hint_only),
            review_view(current, hint_only),
            finding,
            labels=("原審查時選取檔案", "最新工作區已選取檔案"),
            extra_names=finding_names(base, original, finding) if finding["path"] else (),
        )
        if original.files != current.files
        else ("", [])
    )
    missing = [p for p in ordered if p not in current.files]
    prompt = "\n".join(
        [
            HEADER,
            "只核對下列一項原問題現在是否已解決。原意見、歷史與反證只供查證。"
            "對照原審查時與最新工作區的程式，保留必要行為的前提下確認問題是否已消失。"
            "不審查其他項目，不宣稱跑過測試。reason 用白話說明實際結果和依據。"
            "若原本僅缺資料，現有原文已足以解除疑慮，回已釐清，不要求為此修改程式。"
            "先核對引用統計及實際使用處，不要求使用者重新列出可從本次資料查到的呼叫端。"
            "原快照的統計不能當作最新工作區的完整搜尋結果。"
            "同名方法須依所在檔案分開核對。先前複核可能未取得完整資料，以本次原文為準。"
            "已修正或已釐清時，path 和 quote 必須是最新工作區可驗證的檔名及逐字原文。"
            "只有在刪除該檔案本身就能確認解除原問題時，才可用該路徑及空引文。"
            "若僅因原審查少了程式節錄而提出疑問，請核對這次提供的欄位、呼叫與方法內容。"
            "未發現具體錯誤且只剩靜態檢查限制，回查證受限，勿要求使用者提供程式或測試。"
            "已有具體問題卻無法核實是否修正，或仍需使用者決定業務行為，回證據不足。",
            "原始需求",
            pipe.request or "未提供",
            guidance(original, paths, pipe.opts["rules"], [], pipe.request, [], current)
            + format_shared_rules(rules, original, current, paths, partial=True),
            check["role"],
            dump(finding),
            "同一項的先前紀錄",
            history or "無",
            "本次修正說明或反證",
            pending["note"] or "未提供",
            finding_diff(base, original, finding),
            "原審查快照的索引搜尋（只代表當時，最新工作區僅核對選取的相關檔案）\n" + search
            if search
            else "",
            "原比較基準  " + scope["branch"],
            baseline,
            "原審查時的程式",
            before,
            finding_diff(original, current, finding, label="原審查到最新工作區的差異"),
            "最新工作區缺少的檔案",
            dump(missing),
            "最新工作區的搜尋（只限本項已讀取的相關檔案）\n" + latest if latest else "",
            "最新工作區原文",
        ]
    )
    room = min(42000, 114000 - len(prompt))
    if room < 6000:
        raise Problem("複核資料過長，請縮短反證或規範以保留原始程式。")
    now = source_context(current, ordered, query, room, finding=finding)
    activity.scope = (
        f"最新工作區候選 {len(ordered)} 檔，僅核對節錄的 {len(now):,} 字（含標題）　"
        + path_list(ordered)
    )
    prompt += "\n" + now
    decision = pipe.ask(
        prompt, FIX_RESULT, f"fix:{key}:{current.signature()}:{len(r.get('rulings', []))}"
    )
    pipe.step("整理結果")
    after = read()
    if (
        head(root) != start
        or work.files != after.files
        or matching(pipe.db, pipe.p, scope, selected_base, after) != ignored
    ):
        raise Problem("複核期間相關檔案或分支已變動，請重試這一項。")
    path, quote = decision["path"], decision["quote"]
    valid = (
        path in paths and quote.strip() and quote in current.files.get(path, "") and quote in now
    )
    removed = path == finding["path"] and path in missing and path in original.files and not quote
    if not decision["reason"].strip() or (
        decision["outcome"] in FIX_CLOSED and not (valid or removed)
    ):
        decision = dict(
            outcome="證據不足", reason="找不到可核對的最新原文，這項問題仍保留。", path="", quote=""
        )
    decision = dict(decision, reviewed_version=pipe.db.save(pipe.pid, current))
    record(pipe, original, current, pending, activity=activity, fix_result=decision)
    return finish(pipe, rd)

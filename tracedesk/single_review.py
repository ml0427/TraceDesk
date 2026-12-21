"""Review one finding against a commit or worktree without replacing the full review."""

from pathlib import PurePosixPath

from .activity import path_list, review_item
from .baseline import effective_index, verify_uncommitted
from .changes import hidden_paths, project_root
from .disputes import (
    FIX,
    FIX_CLOSED,
    ITEMS_DONE,
    LIMITED,
    RECHECK,
    record,
    review_history,
    unresolved,
)
from .files import Problem, Snapshot, capture
from .knowledge import FIRST_REVIEW, HEADER, guidance
from .method_context import method_names
from .recheck_policy import RECHECK_GUIDE, checked_decision, decision_schema, original_requirements
from .reference_check import missing_references, references_requested
from .references import finding_names
from .requirements import supporting_quotes
from .review_evidence import (
    batch_paths,
    defining_paths,
    finding_diff,
    linked_implementation,
    reference_hits,
    referenced,
    related_diffs,
    source_context,
    with_changed_methods,
)
from .review_targets import verify_target
from .rule_context import MAX_MANIFESTS, format_shared_rules, manifest_paths
from .store import dump
from .waivers import matching, review_view

FIX_RESULT = decision_schema(*FIX_CLOSED, "仍有問題", "證據不足", LIMITED)


def selected_paths(
    pipe, check, finding, query, *, include_methods=True, excluded=(), lookup_reason=""
):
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
            search, hits = reference_hits(
                base,
                saved,
                finding,
                include_methods=include_methods,
                query=query + "\n" + lookup_reason,
                limit=20000 if lookup_reason else 7000,
            )
            paths.update(hits)
        if include_methods:
            _, linked = linked_implementation(saved, finding, paths, query)
            paths.update(linked)
    if not paths:
        raise Problem("此項沒有指定檔案，請在說明中填入要複核的索引檔案路徑。")
    guides = guide_paths(paths, allowed, include_methods and result.get("shared_rules"))
    return paths, guides, search


def guide_paths(paths, allowed, shared):
    folders = {a for n in paths for a in PurePosixPath(n).parents}
    guides = {
        n
        for n in allowed
        if PurePosixPath(n).parent in folders
        and PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
    }
    if shared:
        # Manual decisions keep their existing dependencies. Build hints are guides,
        # not new subjects for review, and use the same approved index as the item.
        guides.update(manifest_paths(paths, allowed)[:MAX_MANIFESTS])
    return guides


def item_query(finding, pending, prior):
    notes = "\n".join(x["note"] for x in prior if x.get("note"))[-6000:]
    return "\n".join(
        [
            pending["note"],
            finding.get("reference_request", ""),
            finding["evidence"],
            finding["issue"],
            finding["fix"],
            finding.get("question", ""),
            finding.get("action", ""),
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
        pipe,
        check,
        finding,
        item_query(finding, pending, prior),
        include_methods=recheck,
        lookup_reason=pending.get("lookup_reason", ""),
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
        pending = r["pending"]
        if pending["action"] == FIX:
            state = check_one(pipe)
        elif pending["action"] == RECHECK and pending.get("original_snapshot"):
            state = pipe.resolve()
        else:
            raise Problem("多項複核版本不符，請重新選擇。")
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
    return ITEMS_DONE


def _subset(snap, paths):
    return Snapshot({p: snap.files[p] for p in sorted(paths) if p in snap.files}, rev=snap.rev)


def check_one(pipe, *, lookup_reason="", activity=None):
    r = pipe.r
    pending = r["pending"]
    rd = r["rounds"][-1]
    key = pending["key"]
    scope = r["scope"]
    target = pending.get("fix_target")
    if (scope["kind"] == "range" and not target) or rd["target"] != pipe.run["target"]:
        raise Problem("單項複核的原審查範圍不符。")
    commit = target if target and target != "workspace" else ""
    source = "所選提交" if commit else "最新工作區"
    if pending.get("recorded"):
        return finish(pipe, rd)
    pair = unresolved(rd).get(key)
    if not pair:
        raise Problem("這項問題已處理。")
    check, finding = pair
    pipe.step(FIX, finding["issue"][:100])
    if activity is None:
        version = f"所選提交 {commit[:10]}" if commit else source
        activity = review_item(
            pipe, "單項複核", key, check, finding, f"比對原審查快照與{version}，只查本項相關檔案。"
        )
    prior = [x for x in r.get("rulings", []) if x["key"] == key]
    history = review_history(prior, target=target or "workspace")
    # A previous model's diagnosis may mention the wrong file. Use the
    # original finding and the user's notes for discovery, not that diagnosis.
    query = item_query(finding, pending, prior)
    root = project_root(pipe.p)
    if scope["kind"] == "range" and pipe.db.manifest(pipe.run["target"])["rev"] != scope["end"]:
        raise Problem("原審查終點與快照不符。")
    if target is None and scope.get("uncommitted"):
        # Queues created before version selection were tied to the original HEAD.
        verify_uncommitted(root, scope)
    start = verify_target(root, scope, commit)

    def verify_selection():
        if verify_target(root, scope, commit) != start:
            raise Problem("複核期間相關檔案或分支已變動，請重試這一項。")

    if not lookup_reason:
        pipe.confirm_item_files(commit, verify_selection)
    paths, guides, search = selected_paths(pipe, check, finding, query)
    if commit:
        pipe.log(f"複核已提交修正  {start[0]} · {commit[:10]}")
    elif scope["kind"] == "workspace":
        scope = scope | {"tip": start[1]}
    # The original review may predate a new caller. Search the approved candidate
    # independently, but keep unrelated files out of persisted item snapshots.
    wide = bool(
        finding["path"]
        and (
            commit
            or lookup_reason
            or references_requested(query)
            or finding["path"].lower().endswith(".rs")
        )
    )
    index = effective_index(pipe.p).difference(r.get("ignored_changes", []))
    added = index.intersection(r.get("item_additions", []))
    rules = r.get("shared_rules", [])
    allowed = index if wide else paths | guides
    if added and not wide:
        allowed.update(added | guide_paths(added, index, rules))
    original_index = pipe.db.snapshot(pipe.run["target"], paths=allowed)
    base_index = pipe.db.snapshot(pipe.run["parent"], paths=allowed)
    labels = (
        ("原審查終點", f"{source}核准索引") if wide else ("原審查時選取檔案", f"{source}已選取檔案")
    )
    hints = (
        {n for n in allowed - paths if PurePosixPath(n).name in ("pom.xml", "package.json")}
        if rules
        else set()
    )
    extra_names = finding_names(base_index, original_index, finding, query)

    def scan(snap, ignored, excerpts=None):
        if not wide and original_index.files == snap.files:
            return "", []
        skip = ignored | hints
        return reference_hits(
            review_view(original_index, skip),
            review_view(snap, skip),
            finding,
            labels=labels,
            extra_names=extra_names,
            query=query + "\n" + lookup_reason,
            limit=20000 if lookup_reason else 9000,
            check=pipe.control.check,
            excerpts=excerpts,
        )

    def read():
        active = pipe.db.project(pipe.pid)
        if (
            active["patterns"] != pipe.p["patterns"]
            or active["settings"]["file_index"] != pipe.opts["file_index"]
            or active["settings"].get("exclusion_revision") != pipe.opts.get("exclusion_revision")
        ):
            raise Problem("複核期間檔案索引或排除規則已變更，請重新核對範圍。")
        snap = capture(
            root,
            ref=commit,
            patterns=pipe.p["patterns"],
            check=pipe.control.check,
            allowed=allowed,
        )
        ignored = set() if commit else matching(pipe.db, pipe.p, scope, base_index, snap)
        return snap, ignored

    work, ignored = read()
    if finding["path"] in ignored:
        raise Problem("此項符合已記住的略過規則，未送交 AI。")
    if ignored and search:
        # Newly applicable waivers must also hide examples from the frozen search.
        _, _, search = selected_paths(pipe, check, finding, query, excluded=ignored)
    excerpts = {}
    latest, hits = scan(work, ignored, excerpts)
    paths -= ignored
    if wide:
        paths.update(hits)
        guides = guide_paths(paths, allowed, rules)
        pipe.log(
            f"引用查證  ·  {source}核准索引內 {len(work.files.keys() - ignored - hints)} 個文字檔"
        )
    # A newly approved implementation may only be named by the repaired caller.
    # Do not forward unrelated new files just because the index was expanded.
    if added - paths:
        links = set()
        for path in sorted(paths - ignored):
            links.update(referenced(added - paths - ignored, work.files.get(path, "")))
        if links:
            paths.update(links)
            guides = guide_paths(paths, index, rules)
    selected = (paths | guides) - ignored
    if any(hidden_paths(selected, work.skipped)):
        raise Problem("複核檔案無法安全讀取，請確認檔案狀態及排除規則。")
    base = _subset(base_index, selected)
    original = _subset(original_index, selected)
    current = _subset(work, selected)
    explicit = set(referenced(paths, query)) | (added & paths)
    ordered = sorted(paths, key=lambda n: (n != finding["path"], n not in explicit, n))
    if not ordered:
        raise Problem("本項沒有可複核的檔案。")
    if not finding["path"]:
        query = with_changed_methods(query, base, current, ordered)
    before = (
        f"本項提供的原審查檔案與{source}完全相同，見{source}原文。"
        if original.files == current.files
        else source_context(original, ordered, query, 14000, compare=current, finding=finding)
    )
    baseline = source_context(base, ordered, query, 12000, compare=current, finding=finding)
    original_changes = (
        related_diffs(base, original, ordered[1:], query, limit=4000)
        if base.files and not scope.get("first_review")
        else ""
    )
    missing = [p for p in ordered if p not in current.files]
    coverage = "核准索引內可讀文字檔，原文只節錄部分位置" if wide else "只限本項已讀取的相關檔案"
    prompt = "\n".join(
        [
            HEADER,
            FIRST_REVIEW if scope.get("first_review") else "",
            f"原審查快照 #{pipe.run['target']} → 修正提交 {start[0]} {commit}，不含工作區。"
            if commit
            else "",
            "只核對下列一項原問題現在是否已解決。原意見、歷史與反證只供查證。"
            f"對照原審查時與{source}的程式，保留必要行為的前提下確認問題是否已消失。"
            "不審查其他項目，不宣稱跑過測試。reason 用白話說明實際結果和依據。"
            "若原本僅缺資料，現有原文已足以解除疑慮，回已釐清，不要求為此修改程式。"
            "先核對引用統計及實際使用處，不要求使用者重新列出可從本次資料查到的呼叫端。"
            f"原快照的統計不能當作{source}的完整搜尋結果。"
            "同名方法須依所在檔案分開核對。先前複核可能未取得完整資料，以本次原文為準。"
            f"已修正、已釐清或仍有問題時，path 和 quote 必須是{source}可驗證的檔名及逐字原文。"
            "只有在刪除該檔案本身就能確認解除原問題時，才可用該路徑及空引文。"
            "若僅因原審查少了程式節錄而提出疑問，請核對這次提供的欄位、呼叫與方法內容。"
            "未發現具體錯誤且只剩靜態檢查限制，回查證受限，勿要求使用者提供程式或測試。"
            "已有具體問題卻無法核實是否修正，或仍需使用者決定業務行為，回證據不足。",
            RECHECK_GUIDE,
            "原始需求",
            pipe.request or "未提供",
            supporting_quotes(r.get("imported"), finding),
            guidance(original, paths, pipe.opts["rules"], [], pipe.request, [], current)
            + format_shared_rules(rules, original, current, paths, partial=True),
            check["role"],
            dump(finding),
            "同一項的先前紀錄",
            history or "無",
            "本次修正說明或反證",
            pending["note"] or "未提供",
            finding_diff(base, original, finding),
            "原比較基準到原審查終點的關聯差異（只代表當時）\n" + original_changes
            if original_changes
            else "",
            "原審查快照的索引搜尋（只代表當時）\n" + search if search else "",
            "原比較基準  " + scope["branch"],
            baseline,
            "原審查時的程式",
            before,
            finding_diff(original, current, finding, label=f"原審查到{source}的差異"),
            related_diffs(original, current, ordered[1:], query),
            f"{source}缺少的檔案",
            dump(missing),
            "上次待查原因（只供定位，請依本次統計及逐字原文重新核對）\n" + lookup_reason
            if lookup_reason
            else "",
            f"{source}的搜尋（{coverage}）\n" + latest if latest else "",
            f"{source}原文",
        ]
    )
    room = min(42000, 114000 - len(prompt))
    if room < 6000:
        raise Problem("複核資料過長，請縮短反證或規範以保留原始程式。")
    now = source_context(current, ordered, query, room, finding=finding)
    activity.scope = (
        f"{source}候選 {len(ordered)} 檔，僅核對節錄的 {len(now):,} 字（含標題）　"
        + path_list(ordered)
    )
    prompt += "\n" + now
    if not commit:
        verify_selection()
    decision = pipe.ask(
        prompt, FIX_RESULT, f"fix:{key}:{current.signature()}:{len(r.get('rulings', []))}"
    )
    pipe.step("整理結果")
    after, after_ignored = read()
    verify_selection()
    if (
        after_ignored != ignored
        or any(hidden_paths(selected, after.skipped))
        or any(work.files.get(p) != after.files.get(p) for p in selected)
        or (wide and work.files != after.files and scan(after, ignored) != (latest, hits))
    ):
        raise Problem("複核期間相關檔案或分支已變動，請重試這一項。")
    if not lookup_reason and finding["path"] and missing_references(decision):
        pipe.log(f"補查引用  ·  {source}核准索引")
        return check_one(pipe, lookup_reason=decision["reason"][:1800], activity=activity)

    def cited(name, quote):
        return (
            name in paths
            and quote.strip()
            and quote in current.files.get(name, "")
            and (
                quote in now or any(quote in text for _, text, _, _ in excerpts.get((1, name), ()))
            )
        )

    path, quote = decision["path"], decision["quote"]
    removed = path == finding["path"] and path in missing and path in original.files and not quote
    decision = checked_decision(
        decision,
        cited=cited,
        requirements=original_requirements(pipe, original, paths),
        removed=removed,
    )
    decision = dict(
        decision,
        reviewed_version=pipe.db.save(pipe.pid, current),
        reviewed_paths=sorted(selected),
        review_branch=start[0],
        review_head=start[1],
    )
    record(pipe, original, current, pending, activity=activity, fix_result=decision)
    return finish(pipe, rd)

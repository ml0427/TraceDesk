"""The application, not the model, orders stages and decides which gates have passed."""

from __future__ import annotations

from pathlib import PurePosixPath

from .activity import Activity, batch_result, review_batch, review_item
from .baseline import (
    can_inherit,
    candidates,
    check_index,
    describe,
    effective_index,
    first_version,
    freeze_workspace,
    index_paths,
    inherited,
    item_scope,
    project_ref,
    sync,
    verify_branch,
    verify_commit,
    verify_interval,
    verify_interval_direction,
    verify_uncommitted,
)
from .bridge import Codex, Control, validate
from .changes import StaleItem, StaleReview, project_root, verify
from .disputes import (
    ACTION_STATES,
    CONFIRM,
    DISMISS,
    FIX,
    FIX_CLOSED,
    RECHECK,
    REMEMBER,
    RISK,
    ROLES,
    SKIP,
    WAITING,
    classify,
    item_level,
    latest_rulings,
    only_questions,
    recalled,
    record,
    review_complete,
    unresolved,
)
from .files import SECRET, Problem, Snapshot, Stopped, capture, digest, resolve_ref
from .knowledge import (
    FIRST_REVIEW,
    MEMORY,
    REVIEW,
    batches,
    diff_chunks,
    evidence,
    guidance,
    memory_prompt,
    review_prompt,
)
from .memory_state import matching_cards
from .reference_check import check_references
from .references import ReferenceSearch, batch_references
from .requirements import supporting_quotes
from .rereview import context as previous_questions
from .review_memory import ReviewMemory
from .rule_context import format_shared_rules
from .single_review import check_selected, item_paths
from .single_review import finish as finish_single
from .store import Store, dump, needs_manual_import
from .waivers import matching, review_view, validate_rule

LEARN = "建立記憶"
REVIEW_ONLY = "審查變更"
LOCAL = "盤點差異"
RANGE = "審查提交"
RESOLVE = "處理爭議"
REVIEW_MODES = (REVIEW_ONLY, RANGE)
MODES = (*REVIEW_MODES, LEARN, LOCAL)


def stages(mode):
    if mode == FIX:
        return ["讀取快照", FIX, "整理結果"]
    if mode == RESOLVE:
        return ["讀取快照", RESOLVE, "整理結果"]
    if mode == LEARN:
        return ["讀取快照", "提取記憶", "核對來源"]
    if mode == LOCAL:
        return ["讀取快照", "比對版本"]
    return ["讀取快照", *ROLES, "整理結果"]


def check_request(request):
    if len(request) > 6000:
        raise Problem("請把需求縮短至 6,000 字以內。")
    if SECRET.search(request):
        raise Problem("輸入含疑似密鑰，請移除後再試。")


def legacy_policy(settings):
    # Reconstruct old hashes solely to validate existing reviews.
    return dict(
        rules=settings["rules"],
        pins=settings["pins"],
        tests=settings.get("tests", ""),
        handoff_tests=settings.get("handoff_tests", False),
    )


def relevant_settings(settings, *, legacy=False):
    policy = legacy_policy(settings) if legacy else {k: settings[k] for k in ("rules", "pins")}
    if "file_index" in settings:
        policy["file_index"] = settings["file_index"]
    if settings.get("exclusion_revision"):
        policy["exclusion_revision"] = settings["exclusion_revision"]
    return digest(dump(policy))


def policy_matches(result, settings):
    saved = result.get("policy")
    return saved == relevant_settings(settings) or saved == relevant_settings(settings, legacy=True)


def pin_violations(settings, snapshot):
    return [p for p in settings["pins"] if p["quote"] not in snapshot.files.get(p["path"], "")]


def requirements(settings):
    text = settings["rules"]
    if settings["pins"]:
        text += "\n以下片段須逐字保留在原檔，程式會獨立比對：\n" + dump(settings["pins"])
    return text


def verify_scope(store, run, p, check=lambda: None, *, paths=None, item_version=None):
    r = run["result"]
    scope = r.get("scope")
    if run["mode"] not in REVIEW_MODES or not scope:
        raise Problem("舊版任務僅保留紀錄，請重新審查目前工作區。")
    settings = p["settings"]
    item_extension = paths is not None and r.get("item_policy") == relevant_settings(settings)
    legacy = not (policy_matches(r, settings) or item_extension)
    if legacy:
        # Only a completed pre-index review can use the old settings fingerprint.
        # Require the exact original scope, then run all normal acceptance checks.
        prior = legacy_policy(settings)
        if (
            run["state"] != "待結案"
            or settings.get("exclusion_revision")
            or scope.get("kind") not in ("workspace", "range")
            or r.get("policy") != digest(dump(prior))
            or index_paths(p)
            != (
                store.manifest(run["parent"])["files"].keys()
                | store.manifest(run["target"])["files"].keys()
            )
        ):
            raise StaleReview("索引、規範或鎖定內容已變更，請重新審查。")
    check_index(store, p, run["parent"], run["target"])
    if scope["kind"] != "range":
        if p["ref"] != project_ref(scope):
            raise Problem("基準分支已變更，請重新審查。")
        if paths is not None:
            scope = item_scope(p, scope)
        baseline = scope.get("baseline_id", run["parent"])
        if scope.get("pinned"):
            saved = store.manifest(baseline)
            if saved["project"] != p["id"] or saved["rev"] != scope["base"]:
                raise Problem("指定的基準提交與審查快照不符。")
        elif p["current"] != baseline and not (
            item_extension
            and scope.get("base")
            and store.manifest(p["current"])["rev"] == scope["base"]
        ):
            raise Problem("基準版本已更新，原報告無法代表最新版本。")
        verify_branch(p, scope)
        frozen = store.snapshot(item_version or run["target"], paths=paths)
        pending = set() if legacy else None
        current = capture(
            project_root(p),
            patterns=p["patterns"],
            check=check,
            allowed=index_paths(p) if paths is None else paths,
            pending=pending,
        )
        if pending:
            raise StaleReview("舊版審查後出現未納入索引的檔案，請確認範圍後重新審查。")
        try:
            verify(frozen, current, effective_index(p) if paths is None else paths)
        except StaleReview as exc:
            if paths is not None:
                raise StaleItem("此項相關檔案已變動，上次核對的內容已過期。") from exc
            raise
        ignored = set(r.get("ignored_changes", []))
        if paths is not None:
            ignored.intersection_update(paths)
        if ignored:
            active = matching(store, p, scope, store.snapshot(run["parent"], paths=ignored), frozen)
            if not ignored.issubset(active):
                raise StaleReview("略過條件或 Git 暫存狀態已變更，請重新審查。")
    return scope


def proposals(key, action, note):
    if isinstance(key, list):
        if (
            action not in (FIX, RECHECK)
            or len(key) < 2
            or not all(isinstance(k, str) for k in key)
            or len(set(key)) != len(key)
            or not isinstance(note, dict)
            or set(note) != set(key)
        ):
            raise Problem("請勾選至少兩項不同的問題，並逐項確認複核說明。")
        return [proposals(k, action, note[k])[0] for k in key]
    if not isinstance(key, str) or not isinstance(note, str):
        raise Problem("請確認選取的問題及說明。")
    note = note.strip()
    if not note and action in (SKIP, REMEMBER):
        note = "使用者選擇" + action
    if action not in (FIX, RECHECK, CONFIRM, DISMISS, RISK, SKIP, REMEMBER) or (
        not note and action not in (FIX, RECHECK)
    ):
        raise Problem("請填寫裁決理由。")
    check_request(note)
    return [dict(key=key, action=action, note=note)]


def submit_dispute(store, rid, key, action, note, fix_target=None):
    pipe = Pipeline(store, rid)
    run, r, p = pipe.run, pipe.r, pipe.p
    pending, *queue = proposals(key, action, note)
    retryable = (
        run["state"] in ("失敗", "中斷", "已停止")
        and r.get("pending")
        and not r["pending"].get("recorded")
    )
    if (run["state"] not in ACTION_STATES and not retryable) or not r.get("rounds"):
        raise Problem("此任務目前無法處理爭議。")
    rd = r["rounds"][-1]
    available = unresolved(rd)
    if (
        not review_complete(rd)
        or rd.get("target") != run["target"]
        or any(item["key"] not in available for item in (pending, *queue))
        or not set(ROLES).issubset(c["role"] for c in rd["checks"])
    ):
        raise Problem("沒有可處理的完整審查結果。")
    if action == CONFIRM:
        last = latest_rulings(r.get("rulings", [])).get(key)
        if item_level(*available[key], last) != WAITING:
            raise Problem("只有待確認的問題可以確認符合需求。")
    r.pop("fix_queue", None)
    r.pop("fix_total", None)
    if action == FIX or queue:
        scope = r.get("scope", {})
        if (run["mode"], scope.get("kind")) not in ((RANGE, "range"), (REVIEW_ONLY, "workspace")):
            raise Problem("請核對原審查範圍與修正版本。")
        # Every queued item keeps the same explicit target, including on retry.
        if action == RECHECK:
            if fix_target != "original":
                raise Problem("請選擇原審查版本。")
            for item in (pending, *queue):
                item["original_snapshot"] = True
        elif run["mode"] == RANGE and not fix_target:
            raise Problem("請選擇要複核的修正版本。")
        elif fix_target is not None:
            if not isinstance(fix_target, str) or not fix_target or fix_target == "original":
                raise Problem("請確認複核版本。")
            for item in (pending, *queue):
                item["fix_target"] = fix_target
        r["pending"] = pending
        if queue:
            r["fix_queue"] = queue
            r["fix_total"] = len(queue) + 1
        store.update(rid, state="執行中", result=r)
        return
    if not r.get("scope") and run["mode"] == REVIEW_ONLY and run["source"] == run["target"]:
        # v1.1 review-only reports stored the same two endpoints, but no scope.
        check_index(store, p, run["parent"], run["target"])
        cfg = p["settings"]
        previous_policy = digest(
            dump(dict(rules=cfg["rules"], tests=cfg.get("tests", ""), pins=cfg["pins"]))
        )
        if r.get("policy") != previous_policy:
            raise Problem("舊任務的審查設定不符，請重新審查。")
        base, workspace, scope = freeze_workspace(store, p)
        if p["current"] != run["parent"] or store.manifest(run["parent"])["rev"] != base.rev:
            raise Problem("舊任務的基準與目前選取的分支不同，請重新審查。")
        verify(store.snapshot(run["target"]), workspace, effective_index(p))
        r["scope"] = scope
        r["policy"] = relevant_settings(p["settings"])
    if fix_target is not None:
        if action != RECHECK or fix_target != "original":
            raise Problem("請確認複核版本。")
        pending["original_snapshot"] = True
    paths, scope = pipe.verify_item(pending)
    if action == REMEMBER:
        validate_rule(
            p,
            scope,
            available[key][1]["path"],
            store.snapshot(run["parent"], paths=paths),
            store.snapshot(run["target"], paths=paths),
        )
    r["pending"] = pending
    store.update(rid, state="執行中", result=r)


def accept(store, rid):
    run = store.run(rid)
    p = store.project(run["project"])
    r = run["result"]
    if run["state"] != "待結案" or not run["target"]:
        raise Problem("任務已過期或尚未通過審查，請重新檢查。")
    verify_scope(store, run, p)
    if r.get("memory_review"):
        verify_memory_review(store, p, r)
    target = store.snapshot(run["target"])
    if pin_violations(p["settings"], target):
        raise Problem("有鎖定的原文缺失，不能結案。")
    rd = (r.get("rounds") or [{}])[-1]
    if (
        target.signature() != r.get("passed")
        or not rd.get("ok")
        or rd.get("target") != run["target"]
        or not review_complete(rd)
        or not set(ROLES).issubset(c["role"] for c in rd.get("checks", []))
        or unresolved(rd)
        or r.get("pending")
        or r.get("fix_queue")
        or (rd.get("test") and rd["test"]["code"])
    ):
        raise Problem("審查結果與快照不符，未結案。")
    store.conclude(rid)
    return "已記錄審查結果，基準與工作區維持原狀。"


def verify_memory_review(db, project, result):
    """An automatic request must still describe the exact tracked interval."""
    ref = result["interval_branch"]
    tracked = db.branch(project["id"], ref)
    if (
        not tracked
        or project["ref"] != ref
        or [tracked["anchor"], tracked["tip"]] != result["interval"]
        or tracked["anchor"] == tracked["tip"]
    ):
        raise StaleReview("待核對提交已變動，請重新整理。")
    try:
        verify_branch(
            project, dict(kind="memory", branch=ref, base=db.manifest(tracked["tip"])["rev"])
        )
    except Problem as exc:
        raise StaleReview(str(exc)) from exc


class Pipeline:
    def __init__(self, store: Store, rid, control=None, emit=None, client=None, choose=None):
        self.choose = choose
        self.db = store
        self.id = rid
        self.control = control or Control()
        self.emit = emit or (lambda kind, msg: None)
        self.client = client
        self.run = store.run(rid)
        self.mode = self.run["mode"]
        self.p = store.project(self.run["project"])
        self.opts = self.p["settings"]
        self.request = self.run["request"]
        self.r = self.run["result"]
        # Positional finding keys can be reused when retrying the entire review.
        if self.r.get("pending"):
            self.attempt = (self.r.get("rounds") or [{}])[-1].get("attempt", 0)
        else:
            self.attempt = (self.r.get("activity") or [{}])[-1].get("attempt", 0) + 1
        self.r.setdefault("usage", {})
        self.r.setdefault("calls", 0)
        self.stage = ""
        self.discovered = set()
        self.pid = self.p["id"]

    def log(self, msg):
        self.db.event(self.id, msg)
        self.emit("log", msg)

    def step(self, stage, detail=""):
        self.control.boundary()
        self.stage = stage
        self.r["stage"] = stage
        self.emit("stage", stage)
        self.log(stage + ("  ·  " + detail if detail else ""))
        self.persist()

    def persist(self, **values):
        self.db.update(self.id, result=self.r, **values)

    def ask(self, prompt, schema, extra=""):
        self.control.boundary()
        key = digest(dump([schema, prompt, self.opts["model"], self.opts["effort"], extra]))
        self.last_key = key
        cached = self.db.cached(self.id, key)
        if cached is not None:
            self.log("沿用這次任務已完成的結果")
            return validate(cached, schema)
        if not self.client:
            self.client = Codex()
        self.emit("waiting", True)
        try:
            value, usage = self.client.ask(prompt, schema, self.opts, self.control, self.log)
        finally:
            self.emit("waiting", False)
        validate(value, schema)
        if SECRET.search(dump(value)):
            raise Problem("回覆含疑似密鑰，已停止保存。")
        for k, v in usage.items():
            self.r["usage"][k] = self.r["usage"].get(k, 0) + v
        self.r["calls"] += 1
        self.emit("usage", dict(self.r["usage"]))
        self.db.cache(self.id, key, value)
        self.persist()
        return value

    def learn(self, snap, vid):
        paths = None
        previous = self.r.get("incremental", 0)
        if previous > 0:
            old = self.db.manifest(previous)
            if old["project"] != self.pid:
                raise Problem("基準記憶不屬於目前專案。")
            paths = [n for n, t in snap.files.items() if old["files"].get(n) != digest(t)]
            self.log(f"只分析基準更新的 {len(paths)} 個新增或修改檔案。")
        elif self.r.get("memory_choice"):
            previous = self.db.memory_version(self.p)
        if previous > 0 and previous != vid:
            previous_rev = self.db.manifest(previous)["rev"]
            if can_inherit(project_root(self.p), previous_rev, snap.rev):
                self.db.inherit_memory(vid, *inherited(self.db, previous, snap))
            else:
                # Legacy manual retries can point backwards, even on the same branch.
                paths = None
                self.log("歷史版本僅使用該版已讀區段，重新分析其餘檔案。")
        cards = self.db.cards(vid)
        done = set(self.db.done(vid))
        todo = list(batches(snap, done, paths))
        limit = self.opts["batch"]
        if len(todo) > limit:
            self.log(f"共 {len(todo)} 批，此次最多處理 {limit} 批。剩餘可用「補齊記憶」繼續。")
        for idx, batch in enumerate(todo[:limit], 1):
            self.control.boundary()
            self.log(
                f"分析 {idx} / {min(len(todo), limit)}  ·  {batch[0][0]} 等 {len(batch)} 個區段"
            )
            activity = Activity(
                self,
                "提取記憶",
                f"從 {len(batch)} 個區段找出可沿用的規則與做法",
                focus="逐一比對基準原文，只收錄能核對引文的記憶。",
                path=batch[0][0],
                part=idx,
                total=min(len(todo), limit),
            )
            answer = self.ask(memory_prompt(snap, batch), MEMORY)
            valid = evidence(snap, batch, answer)
            if len(valid) < len(answer["cards"]):
                self.log(f"有 {len(answer['cards']) - len(valid)} 筆無法核對的摘要未收錄")
            cards.extend(valid)
            keys = [k for *_, k in batch]
            done.update(keys)
            self.log(f"已核對 {len(valid)} 筆引文")
            self.db.remember(vid, cards, done)
            activity.finish("完成", f"已收錄 {len(valid)} 筆有原文的記憶。")
        remaining = list(batches(snap, done))
        self.r["remaining"] = len(remaining)
        self.r["remaining_files"] = len({name for batch in remaining for name, *_ in batch})
        self.r["pending_batches"] = max(0, len(todo) - limit)
        self.r["card_count"] = len(cards)
        return len(cards)

    def check_interval(self):
        """Validate a new range before asking about files or changing the index."""
        interval = self.r.get("interval")
        if not interval or len(interval) != 2 or not all(interval):
            raise Problem("請選擇起點和終點。")
        root = project_root(self.p)
        branch = self.r.get("interval_branch") or self.p["ref"]
        target = self.r.get("interval_target_branch")
        if target and all(isinstance(item, str) for item in interval):
            verify_interval(root, branch, target, interval)
            return

        # A saved inventory may refer to snapshots instead of live branch names.
        # Keep their IDs, but compare their actual commits. Freeze legacy refs.
        revisions = []
        for item in interval:
            if type(item) is int:
                snapshot = self.db.manifest(item)
                if snapshot["project"] != self.pid or not snapshot["rev"]:
                    raise Problem("提交快照不屬於此專案。")
                revisions.append(snapshot["rev"])
            else:
                revisions.append(resolve_ref(root, item))
        verify_interval_direction(root, *revisions)
        self.r["interval"] = [
            item if type(item) is int else oid for item, oid in zip(interval, revisions)
        ]

    def confirm_files(self):
        """Only an interactive choice may extend a project index."""
        if self.choose is None or self.run["target"] or self.r.get("incremental"):
            return
        interval = self.r.get("interval")
        if self.mode != LEARN and (choice := self.r.get("workspace_selection")):
            if choice.get("uncommitted"):
                verify_uncommitted(project_root(self.p), choice)
            # Include paths that only existed at the explicitly selected baseline.
            interval = [choice["base"], ""]
        paths = candidates(
            self.db,
            self.p,
            interval,
            self.control.check,
            memory=self.mode == LEARN,
        )
        self.discovered.update(paths)
        if self.r.get("memory_review"):
            # Background reviews never expand the approved file index.
            return
        self.offer_files(paths, choice=self.r.get("workspace_selection"))

    def offer_files(self, paths, *, choice=None, verify=None):
        paths = paths.difference(self.opts.get("index_dismissed", []))
        if not paths:
            return
        answer = self.choose(frozenset(paths))
        self.control.check()
        if answer is None:
            raise Stopped("已取消新增檔案確認，未執行審查。")
        selected, dismissed = answer
        if not (selected | dismissed) <= paths or selected & dismissed:
            raise Problem("請重新確認新增檔案。")
        if verify:
            verify()
        if selected or dismissed:
            if choice and choice.get("uncommitted"):
                verify_uncommitted(project_root(self.p), choice)
            self.db.decide_index(self.p, selected, dismissed)
            self.p = self.db.project(self.pid)
            self.opts = self.p["settings"]
        self.log(f"新增檔案 {len(paths)} 個，納入 {len(selected)} 個，其餘未讀取。")

    def confirm_item_files(self, commit, verify):
        """Only inspect paths on the chosen side. One decision covers a batch of items."""
        if self.choose is None:
            return
        paths = candidates(self.db, self.p, [commit], self.control.check)
        paths.difference_update(self.r.get("ignored_changes", []))
        fresh = paths - self.discovered
        self.discovered.update(paths)
        before = self.opts
        self.offer_files(fresh, verify=verify)
        added = set(self.opts["file_index"]).difference(before["file_index"])
        if added:
            self.r["item_additions"] = sorted(added.union(self.r.get("item_additions", [])))
            if self.item_policy_matches(before):
                self.r["item_policy"] = relevant_settings(self.opts)
            self.persist()

    def freeze_file_scope(self, old, source):
        # Avoid rewriting the entire manifest with every pipeline event.
        # The two snapshot IDs already preserve most of the indexed paths.
        if "file_scope" in self.r:
            return
        scope = self.r["scope"]
        outside = self.discovered.union(
            scope.get("pending_files", []), scope.get("dismissed_files", [])
        )
        outside.difference_update(index_paths(self.p))
        dismissed = outside.intersection(self.opts.get("index_dismissed", []))
        extra = effective_index(self.p) - old.files.keys() - source.files.keys()
        self.r["file_scope"] = dict(
            extra=sorted(extra), dismissed=sorted(dismissed), unindexed=sorted(outside - dismissed)
        )
        self.log(f"未納入索引 {len(outside - dismissed)} 個，不再詢問 {len(dismissed)} 個。")

    def endpoints(self):
        # Reuse frozen snapshots for retries, including previously imported reviews.
        scope = self.r.get("scope")
        if scope and self.run["target"]:
            if not self.r.get("handoff") and scope["kind"] != "range" and self.mode != LEARN:
                verify_scope(self.db, self.run, self.p, self.control.check)
            return self.run["parent"], self.run["target"]
        if self.run["source"] and not scope:
            raise Problem("舊版任務僅保留紀錄，請以目前的基準重新審查。")
        root = project_root(self.p)
        if self.mode == LEARN and (choice := self.r.get("memory_choice")):
            branch, oid = choice["branch"], choice["oid"]
            if branch != self.p["ref"]:
                raise Problem("分支已變更，請重新選擇版本。")
            verify_commit(root, branch, oid)
            snap = capture(
                root, oid, self.p["patterns"], self.control.check, allowed=index_paths(self.p)
            )
            parent = target = self.db.save(self.pid, snap)
            self.r["scope"] = dict(
                kind="memory",
                branch=branch,
                base=oid,
                left=branch,
                right="指定版本記憶",
                title=describe(root, oid),
            )
        elif self.mode == RANGE or self.r.get("interval"):
            interval = self.r["interval"]
            branch = self.r.get("interval_branch") or self.p["ref"]
            target_branch = self.r.get("interval_target_branch")
            ids = []
            details = []
            for item in interval:
                if type(item) is int:
                    m = self.db.manifest(item)
                    if m["project"] != self.pid or not m["rev"]:
                        raise Problem("提交快照不屬於此專案。")
                    oid = m["rev"]
                    try:
                        title = describe(root, oid)
                    except Problem:
                        title = "已保存的分支快照  ·  " + m["created"][:10]
                    tracked = self.db.branch(self.pid, branch)
                    if (
                        tracked
                        and item in (tracked["anchor"], tracked["tip"])
                        and m["files"].keys() <= index_paths(self.p)
                    ):
                        details.append((oid, title))
                        ids.append(item)
                        continue
                else:
                    oid = item
                    title = describe(root, oid)
                snap = capture(
                    root,
                    oid,
                    self.p["patterns"],
                    self.control.check,
                    allowed=index_paths(self.p),
                    pending=self.discovered,
                )
                details.append((oid, title))
                ids.append(self.db.save(self.pid, snap))
            (start, left), (end, right) = details
            self.r["scope"] = dict(
                kind="range", branch=branch, base=start, end=end, left=left, right=right
            )
            if target_branch:
                self.r["scope"]["target_branch"] = target_branch
            parent, target = ids
        else:
            choice = self.r.get("workspace_selection") if self.mode != LEARN else None
            pinned = choice and choice.get("pinned")
            if choice and choice.get("uncommitted") and not pinned:
                raise Problem("原審查的 HEAD 資訊不完整，請重新選擇比較基準。")
            if pinned:
                # A historical comparison must not move the branch tip or its memory.
                oid = choice["base"]
            else:
                status = sync(self.db, self.pid, check=self.control.check)
                self.p = self.db.project(self.pid)
                oid = status["oid"]
            parent = self.p["current"]
            if previous := self.r.get("prior_review"):
                branch = choice["branch"] if pinned else self.p["ref"]
                if previous["branch"] != branch or previous["base"] != oid:
                    raise Problem("原比較基準已變更，請確認分支後另開審查。")
                self.log(f"重新審查 #{previous['id']}，已沿用原需求與比較基準。")
            if self.mode == LEARN:
                if self.r.get("incremental") and self.run["parent"] != parent:
                    raise Problem("記憶排程的基準已更新，請重新補齊記憶。")
                target = parent
                self.r["scope"] = dict(
                    kind="memory",
                    branch=self.p["ref"],
                    base=status["oid"],
                    left=status["ref"],
                    right="基準記憶",
                    title=status["title"],
                )
            else:
                base, work, scope = freeze_workspace(
                    self.db, self.p, self.control.check, pending=self.discovered, choice=choice
                )
                if base.rev != oid:
                    raise Problem("基準分支有新提交，請重新審查。")
                if pinned:
                    parent = self.db.save(self.pid, base)
                elif (previous and previous.get("first_review")) or (
                    self.r.get("first_review_if_clean")
                    and not previous
                    and work.files
                    and base.files == work.files
                    and not status["pending"]
                    and first_version(self.db, self.p, oid, scope["tip"])
                ):
                    # Keep the real baseline for stale checks, and a separate empty
                    # parent for the report, retries and individual rechecks.
                    scope.update(
                        first_review=True, baseline_id=parent, left="空白起點", right="第一版工作區"
                    )
                    parent = self.db.save(self.pid, Snapshot())
                target = self.db.save(self.pid, work)
                self.r["scope"] = scope
        self.r["policy"] = relevant_settings(self.opts)
        self.persist(parent=parent, source=target, target=target)
        self.run = self.db.run(self.id)
        return parent, target

    def item_policy_matches(self, settings):
        # Explicit index additions during item review never authorize whole-report acceptance.
        return policy_matches(self.r, settings) or self.r.get("item_policy") == relevant_settings(
            settings
        )

    def verify_item(self, pending):
        project = self.db.project(self.pid)
        if not self.item_policy_matches(project["settings"]):
            raise StaleReview("索引、規範或鎖定內容已變更，請重新審查。")
        if pending.get("original_snapshot") and pending["action"] == RECHECK:
            check_index(self.db, project, self.run["parent"], self.run["target"])
            paths = item_paths(self, pending) if self.r["scope"]["kind"] == "workspace" else None
            return paths, self.r["scope"]
        paths = None
        version = None
        if self.r["scope"]["kind"] == "workspace":
            # A manual decision applies to the evidence the user just saw.
            # Original-version rechecks and remembered waivers keep their own scope.
            last = latest_rulings(self.r.get("rulings", [])).get(pending["key"])
            if (
                pending["action"] in (SKIP, DISMISS, RISK, CONFIRM)
                and last
                and last.get("action") == FIX
                and last.get("reviewed_version")
            ):
                version = last["reviewed_version"]
                saved = self.db.manifest(version)
                allowed = effective_index(project)
                # Older rulings only retained hashes for referenced paths, including deletions.
                paths = set(saved["files"]) | set(
                    last.get("reviewed_paths", last.get("hashes", {}))
                )
                if saved["project"] != self.pid or not paths or not paths <= allowed:
                    raise Problem("上次單項複核的檔案不在目前索引範圍內。")
                pending["decision_version"] = version
            else:
                paths = item_paths(self, pending)
        scope = verify_scope(
            self.db, self.run, project, self.control.check, paths=paths, item_version=version
        )
        return paths, scope

    def go(self):
        if self.run["state"] not in ("執行中", "已停止", "中斷", "失敗") or self.mode not in MODES:
            raise Problem("此任務不適用重試。")
        check_request(self.request)
        check_request(self.opts["rules"])
        self.r.pop("error", None)
        self.r.pop("handoff_problem", None)
        self.persist(state="執行中")
        self.step("讀取快照")
        if pending := self.r.get("pending"):
            if pending["action"] == FIX or self.r.get("fix_total"):
                return check_selected(self)
            return self.resolve()
        if needs_manual_import(self.run):
            raise Stopped("舊版交接未匯入需求，請在工作台貼上 Codex 對話連結後重新審查。")
        snapshot = Activity(
            self,
            "讀取快照",
            "核對基準版本與記憶範圍" if self.mode == LEARN else "確認這次要比對哪些變更",
            focus="依檔案索引與排除規則確認可讀取的範圍。",
        )
        if self.r.get("memory_review"):
            verify_memory_review(self.db, self.p, self.r)
        if not self.run["target"] and (self.mode == RANGE or self.r.get("interval")):
            self.check_interval()
        if not self.r.get("memory_choice"):
            self.confirm_files()
        vid, target = self.endpoints()
        check_index(self.db, self.p, vid, target)
        scope = self.r["scope"]
        if self.run["target"] and scope["kind"] == "range":
            # A legacy retry must pass the current file index before checking its Git range.
            if not scope.get("base") or not scope.get("end"):
                raise Problem("舊版任務缺少起點或終點，請重新選擇提交範圍。")
            verify_interval_direction(project_root(self.p), scope["base"], scope["end"])
        old = self.db.snapshot(vid)
        if self.mode == LEARN:
            manual = bool(self.r.get("memory_choice"))
            tracked = self.db.branch(self.pid, scope["branch"])
            if "incremental" in self.r and (
                manual
                or scope["branch"] != self.p["ref"]
                or not self.db.can_update_memory(self.p, tracked)
                or self.r["incremental"] != tracked["memory"]
                or tracked["anchor"] != vid
                or tracked["tip"] != vid
            ):
                raise Problem(
                    "沒有可更新的已建立記憶，或仍有待核對提交。請到「專案記憶」選擇版本。"
                )
            if manual:
                if scope["branch"] != self.p["ref"]:
                    raise Problem("分支已變更，請重新選擇版本。")
                verify_commit(project_root(self.p), scope["branch"], scope["base"])
            else:
                if self.p["current"] != vid:
                    raise Problem("基準已更新，請對最新基準補齊記憶。")
                verify_branch(self.p, scope)
                if tracked and tracked["anchor"] != vid and self.r.get("approved_only"):
                    raise Problem("仍有待核對提交，請先確認結案。")
            snapshot.finish("完成", f"基準快照包含 {len(old.files)} 個文字檔。")
            self.step("提取記憶", f"{len(old.files)} 個文字檔")
            count = self.learn(old, vid)
            self.step("核對來源", f"目前共 {count} 筆有原文的記憶")
            if tracked and not self.r["pending_batches"] and (manual or tracked["anchor"] == vid):
                if manual:
                    verify_commit(project_root(self.p), scope["branch"], scope["base"])
                else:
                    verify_branch(self.p, scope)
                self.db.use_memory(self.p, vid, manual=manual)
            return "完成"
        source = self.db.snapshot(target)
        if not policy_matches(self.r, self.opts):
            raise Problem("審查設定已變更，請重新審查。")
        changed = old.delta(source)
        self.emit(
            "comparison",
            dict(
                scope=dict(scope),
                changes=len(changed),
                before=len(old.files),
                after=len(source.files),
            ),
        )
        snapshot.finish(
            "完成",
            f"改動前 {len(old.files)} 檔，待審查版本 {len(source.files)} 檔，共 {len(changed)} 個變更。",
        )
        label = scope["left"] + " → " + scope["right"]
        self.log(f"{label}  ·  {len(changed)} 個變更  /  {len(source.skipped)} 個排除項目")
        if scope.get("upstream"):
            self.log(f"其中 {len(scope['upstream'])} 個檔案只有基準分支變動，另列供核對。")
        if scope.get("both"):
            self.log(f"兩邊都動過 {len(scope['both'])} 個檔案，請留意整合風險。")
        if scope.get("unrelated"):
            self.log("找不到共同祖先，僅能確認兩端差異。")
        self.freeze_file_scope(old, source)
        self.r["changes"] = changed
        self.r["excluded"] = len(source.skipped)
        self.r["missing_pins"] = pin_violations(self.opts, source)
        if self.r["missing_pins"]:
            self.log(f"待審查版本缺少 {len(self.r['missing_pins'])} 段鎖定的原文。")
        if not changed and self.r["missing_pins"]:
            self.r["reason"] = "兩版文字相同，但缺少鎖定原文，請核對檔案與排除規則。"
            return "需處理"
        if self.mode == LOCAL:
            self.step("比對版本", "僅本機盤點，未使用訂閱")
            return "完成" if changed else "無差異"
        if not changed:
            if scope["kind"] == "workspace":
                self.log(
                    "檔案索引內的工作區內容與基準一致。若要比較已提交的修改，請選擇較早的基準提交。"
                )
            return "無差異"
        if not source.files:
            raise Problem("待審查版本沒有文字檔，停止審查以避免誤判整個專案遭刪除。")
        protected = [
            n
            for n in source.skipped.keys() | old.skipped.keys()
            if PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
        ]
        if protected:
            raise Problem("規範檔在排除範圍內，無法完整檢查：" + "、".join(protected[:8]))
        ignored = matching(self.db, self.p, scope, old, source)
        self.r.pop("ignored_changes", None)
        if ignored:
            self.r["ignored_changes"] = sorted(ignored)
            self.log("依記住的本機修改略過 AI 審查：" + "、".join(sorted(ignored)))
            changed = [name for name in changed if name not in ignored]
            if not changed and not self.r["missing_pins"]:
                self.r["reason"] = "所有差異都符合略過條件，未執行 AI 審查。"
                return "已略過"
        review_old = review_view(old, ignored)
        review_source = review_view(source, ignored)
        # Historical comparisons only use memory from their own frozen snapshot.
        current = (
            scope["kind"] == "workspace"
            and vid == self.p["current"]
            and not scope.get("project_ref")
        )
        memory = self.db.memory_version(self.p) if current else vid
        cards = matching_cards(self.db, memory, {n: digest(t) for n, t in review_old.files.items()})
        memories = ReviewMemory(review_old, cards)
        guide_files = {
            n
            for n in old.files.keys() | source.files.keys()
            if PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
        }
        self.r["guides"] = sorted(guide_files)
        self.r["rule_changes"] = (
            [] if scope.get("first_review") else sorted(guide_files.intersection(changed))
        )
        self.log(
            f"已找到 {len(guide_files)} 份專案規範，另有 {len(self.opts['pins'])} 段鎖定原文。"
        )
        rules = self.r.get("shared_rules", [])
        if rules:
            self.log(f"已帶入 {len(rules)} 條共用規範，依本次任務建立時的版本核對適用條件。")
        if self.r["rule_changes"]:
            self.log("規範本身有變更，保留原版與本次版本供核對，須由你確認。")
        decisions = self.db.related_history(self.pid, changed) if current else []
        rulings = self.db.rulings(self.p["id"]) if current else []
        self.r["policy"] = relevant_settings(self.opts)
        rd = {"number": 1, "checks": [], "ok": False, "target": target, "attempt": self.attempt}
        self.r["rounds"] = [rd]
        self.r.pop("passed", None)
        self.persist()
        chunks = list(diff_chunks(review_old, review_source))
        if not chunks and not self.r["missing_pins"]:
            return "無差異"
        if len(chunks) > self.opts["batch"]:
            raise Problem(
                f"差異需要 {len(chunks)} 批，超過目前每階段 {self.opts['batch']} 批的限制。請縮小範圍或調高單階段上限。"
            )
        issues = []
        past = recalled(rulings, review_source)
        refs = Activity(
            self,
            "查證方法",
            "哪些地方還在使用改動過的方法？",
            detail="呼叫端可能仍沿用舊名稱或舊參數。",
            focus="比對兩版宣告，再從本次允許的索引檔案查找同名用法。",
            scope=f"改動前 {len(review_old.files)} 檔，待審查版本 {len(review_source.files)} 檔。",
        )
        index = ReferenceSearch.collect(review_old, review_source, [])
        references = batch_references(
            review_old, review_source, chunks, self.control.check, index=index
        )
        refs.finish(
            "完成",
            f"已查找 {len(index.results[0])} 個名稱，實際用法仍須核對。"
            if index.results[0]
            else "本次差異未辨識到需搜尋的方法名稱。",
        )
        if any(references):
            self.log(
                f"已查證方法引用  ·  改動前 {len(review_old.files)} 檔"
                f"  /  待審查版本 {len(review_source.files)} 檔，含未改動檔案"
            )
        for role in ROLES:
            self.step(role)
            for i, (paths, diff) in enumerate(chunks, 1):
                self.control.boundary()
                activity = review_batch(self, role, i, len(chunks), paths)
                self.log(f"{role}  ·  {i} / {len(chunks)}  ·  {len(paths)} 個檔案")
                guides = guidance(
                    review_old,
                    paths,
                    requirements(self.opts),
                    decisions,
                    review_source,
                )
                guides += format_shared_rules(rules, review_old, review_source, paths)
                guides += self.scope_notes(scope, paths)
                questions = previous_questions(self.r.get("prior_review"), role, paths)
                guides += questions
                # Leave space for reference statistics and the current implementation.
                budget = (
                    110000
                    - len(guides)
                    - len(past)
                    - len(diff)
                    - len(self.request)
                    - len(references[i - 1])
                    - 12000
                )
                selected, count = memories.render(role, paths, diff, self.request, budget)
                guides += selected
                if memories.entries:
                    self.log(f"{role}  ·  從 {len(memories.entries)} 筆可核對記憶選用 {count} 筆")
                prompt = review_prompt(
                    role,
                    self.request,
                    guides + past,
                    diff,
                    paths,
                    review_old,
                    review_source,
                    references=references[i - 1],
                )
                check = self.ask(prompt, REVIEW, f"{i}-{role}")
                if not check["summary"].strip():
                    self.db.execute(
                        "DELETE FROM cache WHERE run=? AND key=?", self.id, self.last_key
                    )
                    raise Problem("回覆缺少審查摘要。")
                check = check_references(
                    self, check, paths, index, guides + past, role, i, len(chunks)
                )
                classify(check, paths, review_old, review_source)
                entry = check | dict(role=role, origin=label, part=i, paths=paths)
                if questions:
                    entry["revisited"] = True
                rd["checks"].append(entry)
                if check["verdict"] != "PASS":
                    issues.append(check)
                outcome = {"PASS": "通過", "BLOCK": "需修正", "UNCERTAIN": "待確認"}[
                    check["verdict"]
                ]
                self.log(outcome + "  ·  " + check["summary"][:200])
                activity.finish(outcome, batch_result(check))
                self.persist()
        missing = pin_violations(self.opts, source)
        if missing:
            gate = dict(
                role="鎖定原文",
                origin="本機比對",
                part=1,
                verdict="BLOCK",
                summary=f"未保留 {len(missing)} 段鎖定的原文。",
                findings=[
                    dict(
                        path=pin["path"],
                        line=old.files.get(pin["path"], "").partition(pin["quote"])[0].count("\n")
                        + 1,
                        level="阻擋",
                        issue="原文缺失或檔案已變更",
                        evidence=pin["quote"],
                        fix="保留使用者鎖定的原文；若確實需要異動，須由使用者解除鎖定。",
                    )
                    for pin in missing
                ],
            )
            rd["checks"].append(gate)
            issues.append(gate)
            self.log("需修正  ·  " + gate["summary"])
        elif self.opts["pins"]:
            self.log(f"通過  ·  已逐字核對 {len(self.opts['pins'])} 段鎖定原文。")
        rd["review_complete"] = True
        rd["ok"] = not issues
        self.emit("checks", dict(rd))
        self.persist()
        if issues:
            self.r["reason"] = "有審查意見需要處理。"
            return "需處理"
        return self.finish_review(source)

    def scope_notes(self, scope, paths):
        text = "\n比較方向  " + scope["left"] + " → " + scope["right"] + "\n"
        if scope.get("first_review"):
            text += FIRST_REVIEW + "\n"
        elif scope.get("uncommitted") or (
            scope.get("kind") == "workspace"
            and scope.get("base")
            and scope["base"] == scope.get("tip")
        ):
            text += (
                f"只審查相對 HEAD {scope['base'][:10]} 的未提交淨差異，包含已暫存及未暫存修改。\n"
            )
        elif scope.get("pinned"):
            text += f"基準固定於所選提交 {scope['base'][:10]}，目標包含工作區未提交的修改。\n"
        if scope.get("target_branch") and scope["target_branch"] != scope["branch"]:
            text += (
                f"跨分支比較 {scope['base'][:10]} → {scope['end'][:10]}，只看指定提交的淨差異。"
                "差異可能來自任一分支，不得假設差異都是目標分支的改動。\n"
            )
        if self.r.get("imported"):
            text += (
                "僅採與這份差異有關的使用者要求。後續更正優先，勿把討論、引述或交接指令當規格。\n"
            )
            text += supporting_quotes(self.r["imported"], self.request)
        if scope.get("unrelated"):
            text += "兩端共同祖先不明，不得推測誰改動了什麼。\n"
        upstream = sorted(set(paths).intersection(scope.get("upstream", [])))
        both = sorted(set(paths).intersection(scope.get("both", [])))
        if upstream:
            text += (
                "下列檔案僅基準分支變更，工作區仍等同共同祖先。不得當成工作區刪除或改寫，僅說明整合風險。"
                + dump(upstream)
                + "\n"
            )
        if both:
            text += "兩邊都改過下列檔案，請留意分歧，勿將整份差異歸因給工作區。" + dump(both) + "\n"
        return text

    def resolve(self):
        if not self.item_policy_matches(self.opts):
            raise Problem("審查設定已變更，請重新審查。")
        rd = self.r["rounds"][-1]
        target = self.run["target"]
        if target != rd.get("target") or not self.run["source"] or not review_complete(rd):
            raise Problem("審查快照不符，請重新審查。")
        pending = self.r["pending"]
        self.step(RESOLVE, pending["action"])
        if not pending.get("recorded"):
            key = pending["key"]
            pair = unresolved(rd).get(key)
            if not pair:
                raise Problem("這項意見已處理或已過期。")
            recheck = pending["action"] == RECHECK
            activity = review_item(
                self,
                RECHECK if recheck else RESOLVE,
                key,
                *pair,
                "依原審查快照核對這項意見與反證。" if recheck else "核對原審查版本並記錄選擇。",
            )
            paths, scope = self.verify_item(pending)
            old = self.db.snapshot(self.run["parent"], paths=paths)
            proposal = self.db.snapshot(pending.get("decision_version", target), paths=paths)
            record(self, old, proposal, pending, activity=activity, scope=scope)
        if not policy_matches(self.r, self.opts) or any(
            rule["action"] == FIX and rule["outcome"] in FIX_CLOSED
            for rule in self.r.get("rulings", [])
        ):
            return finish_single(self, rd)
        if any(c["verdict"] != "PASS" and not c.get("cleared") for c in rd["checks"]) or self.r.get(
            "missing_pins"
        ):
            self.r["reason"] = "仍有未處理的審查意見或缺少鎖定原文。"
            self.r.pop("pending")
            return "需處理"
        if rd.get("test") and rd["test"]["code"]:
            self.r.pop("pending")
            self.r["reason"] = "舊任務留有未通過的測試紀錄，請重新審查。"
            return "需處理"
        source = self.db.snapshot(target)
        if pin_violations(self.opts, source):
            return finish_single(self, rd)
        rd["ok"] = True
        self.emit("checks", dict(rd))
        self.r.pop("reason", None)
        state = self.finish_review(source)
        if state == "已過期":
            # A decision on an unchanged item remains useful. It does not
            # authorize any changes elsewhere in the workspace.
            return finish_single(self, rd)
        self.r.pop("pending")
        return state

    def finish_review(self, source):
        self.step("整理結果", "保存本次審查紀錄")
        activity = Activity(self, "整理結果", "核對審查版本並保存結果")
        if self.r.get("memory_review"):
            try:
                verify_memory_review(self.db, self.db.project(self.pid), self.r)
            except StaleReview as exc:
                self.r["reason"] = str(exc)
                activity.finish("已過期", self.r["reason"])
                return "已過期"
        elif self.r["scope"]["kind"] != "range":
            try:
                verify_scope(
                    self.db, self.db.run(self.id), self.db.project(self.pid), self.control.check
                )
            except Problem as exc:
                if isinstance(exc, Stopped):
                    raise
                self.r["reason"] = "已完成快照審查，但目前版本已變動。" + str(exc)
                activity.finish("已過期", self.r["reason"])
                return "已過期"
        self.r["passed"] = source.signature()
        activity.finish("完成", "審查結果已保存，可查看報告與差異。")
        return "待結案"

    def execute(self):
        try:
            state = self.go()
            if state == "需處理" and only_questions(self.r):
                state = WAITING
                count = len(unresolved(self.r["rounds"][-1]))
                self.r["reason"] = f"還有 {count} 項待確認，可查看問題或單獨複核。"
        except Stopped as e:
            state = "已停止"
            self.r["error"] = str(e)
        except Exception as e:
            state = "失敗"
            self.r["error"] = str(e)[:1200] or type(e).__name__
        self.persist(state=state)
        self.log(self.r.get("error") or self.r.get("reason") or state)
        self.emit("state", state)
        return state

"""The application, not the model, orders stages and decides which gates have passed."""

from __future__ import annotations

from pathlib import PurePosixPath

from .bridge import Codex, Control, validate
from .changes import apply_checked, edit, project_root, test_snapshot, verify
from .files import SECRET, Problem, Stopped, capture, digest, resolve_ref
from .knowledge import (
    MEMORY,
    PATCH,
    REVIEW,
    batches,
    delta_text,
    diff_chunks,
    edit_prompt,
    evidence,
    guidance,
    memory_prompt,
    review_prompt,
    units,
)
from .store import Store, dump

LEARN = "建立記憶"
REVIEW_ONLY = "審查變更"
BUILD = "實作需求"
FIX = "修正問題"
LOCAL = "盤點差異"
WATCH = "提交審查"
ROLES = ("邏輯審查", "寫法審查")


def stages(mode):
    if mode == LEARN:
        return ["讀取快照", "提取記憶", "核對來源"]
    if mode == LOCAL:
        return ["讀取快照", "比對版本"]
    return (
        ["讀取快照"]
        + (["產生修改"] if mode in (BUILD, FIX) else [])
        + list(ROLES)
        + ["執行測試", "更新記憶", "驗收"]
    )


def inherited(store, vid, target):
    """Invalidate the whole file's claims when it changes, not just missing quotes."""
    hashes = {n: digest(s) for n, s in target.files.items()}
    cards = [c for c in store.cards(vid) if hashes.get(c["path"]) == c["hash"]]
    old = store.manifest(vid)["files"]
    keep = [n for n, h in hashes.items() if old.get(n) == h]
    done = set(store.done(vid)) & {key for _, _, _, key in units(target, keep)}
    return cards, done


def check_request(request):
    if len(request) > 6000:
        raise Problem("請把需求縮短至 6,000 字以內。")
    if SECRET.search(request):
        raise Problem("輸入含疑似密鑰，請移除後再試。")


def relevant_settings(settings):
    return digest(dump({k: settings[k] for k in ("rules", "tests", "pins")}))


def pin_violations(settings, snapshot):
    return [p for p in settings["pins"] if p["quote"] not in snapshot.files.get(p["path"], "")]


def requirements(settings):
    text = settings["rules"]
    if settings["pins"]:
        text += "\n以下片段須逐字保留在原檔，程式會獨立比對：\n" + dump(settings["pins"])
    return text


def accept(store, rid):
    run = store.run(rid)
    p = store.project(run["project"])
    r = run["result"]
    if run["state"] not in ("待驗收", "待套用") or p["current"] != run["parent"]:
        raise Problem("任務已過期或尚未通過審查，請重新檢查。")
    if r.get("policy") != relevant_settings(p["settings"]):
        raise Problem("規範或測試指令已變更，請重新審查。")
    target = store.snapshot(run["target"])
    if pin_violations(p["settings"], target):
        raise Problem("有鎖定的原文缺失，不能驗收。")
    if (
        target.signature() != r.get("passed")
        or not r.get("rounds")
        or not r["rounds"][-1]["ok"]
        or not r.get("memory_ready")
    ):
        raise Problem("審查結果與快照不符，未驗收。")
    cards, done = inherited(store, p["current"], target)
    # A previously analyzed identical snapshot may already have more coverage.
    known = {dump(c) for c in cards}
    for c in store.cards(run["target"]) + r.get("new_cards", []):
        if dump(c) not in known:
            cards.append(c)
            known.add(dump(c))
    done.update(store.done(run["target"]))
    done.update(r.get("new_done", []))
    if run["state"] == "待套用":
        source = store.snapshot(run["source"])
        backup = apply_checked(
            store, run, source, target, lambda: store.approve(rid, cards, done, "已套用")
        )
        return "已套用並更新記憶。原始檔備份在 " + str(backup)
    verify(target, capture(project_root(p), patterns=p["patterns"]))
    store.approve(rid, cards, done, "已驗收")
    return "已驗收這次變更，專案記憶已同步。"


class Pipeline:
    def __init__(self, store: Store, rid, control=None, emit=None, client=None):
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
        self.r.setdefault("usage", {})
        self.r.setdefault("calls", 0)
        self.stage = ""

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
        value, usage = self.client.ask(prompt, schema, self.opts, self.control, self.log)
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

    def learn(self, snap, vid, paths=None):
        if paths is None:
            cards = self.db.cards(vid)
            done = set(self.db.done(vid))
        else:
            cards = []
            done = set(self.db.done(vid))
        todo = list(batches(snap, done, paths))
        limit = self.opts["batch"]
        if len(todo) > limit:
            self.log(f"共 {len(todo)} 批，此次最多處理 {limit} 批。剩餘可用「補齊記憶」繼續。")
        new_done = []
        for idx, batch in enumerate(todo[:limit], 1):
            self.control.boundary()
            self.log(
                f"分析 {idx} / {min(len(todo), limit)}  ·  {batch[0][0]} 等 {len(batch)} 個區段"
            )
            answer = self.ask(memory_prompt(snap, batch), MEMORY)
            valid = evidence(snap, batch, answer)
            if len(valid) < len(answer["cards"]):
                self.log(f"有 {len(answer['cards']) - len(valid)} 筆無法核對的摘要未收錄")
            cards.extend(valid)
            keys = [k for *_, k in batch]
            done.update(keys)
            new_done.extend(keys)
            self.log(f"已核對 {len(valid)} 筆引文")
            if paths is None:
                self.db.remember(vid, cards, done)
        self.r["remaining"] = max(0, len(todo) - limit)
        if paths is None:
            self.r["card_count"] = len(cards)
        else:
            self.r["new_cards"] = cards
            self.r["new_done"] = new_done
            self.r["memory_ready"] = True
        return len(cards)

    def go(self):
        if self.run["state"] not in ("執行中", "已停止", "中斷", "失敗"):
            raise Problem("此任務不適用重試。")
        if self.run["parent"] != self.p["current"]:
            raise Problem("驗收版本已變更，請建立新任務。")
        check_request(self.request)
        check_request(self.opts["rules"])
        self.r.pop("error", None)
        self.persist(state="執行中")
        self.step("讀取快照")
        vid = self.p["current"]
        old = self.db.snapshot(vid)
        if self.mode == LEARN:
            self.persist(source=vid, target=vid)
            self.step("提取記憶", f"{len(old.files)} 個文字檔")
            count = self.learn(old, vid)
            self.step("核對來源", f"目前共 {count} 筆有原文的記憶")
            return "完成"
        root = project_root(self.p)
        source = capture(root, patterns=self.p["patterns"], check=self.control.check)
        if self.mode == WATCH:
            oid = self.r.get("watched_commit") or self.opts["watch_oid"]
            if not oid or resolve_ref(root, "HEAD") != oid:
                raise Problem("監看的提交已變更，請重做審查。")
            verify(capture(root, oid, self.p["patterns"], self.control.check), source)
            self.r["watched_commit"] = oid
            self.log("提交  ·  " + oid[:12])
        if self.run["source"]:
            verify(self.db.snapshot(self.run["source"]), source)
        source_id = self.db.save(self.p["id"], source)
        self.persist(source=source_id, target=source_id)
        changed = old.delta(source)
        self.log(f"相對上次驗收  ·  {len(changed)} 個變更  /  {len(source.skipped)} 個排除項目")
        self.r["changes"] = changed
        self.r["excluded"] = len(source.skipped)
        self.r["missing_pins"] = pin_violations(self.opts, source)
        if self.r["missing_pins"]:
            self.log(f"工作目錄缺少 {len(self.r['missing_pins'])} 段鎖定的原文。")
        if self.mode == LOCAL:
            self.step("比對版本", "僅本機盤點，未使用訂閱")
            return "完成" if changed else "無差異"
        build = self.mode in (BUILD, FIX)
        if not changed and not build:
            return "無差異"
        if build and not self.request.strip():
            raise Problem("請先輸入本次需求。")
        if not source.files:
            raise Problem("目前目錄沒有文字檔，停止審查以避免誤判整個專案遭刪除。")
        blocked = (set(source.skipped) & set(old.files)) | (set(old.skipped) & set(source.files))
        if blocked:
            raise Problem("以下檔案進出排除範圍，請先核對：" + "、".join(sorted(blocked)[:8]))
        protected = [
            n
            for n in source.skipped.keys() | old.skipped.keys()
            if PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
        ]
        if protected:
            raise Problem("規範檔在排除範圍內，無法完整檢查：" + "、".join(protected[:8]))
        base = old if self.p["base"] == vid else self.db.snapshot(self.p["base"])
        cards = self.db.cards(vid)
        guide_files = {
            n
            for n in old.files.keys() | source.files.keys()
            if PurePosixPath(n).name.casefold() in ("agents.md", "agents.override.md")
        }
        self.r["guides"] = sorted(guide_files)
        self.r["rule_changes"] = sorted(guide_files.intersection(changed))
        self.log(
            f"已找到 {len(guide_files)} 份專案規範，另有 {len(self.opts['pins'])} 段鎖定原文。"
        )
        if self.r["rule_changes"]:
            self.log("規範本身有變更，保留原版與本次版本供核對，須手動驗收。")
        decisions = [i["reason"] for i in self.db.history(self.p["id"]) if i["run"]][:8]
        self.r["policy"] = relevant_settings(self.opts)
        self.r["rounds"] = []
        self.r["memory_ready"] = False
        self.r.pop("passed", None)
        proposal = source
        issues = self.r.get("feedback", [])
        for round_no in range(1, 2 + (self.opts["fixes"] if build else 0)):
            rd = {"number": round_no, "checks": [], "ok": False}
            self.r["rounds"].append(rd)
            if build:
                self.step("產生修改", f"第 {round_no} 輪  ·  僅產生候選內容")
                related_paths = old.delta(proposal) + [
                    n for n in proposal.files if n in self.request
                ]
                # Include directory rules even before deciding where to edit.
                related_paths.extend(sorted(guide_files))
                guides = guidance(
                    old,
                    related_paths,
                    requirements(self.opts),
                    cards,
                    self.request,
                    decisions,
                    source,
                )
                prompt = edit_prompt(
                    self.request, guides, proposal, related_paths, issues, round_no
                )
                answer = self.ask(prompt, PATCH)
                rd["summary"] = answer["summary"]
                self.log(answer["summary"][:250])
                if not answer["edits"]:
                    self.r["reason"] = "沒有可安全套用的修改。" + answer["summary"][:400]
                    return "需處理"
                try:
                    proposal = edit(proposal, answer["edits"], self.p["patterns"])
                    if not source.delta(proposal):
                        raise Problem("候選內容與工作目錄相同。")
                except Problem:
                    # An invalid proposal was never a completed stage. Retrying
                    # must request a fresh proposal, not replay the same bad edit.
                    self.db.execute(
                        "DELETE FROM cache WHERE run=? AND key=?", self.id, self.last_key
                    )
                    raise
            target = self.db.save(self.p["id"], proposal)
            rd["target"] = target
            self.r["changes"] = old.delta(proposal)
            self.r["proposed"] = source.delta(proposal)
            self.persist(target=target)
            # A reviewer must see the complete change and know which hunks predated this proposal.
            chunks = list(diff_chunks(old, proposal))
            if build and changed:
                restored = sorted(set(source.delta(proposal)) - set(old.delta(proposal)))
                if restored:
                    if chunks:
                        paths, diff = chunks[0]
                        chunks[0] = (paths + restored, diff)
                    else:
                        chunks = [(restored, "最終內容與上次驗收相同。")]
            if not chunks:
                return "無差異"
            if len(chunks) > self.opts["batch"]:
                raise Problem(
                    f"差異需要 {len(chunks)} 批，超過目前每階段 {self.opts['batch']} 批的限制。請縮小範圍或調高單階段上限。"
                )
            issues = []
            for role in ROLES:
                self.step(role, f"第 {round_no} 輪")
                for i, (paths, diff) in enumerate(chunks, 1):
                    label = "上次驗收"
                    if build and changed:
                        added = "".join(
                            delta_text(source, proposal, path)
                            for path in paths
                            if path in self.r["proposed"]
                        )
                        if added:
                            diff = (
                                "主要比較：上次驗收 → 最終候選，據此判斷需求是否達成。\n"
                                + diff
                                + "\n補充比較：以下僅為這輪對既有工作目錄的修改。核對有無蓋掉無關的既有編輯。"
                                "回復誤改以符合上次驗收與規範，屬於保留原有行為。切勿把這段局部差異當成完整需求。\n"
                                + added
                            )
                    self.log(f"{label} → 候選  ·  {i} / {len(chunks)}  ·  {len(paths)} 個檔案")
                    guides = guidance(
                        old, paths, requirements(self.opts), cards, self.request, decisions, source
                    )
                    prompt = review_prompt(role, self.request, guides, diff, paths, old, base)
                    check = self.ask(prompt, REVIEW, f"{round_no}-{i}-{role}")
                    if not check["summary"].strip():
                        self.db.execute(
                            "DELETE FROM cache WHERE run=? AND key=?", self.id, self.last_key
                        )
                        raise Problem("回覆缺少審查摘要。")
                    for f in check["findings"]:
                        if (
                            f["path"] not in paths
                            or not all(f[k].strip() for k in ["issue", "evidence", "fix"])
                            or f["line"] < 1
                        ):
                            check["verdict"] = "UNCERTAIN"
                            check["summary"] = "有無法核對的問題位置或證據。" + check["summary"]
                    if (
                        any(f["level"] != "建議" for f in check["findings"])
                        and check["verdict"] == "PASS"
                    ):
                        check["verdict"] = "BLOCK"
                    rd["checks"].append(check | dict(role=role, origin=label, part=i))
                    if check["verdict"] != "PASS":
                        issues.append(check)
                    self.log(
                        {"PASS": "通過", "BLOCK": "需修正", "UNCERTAIN": "待確認"}[check["verdict"]]
                        + "  ·  "
                        + check["summary"][:200]
                    )
                    self.persist()
            missing = pin_violations(self.opts, proposal)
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
                            line=old.files.get(pin["path"], "")
                            .partition(pin["quote"])[0]
                            .count("\n")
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
            self.emit("checks", dict(rd))
            self.step("執行測試")
            if self.opts["tests"]:
                test = test_snapshot(
                    proposal, self.opts["tests"], self.control, self.opts["timeout"], self.log
                )
                rd["test"] = test
                self.log("測試結束  ·  代碼 " + str(test["code"]))
                if test["code"] != 0:
                    issues.append({"test": test})
            else:
                rd["test"] = None
                self.log("未設定測試指令，僅完成靜態審查。")
            rd["ok"] = not issues
            self.emit("checks", dict(rd))
            self.persist()
            if not issues:
                break
            if not build or round_no > self.opts["fixes"]:
                self.r["reason"] = "有審查或測試尚未通過，未更新驗收版本。"
                return "需處理"
            self.log("進入下一輪，修正後重新執行兩項審查。")
        self.step("更新記憶", "預備本次變更的記憶")
        count = self.learn(proposal, target, old.delta(proposal))
        self.log(f"預備 {count} 筆記憶，驗收後生效")
        self.step("驗收", "確認工作目錄未變動")
        verify(source, capture(root, patterns=self.p["patterns"], check=self.control.check))
        self.r["passed"] = proposal.signature()
        if build:
            return "待套用"
        if (
            self.opts["autoaccept"]
            and self.opts["tests"]
            and self.request
            and self.mode != WATCH
            and not self.r["rule_changes"]
        ):
            self.persist(state="待驗收")
            self.log(accept(self.db, self.id))
            return "已驗收"
        return "待驗收"

    def execute(self):
        try:
            state = self.go()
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

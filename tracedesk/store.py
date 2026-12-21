"""Local, versioned snapshots. No files are created in the selected repository."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import zlib
from contextlib import contextmanager
from pathlib import Path

from .files import Problem, Snapshot, digest
from .rule_store import RULE_SCHEMA, active_rules_in

DEFAULTS = dict(
    model="",
    effort="medium",
    auto_review=False,
    auto_memory=True,
    remote=True,
    batch=6,
    timeout=600,
    rules="",
    pins=[],
)
TERMINAL = {"完成", "已套用", "已驗收", "已結案", "已捨棄", "無差異"}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def needs_manual_import(run):
    """Old receipts without a request can no longer fetch their source automatically."""
    r = run["result"]
    return bool(
        r.get("handoff") and not (r.get("imported") or run.get("request") or r.get("pending"))
    )


def app_dir() -> Path:
    return Path(
        os.environ.get("TRACEDESK_HOME")
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TraceDesk"
    ).resolve()


SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
 id INTEGER PRIMARY KEY AUTOINCREMENT, root TEXT NOT NULL, label TEXT NOT NULL,
 ref TEXT NOT NULL, patterns TEXT NOT NULL, base INTEGER, current INTEGER,
 settings TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY,data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS versions(
 id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
 sig TEXT NOT NULL, rev TEXT NOT NULL, files TEXT NOT NULL, skipped TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY AUTOINCREMENT, project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
 mode TEXT NOT NULL, request TEXT NOT NULL, state TEXT NOT NULL, parent INTEGER,
 source INTEGER, target INTEGER, result TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, run INTEGER NOT NULL REFERENCES runs ON DELETE CASCADE, stamp TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS cache(
 run INTEGER NOT NULL REFERENCES runs ON DELETE CASCADE, key TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY(run,key));
CREATE TABLE IF NOT EXISTS knowledge(
 version INTEGER PRIMARY KEY REFERENCES versions ON DELETE CASCADE, cards TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coverage(
 version INTEGER PRIMARY KEY REFERENCES versions ON DELETE CASCADE, units TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS revisions(
 id INTEGER PRIMARY KEY, project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
 version INTEGER, run INTEGER, reason TEXT, stamp TEXT);
CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY,val TEXT);
CREATE INDEX IF NOT EXISTS run_project ON runs(project,id);
CREATE INDEX IF NOT EXISTS event_run ON events(run,id);
CREATE INDEX IF NOT EXISTS version_project ON versions(project,sig);
CREATE TABLE IF NOT EXISTS branches(
 project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE, ref TEXT NOT NULL,
 tip INTEGER NOT NULL REFERENCES versions, anchor INTEGER NOT NULL REFERENCES versions,
 learn INTEGER NOT NULL DEFAULT 0, stamp TEXT NOT NULL, memory INTEGER REFERENCES versions,
 memory_ready INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(project,ref));
CREATE TABLE IF NOT EXISTS waivers(
 project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
 branch TEXT NOT NULL, path TEXT NOT NULL, before_hash TEXT NOT NULL,
 after_hash TEXT NOT NULL, run INTEGER NOT NULL, PRIMARY KEY(project,branch,path));
PRAGMA user_version=2;
"""
SCHEMA += RULE_SCHEMA


class Store:
    def __init__(self, folder=None):
        self.folder = Path(folder or app_dir()).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = self.folder / "memory.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            # Existing projects may already have an unreviewed tip. Keep the
            # previous snapshots intact and start from the acknowledged branch.
            if "memory" not in {c["name"] for c in db.execute("PRAGMA table_info(branches)")}:
                db.execute("ALTER TABLE branches ADD COLUMN memory INTEGER REFERENCES versions")
            db.execute("UPDATE branches SET memory=anchor WHERE memory IS NULL")
            if "memory_ready" not in {c["name"] for c in db.execute("PRAGMA table_info(branches)")}:
                db.execute(
                    "ALTER TABLE branches ADD COLUMN memory_ready INTEGER NOT NULL DEFAULT 0"
                )
                # Older versions also saved empty rows and queued an initial read (-1).
                # Only real prior coverage or verified cards establish existing memory.
                db.execute("""UPDATE branches SET memory_ready=(
                    EXISTS(SELECT 1 FROM coverage WHERE version=branches.memory AND json_array_length(units)>0)
                    OR EXISTS(SELECT 1 FROM knowledge WHERE version=branches.memory AND json_array_length(cards)>0)
                )""")
            db.execute("""UPDATE branches SET learn=0 WHERE learn<>0 AND
                       (learn<0 OR memory_ready=0 OR anchor!=tip OR learn!=memory)""")
            # Preserve old receipts and snapshots, but never run queued reviews on startup.
            db.execute(
                """UPDATE runs SET state='已停止', updated=?, result=json_set(result,'$.error',?)
                   WHERE state='排隊中' AND json_type(result,'$.handoff')='object'""",
                (now(), "舊版交接已停止。請在工作台貼上 Codex 對話連結後重新審查。"),
            )
            # Upgrade from the visible baseline only. Historical worktrees may
            # contain local files the user has never agreed to index.
            db.execute("""UPDATE projects SET settings=json_set(settings,'$.file_index',
                json((SELECT json_group_array(key) FROM versions v,json_each(v.files)
                 WHERE v.id=projects.current))) WHERE json_type(settings,'$.file_index') IS NULL""")

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.file, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def all(self, sql, *args):
        with self.connection() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def one(self, sql, *args):
        rows = self.all(sql, *args)
        if not rows:
            raise Problem("找不到這筆資料，請重新整理。")
        return rows[0]

    def execute(self, sql, *args):
        with self.connection(True) as db:
            return db.execute(sql, args).lastrowid

    def pref(self, key, default=None):
        rows = self.all("SELECT val FROM preferences WHERE key=?", key)
        return json.loads(rows[0]["val"]) if rows else default

    def set_pref(self, key, val):
        self.execute("INSERT OR REPLACE INTO preferences VALUES(?,?)", key, dump(val))

    def _save(self, db, pid, snap):
        manifest = {n: digest(txt) for n, txt in snap.files.items()}
        sig = snap.signature()
        data = dump(snap.skipped)
        found = db.execute(
            "SELECT id FROM versions WHERE project=? AND sig=? AND rev=? AND skipped=?",
            (pid, sig, snap.rev, data),
        ).fetchone()
        if found:
            return found["id"]
        known = set()
        hashes = list(set(manifest.values()))
        for i in range(0, len(hashes), 500):
            part = hashes[i : i + 500]
            known.update(
                r[0]
                for r in db.execute(
                    "SELECT hash FROM blobs WHERE hash IN (" + ",".join("?" * len(part)) + ")", part
                )
            )
        for name, h in manifest.items():
            if h not in known:
                db.execute(
                    "INSERT INTO blobs VALUES(?,?)",
                    (h, zlib.compress(snap.files[name].encode(), 3)),
                )
                known.add(h)
        return db.execute(
            "INSERT INTO versions(project,sig,rev,files,skipped,created) VALUES(?,?,?,?,?,?)",
            (pid, sig, snap.rev, dump(manifest), data, now()),
        ).lastrowid

    def save(self, pid, snap):
        with self.connection(True) as db:
            return self._save(db, pid, snap)

    def snapshot(self, vid, *, paths=None):
        with self.connection() as db:
            row = db.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
            if not row:
                raise Problem("找不到版本快照。")
            manifest = json.loads(row["files"])
            if paths is not None:
                manifest = {n: h for n, h in manifest.items() if n in paths}
            content = {}
            hashes = list(set(manifest.values()))
            for i in range(0, len(hashes), 500):
                part = hashes[i : i + 500]
                for h, data in db.execute(
                    "SELECT hash,data FROM blobs WHERE hash IN (" + ",".join("?" * len(part)) + ")",
                    part,
                ):
                    content[h] = zlib.decompress(data).decode()
            snap = Snapshot(
                {n: content[h] for n, h in manifest.items()}, json.loads(row["skipped"]), row["rev"]
            )
            if paths is not None:
                if any(digest(text) != manifest[n] for n, text in snap.files.items()):
                    raise Problem("本機版本完整性檢查失敗。")
            elif snap.signature() != row["sig"]:
                raise Problem("本機版本完整性檢查失敗。")
            return snap

    def manifest(self, vid):
        row = self.one("SELECT * FROM versions WHERE id=?", vid)
        for key in ["files", "skipped"]:
            row[key] = json.loads(row[key])
        return row

    def add(self, root, label, ref, patterns, snap, settings=None):
        if not snap.files:
            raise Problem("沒有可分析的 UTF-8 文字檔。請檢查基準與排除規則。")
        if self.folder.is_relative_to(Path(root).resolve()):
            raise Problem("專案包含循跡的資料目錄，請縮小專案範圍。")
        settings = dict(settings or {})
        with self.connection(True) as db:
            pid = db.execute(
                "INSERT INTO projects(root,label,ref,patterns,settings,created) VALUES(?,?,?,?,?,?)",
                (
                    str(root),
                    label,
                    ref,
                    patterns,
                    dump(DEFAULTS | settings | {"file_index": sorted(snap.files)}),
                    now(),
                ),
            ).lastrowid
            vid = self._save(db, pid, snap)
            db.execute("UPDATE projects SET base=?,current=? WHERE id=?", (vid, vid, pid))
            db.execute(
                "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
                (pid, vid, "建立基準", now()),
            )
        return pid

    def projects(self):
        return self.all("SELECT id,root,label,ref,created FROM projects ORDER BY id DESC")

    def project(self, pid):
        row = self.one("SELECT * FROM projects WHERE id=?", pid)
        saved = json.loads(row["settings"])
        saved.pop("handoff", None)
        if "file_index" not in saved:
            saved["file_index"] = sorted(self.manifest(row["current"])["files"])
        row["settings"] = DEFAULTS | saved
        # Old projects with no AI memory may have been deliberately used offline.
        if "auto_memory" not in saved:
            row["settings"]["auto_memory"] = bool(
                self.done(row["current"]) or self.done(row["base"])
            )
        return row

    def _change_patterns(self, db, p, after, patterns):
        from .baseline import excluded_parent, inherited, scoped_snapshot
        from .files import reason

        pid = p["id"]
        if db.execute(
            "SELECT 1 FROM runs WHERE project=? AND state IN ('排隊中','執行中') LIMIT 1", (pid,)
        ).fetchone():
            raise Problem("請先等待執行中或排隊中的任務結束，再調整排除規則。")
        fixed = not self.manifest(p["base"])["rev"]
        protected = {pin["path"]: "鎖定原文" for pin in after["pins"]}
        for name in after["file_index"]:
            if name.rsplit("/", 1)[-1].casefold() in ("agents.md", "agents.override.md"):
                protected[name] = "專案規範"
        blocked = [
            f"{name}（{kind}）"
            for name, kind in sorted(protected.items())
            if reason(name, patterns) or (fixed and excluded_parent(name, patterns))
        ]
        if blocked:
            raise Problem("排除規則包含受保護檔案，請調整範圍。\n" + "\n".join(blocked))
        # Only an individual unexclude is consent for a previously unseen file.
        # Removing a directory/glob must leave new descendants pending.
        old_rules = set(p["patterns"].splitlines())
        new_rules = set(patterns.splitlines())
        restored = {
            name
            for name, why in self.manifest(p["current"])["skipped"].items()
            if why == "自訂排除"
            and not reason(name, patterns)
            and ("/" + name in old_rules or "!/" + name in new_rules)
        }
        after["file_index"] = sorted(set(after["file_index"]) | restored)
        mapped = {}

        def project_version(vid):
            if vid in mapped:
                return mapped[vid]
            snap = scoped_snapshot(self, p, vid, patterns, set(after["file_index"]))
            if any(
                name.rsplit("/", 1)[-1].casefold() in ("agents.md", "agents.override.md")
                and why == "自訂排除"
                for name, why in snap.skipped.items()
            ):
                raise Problem("排除規則包含 AGENTS.md 或 AGENTS.override.md，請縮小排除範圍。")
            new = mapped[vid] = self._save(db, pid, snap)
            if new != vid:
                cards, done = inherited(self, vid, snap)
                self._merge_memory(db, new, cards, done)
            return new

        base = project_version(p["base"])
        after["scoped_base"] = base
        if fixed:
            after["folder_version"] = base
        current = (
            base
            if fixed and not self.manifest(p["current"])["rev"]
            else project_version(p["current"])
        )
        if not json.loads(
            db.execute("SELECT files FROM versions WHERE id=?", (current,)).fetchone()[0]
        ):
            raise Problem("排除後沒有可分析的文字檔，請縮小排除範圍。")
        for row in db.execute("SELECT * FROM branches WHERE project=?", (pid,)).fetchall():
            db.execute(
                "UPDATE branches SET tip=?,anchor=?,memory=?,learn=0 WHERE project=? AND ref=?",
                (
                    project_version(row["tip"]),
                    project_version(row["anchor"]),
                    project_version(row["memory"]),
                    pid,
                    row["ref"],
                ),
            )
        after["exclusion_revision"] = p["settings"].get("exclusion_revision", 0) + 1
        db.execute("UPDATE projects SET patterns=?,current=? WHERE id=?", (patterns, current, pid))
        db.execute(
            "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
            (pid, current, "專案排除規則更新\n" + (patterns or "（清空）"), now()),
        )

    def configure(self, pid, opts, *, patterns=None):
        with self.connection(True) as db:
            row = db.execute("SELECT settings,current FROM projects WHERE id=?", (pid,)).fetchone()
            p = self.project(pid)
            before = p["settings"]
            after = before | opts
            if not after["auto_memory"]:
                db.execute("UPDATE branches SET learn=0 WHERE project=? AND learn!=0", (pid,))
            if patterns is not None and patterns != p["patterns"]:
                self._change_patterns(db, p, after, patterns)
            if before["pins"] != after["pins"]:
                if len(dump(after["pins"])) > 10000:
                    raise Problem("鎖定的原文合計超過 10,000 字。請縮小選取內容。")
                for name, group, other in [
                    ("鎖定", after["pins"], before["pins"]),
                    ("解除鎖定", before["pins"], after["pins"]),
                ]:
                    for pin in group:
                        if pin not in other:
                            db.execute(
                                "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
                                (
                                    pid,
                                    row["current"],
                                    name + "原文  " + pin["path"] + "\n" + pin["quote"],
                                    now(),
                                ),
                            )
            if before["rules"] != after["rules"]:
                db.execute(
                    "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
                    (pid, row["current"], "手動規範更新\n" + (after["rules"] or "（清空）"), now()),
                )
            db.execute("UPDATE projects SET settings=? WHERE id=?", (dump(after), pid))

    def decide_index(self, project, selected, dismissed):
        """Save a user choice and project newly approved paths onto tracked commits."""
        from .baseline import inherited
        from .changes import project_root
        from .files import MAX_FILES, MAX_TOTAL, capture, reason

        pid = project["id"]
        with self.connection(True) as db:
            p = self.project(pid)
            if (p["current"], p["patterns"], p["settings"]) != (
                project["current"],
                project["patterns"],
                project["settings"],
            ):
                raise Problem("專案設定已變動，請重新確認新增檔案。")
            settings = p["settings"]
            if any(reason(n, p["patterns"]) for n in selected | dismissed):
                raise Problem("新增檔案與排除規則衝突，請重新確認。")
            settings["index_dismissed"] = sorted(
                (set(settings.get("index_dismissed", [])) | dismissed) - selected
            )
            selected = selected - set(settings["file_index"])
            if selected:
                settings["file_index"] = sorted(set(settings["file_index"]) | selected)
                remap = {}

                def include(vid):
                    if vid in remap:
                        return remap[vid]
                    m = self.manifest(vid)
                    if not m["rev"]:
                        return vid
                    # Preserve the original bytes of every indexed file. Read only
                    # the newly selected paths, at this exact immutable commit.
                    extra = capture(project_root(p), m["rev"], p["patterns"], allowed=selected)
                    if not extra.files and not selected.intersection(extra.skipped):
                        remap[vid] = vid
                        return vid
                    old = self.snapshot(vid)
                    snap = Snapshot(old.files | extra.files, old.skipped | extra.skipped, old.rev)
                    if snap.size > MAX_TOTAL or len(snap.files) > MAX_FILES:
                        raise Problem("納入後超過 96 MiB 或 30,000 個文字檔，請縮小選取範圍。")
                    new = remap[vid] = self._save(db, pid, snap)
                    self._merge_memory(db, new, *inherited(self, vid, snap))
                    return new

                current = include(p["current"])
                db.execute("UPDATE projects SET current=? WHERE id=?", (current, pid))
                for row in db.execute("SELECT * FROM branches WHERE project=?", (pid,)).fetchall():
                    db.execute(
                        "UPDATE branches SET tip=?,anchor=?,memory=? WHERE project=? AND ref=?",
                        (
                            include(row["tip"]),
                            include(row["anchor"]),
                            include(row["memory"]),
                            pid,
                            row["ref"],
                        ),
                    )
            db.execute("UPDATE projects SET settings=? WHERE id=?", (dump(settings), pid))

    def forget(self, pid):
        with self.connection(True) as db:
            db.execute("DELETE FROM projects WHERE id=?", (pid,))
            db.execute(
                "DELETE FROM blobs WHERE hash NOT IN (SELECT j.value FROM versions v,json_each(v.files) j)"
            )

    @staticmethod
    def _run_input(db, pid, mode, initial):
        # Freeze approved rules together with the task. Neither a later library edit
        # nor an imported request may replace them during retry or adjudication.
        data = dict(initial or {})
        data.pop("shared_rules", None)
        if mode in ("審查變更", "審查提交") and (rules := active_rules_in(db, pid)):
            data["shared_rules"] = rules
        return data

    def new_run(self, pid, mode, request, initial=None):
        with self.connection(True) as db:
            p = db.execute("SELECT current FROM projects WHERE id=?", (pid,)).fetchone()
            if not p:
                raise Problem("找不到專案，請重新整理。")
            result = dump(self._run_input(db, pid, mode, initial))
            return db.execute(
                "INSERT INTO runs(project,mode,request,state,parent,result,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                (pid, mode, request, "執行中", p["current"], result, now(), now()),
            ).lastrowid

    def run(self, rid):
        r = self.one("SELECT * FROM runs WHERE id=?", rid)
        r["result"] = json.loads(r["result"])
        return r

    def runs(self, pid):
        return self.all(
            "SELECT id,mode,request,state,created,updated,parent,source,target FROM runs WHERE project=? ORDER BY id DESC",
            pid,
        )

    def has_review(self, pid):
        return bool(
            self.all(
                """SELECT 1 FROM runs WHERE project=? AND mode IN ('審查變更','審查提交')
                   AND (json_extract(result,'$.rounds[0].review_complete')=1
                        OR json_type(result,'$.rounds[0].test') IS NOT NULL) LIMIT 1""",
                pid,
            )
        )

    def delete_run(self, pid, rid):
        """Remove one report and its history without changing shared snapshots or waivers."""
        with self.connection(True) as db:
            row = db.execute(
                "SELECT state FROM runs WHERE project=? AND id=?", (pid, rid)
            ).fetchone()
            if not row:
                raise Problem("找不到此專案的任務紀錄。")
            if row["state"] in ("執行中", "排隊中"):
                raise Problem("執行中或排隊中的任務無法刪除。")
            db.execute("DELETE FROM revisions WHERE project=? AND run=?", (pid, rid))
            # Events, cached responses and legacy receipts reference runs with ON DELETE CASCADE.
            db.execute("DELETE FROM runs WHERE project=? AND id=?", (pid, rid))

    def update(self, rid, **kwargs):
        if not set(kwargs) <= {"state", "result", "parent", "source", "target", "request"}:
            raise ValueError()
        if "result" in kwargs:
            kwargs["result"] = dump(kwargs["result"])
        kwargs["updated"] = now()
        self.execute(
            "UPDATE runs SET " + ",".join(k + "=?" for k in kwargs) + " WHERE id=?",
            *kwargs.values(),
            rid,
        )

    def event(self, rid, text):
        self.execute("INSERT INTO events(run,stamp,message) VALUES(?,?,?)", rid, now(), text)

    def events(self, rid):
        return self.all("SELECT stamp,message FROM events WHERE run=? ORDER BY id", rid)

    def cached(self, rid, key):
        stored = self.all("SELECT body FROM cache WHERE run=? AND key=?", rid, key)
        return json.loads(stored[0]["body"]) if stored else None

    def cache(self, rid, key, body):
        self.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)", rid, key, dump(body))

    def cards(self, vid):
        found = self.all("SELECT cards FROM knowledge WHERE version=?", vid)
        return json.loads(found[0]["cards"]) if found else []

    def rulings(self, pid):
        rows = self.all(
            """SELECT runs.id, json_extract(runs.result,'$.rulings') AS decisions
            FROM revisions JOIN runs ON revisions.run=runs.id
            WHERE revisions.project=? AND runs.project=? AND runs.state IN ('已驗收','已套用','已結案')
              AND json_type(runs.result,'$.rulings')='array'
            ORDER BY revisions.id DESC""",
            pid,
            pid,
        )
        return [
            rule | {"task": row["id"]}
            for row in rows
            for rule in reversed(json.loads(row["decisions"]))
        ]

    def related_history(self, pid, paths):
        # Only confirmed, relevant prior requests. Do not re-send old chat excerpts.
        rows = self.all(
            """SELECT r.request,json_extract(r.result,'$.changes') AS paths FROM revisions h
          JOIN runs r ON h.run=r.id WHERE h.project=? AND r.project=?
          AND r.state IN ('已結案','已驗收','已套用')
          AND json_type(r.result,'$.imported') IS NULL AND r.request!=''
          ORDER BY h.id DESC LIMIT 60""",
            pid,
            pid,
        )
        changed = set(paths)
        return [
            row["request"]
            for row in rows
            if row["paths"] and changed.intersection(json.loads(row["paths"]))
        ][:8]

    def history(self, pid):
        return self.all("SELECT * FROM revisions WHERE project=? ORDER BY id DESC", pid)

    def last_memory(self, pid, vid):
        rows = self.all(
            "SELECT state, json_extract(result, '$.remaining') AS remaining FROM runs "
            "WHERE project=? AND parent=? AND mode='建立記憶' ORDER BY id DESC LIMIT 1",
            pid,
            vid,
        )
        return rows[0] if rows else None

    def done(self, vid):
        found = self.all("SELECT units FROM coverage WHERE version=?", vid)
        return json.loads(found[0]["units"]) if found else []

    def remember(self, vid, cards, done):
        with self.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO knowledge VALUES(?,?)", (vid, dump(cards)))
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (vid, dump(sorted(done))))

    def inherit_memory(self, vid, cards, done):
        with self.connection(True) as db:
            self._merge_memory(db, vid, cards, done)

    def branch(self, pid, ref):
        rows = self.all("SELECT * FROM branches WHERE project=? AND ref=?", pid, ref)
        return rows[0] if rows else None

    def memory_version(self, project):
        branch = self.branch(project["id"], project["ref"])
        return branch["memory"] if branch else project["current"]

    @staticmethod
    def can_update_memory(project, branch):
        return bool(
            branch
            and branch["memory_ready"]
            and project["settings"]["auto_memory"]
            and branch["memory"] != branch["tip"]
        )

    def tracked_review(self, branch):
        """Find the last decision or attempt for exactly this branch interval."""
        rows = self.all(
            """SELECT id,state,json_extract(result,'$.policy') AS policy,
                      json_extract(result,'$.closure') AS closure
               FROM runs WHERE project=? AND mode='審查提交' AND
               ((parent=? AND target=? AND json_extract(result,'$.scope.kind')='range'
                 AND json_extract(result,'$.scope.branch')=?
                 AND coalesce(json_extract(result,'$.scope.target_branch'),?)=?)
                OR (target IS NULL AND json_extract(result,'$.memory_review')=1
                 AND json_extract(result,'$.interval_branch')=?
                 AND json_extract(result,'$.interval[0]')=?
                 AND json_extract(result,'$.interval[1]')=?))
               ORDER BY id DESC LIMIT 1""",
            branch["project"],
            branch["anchor"],
            branch["tip"],
            branch["ref"],
            branch["ref"],
            branch["ref"],
            branch["ref"],
            branch["anchor"],
            branch["tip"],
        )
        return rows[0] if rows else None

    def use_memory(self, project, vid, *, manual=False):
        """Publish only a completed selection. A manual choice never clears a review."""
        with self.connection(True) as db:
            current = db.execute("SELECT * FROM projects WHERE id=?", (project["id"],)).fetchone()
            if not current or any(current[k] != project[k] for k in ("ref", "current", "patterns")):
                raise Problem("記憶分析期間基準已變更，請重新選擇。")
            opts = json.loads(current["settings"])
            if opts.get("file_index") != project["settings"]["file_index"] or (
                not manual
                and opts.get("auto_memory", project["settings"]["auto_memory"])
                != project["settings"]["auto_memory"]
            ):
                raise Problem("檔案索引或記憶模式已變更，請重新建立記憶。")
            if not db.execute(
                "UPDATE branches SET memory=?,learn=0,memory_ready=1 WHERE project=? AND ref=? AND tip=? "
                "AND (? OR anchor=tip) AND EXISTS(SELECT 1 FROM versions WHERE id=? AND project=?)",
                (
                    vid,
                    project["id"],
                    project["ref"],
                    project["current"],
                    manual,
                    vid,
                    project["id"],
                ),
            ).rowcount:
                raise Problem("待核對範圍已變更，未切換記憶版本。")

    def follow(self, project, ref, snap, anchor, cards, done, *, keep_memory=True):
        """Only a verified branch tip may move the active baseline."""
        pid = project["id"]
        with self.connection(True) as db:
            vid = self._save(db, pid, snap)
            if (
                db.execute(
                    "UPDATE projects SET ref=?,current=? WHERE id=? AND ref=? AND current=? AND patterns=?",
                    (ref, vid, pid, project["ref"], project["current"], project["patterns"]),
                ).rowcount
                != 1
            ):
                raise Problem("基準已變動，請重新整理分支。")
            previous = db.execute(
                "SELECT tip,learn,memory,memory_ready FROM branches WHERE project=? AND ref=?",
                (pid, ref),
            ).fetchone()
            memory = previous["memory"] if previous else anchor or vid
            if not keep_memory:
                memory = vid
            learn = previous["learn"] if keep_memory and previous and previous["tip"] == vid else 0
            db.execute(
                """INSERT OR REPLACE INTO branches(project,ref,tip,anchor,learn,stamp,memory,memory_ready)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (
                    pid,
                    ref,
                    vid,
                    anchor or vid,
                    int(learn),
                    now(),
                    memory,
                    previous["memory_ready"] if keep_memory and previous else 0,
                ),
            )
            self._merge_memory(db, vid, cards, done)
            if project["current"] != vid or project["ref"] != ref:
                db.execute(
                    "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
                    (pid, vid, "同步基準分支  " + ref, now()),
                )
        return vid

    @staticmethod
    def _merge_memory(db, vid, cards, done):
        if not cards and not done:
            return
        current_cards = db.execute("SELECT cards FROM knowledge WHERE version=?", (vid,)).fetchone()
        existing = json.loads(current_cards[0]) if current_cards else []
        merged = {dump(c): c for c in cards + existing}
        current_done = db.execute("SELECT units FROM coverage WHERE version=?", (vid,)).fetchone()
        units = set(done) | (set(json.loads(current_done[0])) if current_done else set())
        db.execute(
            "INSERT OR REPLACE INTO knowledge VALUES(?,?)", (vid, dump(list(merged.values())))
        )
        db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (vid, dump(sorted(units))))

    def claim_memory(self, project):
        """Consume only a confirmed delta from a branch with established memory."""
        key = project["id"], project["ref"], project["current"]
        with self.connection(True) as db:
            row = db.execute(
                "SELECT * FROM branches WHERE project=? AND ref=? AND tip=?", key
            ).fetchone()
            if row and row["learn"]:
                db.execute("UPDATE branches SET learn=0 WHERE project=? AND ref=? AND tip=?", key)
                if (
                    row["anchor"] == row["tip"]
                    and row["learn"] == row["memory"]
                    and self.can_update_memory(project, row)
                ):
                    return row["learn"]
        return 0

    def _advance(self, db, run, ref):
        # Only approval of the exact tracked interval may queue an update.
        project = self.project(run["project"])
        return db.execute(
            """UPDATE branches SET anchor=tip,
               learn=CASE WHEN ? AND memory_ready AND memory!=tip THEN memory ELSE 0 END
               WHERE project=? AND ref=? AND anchor=? AND tip=?""",
            (project["settings"]["auto_memory"], run["project"], ref, run["parent"], run["target"]),
        ).rowcount

    def acknowledge(self, rid):
        """Acknowledge an empty tracked interval without claiming AI review."""
        with self.connection(True) as db:
            row = db.execute(
                """SELECT r.* FROM runs r JOIN versions a ON a.id=r.parent
                JOIN versions b ON b.id=r.target WHERE r.id=? AND r.state='無差異'
                AND a.sig=b.sig AND a.project=r.project AND b.project=r.project
                AND json_extract(r.result,'$.scope.kind')='range'""",
                (rid,),
            ).fetchone()
            if not row:
                raise Problem("這筆任務並非空白的提交範圍。")
            scope = json.loads(row["result"])["scope"]
            branch = scope["branch"]
            if scope.get("target_branch", branch) != branch:
                raise Problem("跨分支比較無法核對單一分支的待核對提交。")
            changed = self._advance(db, row, branch)
            if not changed:
                raise Problem("待核對範圍已改變，請選擇最新的範圍。")
            db.execute("UPDATE runs SET state='已核對',updated=? WHERE id=?", (now(), rid))

    def close_items(self, rid):
        """Close the task only. Never advance branch memory or publish a revision."""
        from .disputes import can_close_items

        with self.connection(True) as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if not row:
                raise Problem("找不到此任務，請重新整理。")
            result = json.loads(row["result"])
            if not can_close_items(dict(row) | {"result": result}):
                raise Problem("此任務目前無法逐項結案，請重新查看處理結果。")
            result["closure"] = "items"
            stamp = now()
            db.execute(
                "UPDATE runs SET state='已結案',result=?,updated=? WHERE id=?",
                (dump(result), stamp, rid),
            )
            message = "已依逐項複核結果結案。專案記憶與待核對提交維持原狀。"
            db.execute("INSERT INTO events(run,stamp,message) VALUES(?,?,?)", (rid, stamp, message))
            return message

    def conclude(self, rid):
        from .baseline import project_ref

        with self.connection(True) as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if row["state"] != "待結案" or not row["target"]:
                raise Problem("此任務尚未符合結案條件。")
            pid = row["project"]
            scope = json.loads(row["result"])["scope"]
            if not db.execute(
                "SELECT id FROM versions WHERE id=? AND project=?", (row["target"], pid)
            ).fetchone():
                raise Problem("版本與專案不符。")
            if scope["kind"] == "range":
                # A different range must never clear the outstanding interval.
                if scope.get("target_branch", scope["branch"]) == scope["branch"]:
                    self._advance(db, row, scope["branch"])
            elif scope.get("pinned"):
                if not db.execute(
                    """SELECT p.id FROM projects p JOIN versions v ON p.id=v.project
                       WHERE p.id=? AND p.ref=? AND v.id=? AND v.rev=?""",
                    (pid, project_ref(scope), row["parent"], scope["base"]),
                ).fetchone():
                    raise Problem("基準分支或指定提交已變動，請重新審查。")
            elif not db.execute(
                "SELECT id FROM projects WHERE id=? AND current=? AND ref=?",
                (pid, scope.get("baseline_id", row["parent"]), scope["branch"]),
            ).fetchone():
                raise Problem("基準已變動，請重新審查。")
            db.execute(
                "INSERT INTO revisions(project,version,run,reason,stamp) VALUES(?,?,?,?,?)",
                (pid, row["target"], rid, row["request"] or "審查變更", now()),
            )
            db.execute("UPDATE runs SET state='已結案',updated=? WHERE id=?", (now(), rid))

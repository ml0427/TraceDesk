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

DEFAULTS = dict(
    model="",
    effort="medium",
    auto_memory=True,
    remote=True,
    handoff=True,
    handoff_tests=False,
    batch=6,
    timeout=600,
    tests="",
    rules="",
    pins=[],
)
TERMINAL = {"完成", "已套用", "已驗收", "已結案", "已捨棄", "無差異"}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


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
 learn INTEGER NOT NULL DEFAULT 0, stamp TEXT NOT NULL, PRIMARY KEY(project,ref));
CREATE TABLE IF NOT EXISTS handoffs(
 token TEXT NOT NULL, run INTEGER PRIMARY KEY REFERENCES runs ON DELETE CASCADE,
 received INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS handoff_key ON handoffs(token,received);
PRAGMA user_version=2;
"""


class Store:
    def __init__(self, folder=None):
        self.folder = Path(folder or app_dir()).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file = self.folder / "memory.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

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

    def snapshot(self, vid):
        with self.connection() as db:
            row = db.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
            if not row:
                raise Problem("找不到版本快照。")
            manifest = json.loads(row["files"])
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
            if snap.signature() != row["sig"]:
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
        with self.connection(True) as db:
            pid = db.execute(
                "INSERT INTO projects(root,label,ref,patterns,settings,created) VALUES(?,?,?,?,?,?)",
                (str(root), label, ref, patterns, dump(DEFAULTS | (settings or {})), now()),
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
        row["settings"] = DEFAULTS | saved
        # Old projects with no AI memory may have been deliberately used offline.
        if "auto_memory" not in saved:
            row["settings"]["auto_memory"] = bool(
                self.done(row["current"]) or self.done(row["base"])
            )
        return row

    def configure(self, pid, opts):
        with self.connection(True) as db:
            row = db.execute("SELECT settings,current FROM projects WHERE id=?", (pid,)).fetchone()
            before = self.project(pid)["settings"]
            after = before | opts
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

    def forget(self, pid):
        with self.connection(True) as db:
            db.execute("DELETE FROM projects WHERE id=?", (pid,))
            db.execute(
                "DELETE FROM blobs WHERE hash NOT IN (SELECT j.value FROM versions v,json_each(v.files) j)"
            )

    def new_run(self, pid, mode, request, initial=None):
        p = self.project(pid)
        return self.execute(
            "INSERT INTO runs(project,mode,request,state,parent,result,created,updated) VALUES(?,?,?,?,?,?,?,?)",
            pid,
            mode,
            request,
            "執行中",
            p["current"],
            dump(initial or {}),
            now(),
            now(),
        )

    def run(self, rid):
        r = self.one("SELECT * FROM runs WHERE id=?", rid)
        r["result"] = json.loads(r["result"])
        return r

    def runs(self, pid):
        return self.all(
            "SELECT id,mode,request,state,created,updated,parent,source,target FROM runs WHERE project=? ORDER BY id DESC",
            pid,
        )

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

    def done(self, vid):
        found = self.all("SELECT units FROM coverage WHERE version=?", vid)
        return json.loads(found[0]["units"]) if found else []

    def remember(self, vid, cards, done):
        with self.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO knowledge VALUES(?,?)", (vid, dump(cards)))
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (vid, dump(sorted(done))))

    def branch(self, pid, ref):
        rows = self.all("SELECT * FROM branches WHERE project=? AND ref=?", pid, ref)
        return rows[0] if rows else None

    def follow(self, project, ref, snap, anchor, cards, done, learn):
        """Only a verified branch tip may move the active baseline."""
        pid = project["id"]
        with self.connection(True) as db:
            vid = self._save(db, pid, snap)
            if (
                db.execute(
                    "UPDATE projects SET ref=?,current=? WHERE id=? AND ref=? AND current=?",
                    (ref, vid, pid, project["ref"], project["current"]),
                ).rowcount
                != 1
            ):
                raise Problem("基準已變動，請重新整理分支。")
            previous = db.execute(
                "SELECT tip,learn FROM branches WHERE project=? AND ref=?", (pid, ref)
            ).fetchone()
            if previous and previous["tip"] == vid:
                learn = previous["learn"]
            db.execute(
                """INSERT OR REPLACE INTO branches(project,ref,tip,anchor,learn,stamp)
                   VALUES(?,?,?,?,?,?)""",
                (pid, ref, vid, anchor or vid, int(learn), now()),
            )
            current_cards = db.execute(
                "SELECT cards FROM knowledge WHERE version=?", (vid,)
            ).fetchone()
            existing = json.loads(current_cards[0]) if current_cards else []
            merged = {dump(c): c for c in cards + existing}
            current_done = db.execute(
                "SELECT units FROM coverage WHERE version=?", (vid,)
            ).fetchone()
            units = set(done) | (set(json.loads(current_done[0])) if current_done else set())
            db.execute(
                "INSERT OR REPLACE INTO knowledge VALUES(?,?)", (vid, dump(list(merged.values())))
            )
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (vid, dump(sorted(units))))
            if project["current"] != vid or project["ref"] != ref:
                db.execute(
                    "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
                    (pid, vid, "同步本機分支  " + ref, now()),
                )
        return vid

    def claim_memory(self, project):
        """Return zero if idle, -1 for initial coverage, otherwise the prior tip."""
        key = project["id"], project["ref"], project["current"]
        with self.connection(True) as db:
            row = db.execute(
                "SELECT learn FROM branches WHERE project=? AND ref=? AND tip=?", key
            ).fetchone()
            if row and row[0]:
                db.execute("UPDATE branches SET learn=0 WHERE project=? AND ref=? AND tip=?", key)
                return row[0]
        return 0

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
            branch = json.loads(row["result"])["scope"]["branch"]
            changed = db.execute(
                "UPDATE branches SET anchor=tip WHERE project=? AND ref=? AND anchor=? AND tip=?",
                (row["project"], branch, row["parent"], row["target"]),
            ).rowcount
            if not changed:
                raise Problem("待核對範圍已改變，請選擇最新的範圍。")
            db.execute("UPDATE runs SET state='已核對',updated=? WHERE id=?", (now(), rid))

    def conclude(self, rid):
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
                db.execute(
                    """UPDATE branches SET anchor=tip
                       WHERE project=? AND ref=? AND anchor=? AND tip=?""",
                    (pid, scope["branch"], row["parent"], row["target"]),
                )
            elif not db.execute(
                "SELECT id FROM projects WHERE id=? AND current=? AND ref=?",
                (pid, row["parent"], scope["branch"]),
            ).fetchone():
                raise Problem("基準已變動，請重新審查。")
            db.execute(
                "INSERT INTO revisions(project,version,run,reason,stamp) VALUES(?,?,?,?,?)",
                (pid, row["target"], rid, row["request"] or "審查變更", now()),
            )
            db.execute("UPDATE runs SET state='已結案',updated=? WHERE id=?", (now(), rid))

    def enqueue(self, project, base, work, result, token, timestamp):
        """Persist both endpoints and the receipt atomically before returning to the caller."""
        pid = project["id"]
        with self.connection(True) as db:
            previous = db.execute(
                """SELECT h.run FROM handoffs h JOIN runs r ON r.id=h.run
                   WHERE h.token=? AND (h.received>=? OR r.state IN ('排隊中','執行中'))
                   AND r.state NOT IN ('已停止','失敗','已捨棄','中斷') ORDER BY h.run DESC LIMIT 1""",
                (token, timestamp - 60),
            ).fetchone()
            if previous:
                return previous[0], False
            row = db.execute("SELECT ref,settings FROM projects WHERE id=?", (pid,)).fetchone()
            if (
                not row
                or row["ref"] != project["ref"]
                or not json.loads(row["settings"]).get("handoff", True)
            ):
                raise Problem("專案設定已變更，請重新交接。")
            parent = self._save(db, pid, base)
            target = self._save(db, pid, work)
            rid = db.execute(
                """INSERT INTO runs(project,mode,request,state,parent,source,target,result,created,updated)
                   VALUES(?, '審查變更', '', '排隊中', ?, ?, ?, ?, ?, ?)""",
                (pid, parent, target, target, dump(result), now(), now()),
            ).lastrowid
            db.execute("INSERT INTO handoffs VALUES(?,?,?)", (token, rid, timestamp))
        return rid, True

    def next_handoff(self):
        rows = self.all(
            """SELECT r.id,r.project FROM runs r JOIN handoffs h ON h.run=r.id
               WHERE r.state='排隊中' ORDER BY r.id LIMIT 1"""
        )
        return rows[0] if rows else None

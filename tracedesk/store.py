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
    fixes=1,
    batch=6,
    timeout=600,
    tests="",
    watch=False,
    autoaccept=False,
    rules="",
    watch_oid="",
    pins=[],
)
TERMINAL = {"完成", "已套用", "已驗收", "已捨棄", "無差異"}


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
PRAGMA user_version=1;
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
        row["settings"] = DEFAULTS | json.loads(row["settings"])
        return row

    def configure(self, pid, opts):
        with self.connection(True) as db:
            row = db.execute("SELECT settings,current FROM projects WHERE id=?", (pid,)).fetchone()
            before = DEFAULTS | json.loads(row["settings"])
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

    def new_run(self, pid, mode, request):
        p = self.project(pid)
        return self.execute(
            "INSERT INTO runs(project,mode,request,state,parent,result,created,updated) VALUES(?,?,?,?,?,?,?,?)",
            pid,
            mode,
            request,
            "執行中",
            p["current"],
            "{}",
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
        if not set(kwargs) <= {"state", "result", "source", "target"}:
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

    def history(self, pid):
        return self.all("SELECT * FROM revisions WHERE project=? ORDER BY id DESC", pid)

    def done(self, vid):
        found = self.all("SELECT units FROM coverage WHERE version=?", vid)
        return json.loads(found[0]["units"]) if found else []

    def remember(self, vid, cards, done):
        with self.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO knowledge VALUES(?,?)", (vid, dump(cards)))
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?)", (vid, dump(sorted(done))))

    def approve(self, rid, cards, done, state):
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if row["state"] not in ("待驗收", "待套用") or not row["target"]:
                raise Problem("此任務尚未符合驗收條件。")
            pid = row["project"]
            changed = db.execute(
                "UPDATE projects SET current=? WHERE id=? AND current=?",
                (row["target"], pid, row["parent"]),
            ).rowcount
            if not changed:
                raise Problem("上次驗收的版本已變動，請重新審查。")
            if not db.execute(
                "SELECT id FROM versions WHERE id=? AND project=?", (row["target"], pid)
            ).fetchone():
                raise Problem("版本與專案不符。")
            db.execute("INSERT OR REPLACE INTO knowledge VALUES(?,?)", (row["target"], dump(cards)))
            db.execute(
                "INSERT OR REPLACE INTO coverage VALUES(?,?)", (row["target"], dump(sorted(done)))
            )
            db.execute(
                "INSERT INTO revisions(project,version,run,reason,stamp) VALUES(?,?,?,?,?)",
                (pid, row["target"], rid, row["request"] or "審查變更", now()),
            )
            db.execute("UPDATE runs SET state=?,updated=? WHERE id=?", (state, now(), rid))

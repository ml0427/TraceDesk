"""User-initiated reclamation of unreferenced project snapshots."""

import json
import sqlite3
from dataclasses import dataclass

from .files import Problem


@dataclass(frozen=True)
class VersionInfo:
    id: int
    created: str
    rev: str
    files: int
    cards: int
    protected: str
    label: str


def _task_versions(result):
    # The main endpoints are columns. Some retries, early review rounds and single
    # decisions also carry private snapshot IDs inside the task.
    yield result.get("incremental")
    yield (result.get("scope") or {}).get("baseline_id")
    yield from result.get("interval") or ()
    for rd in result.get("rounds") or ():
        yield rd.get("target")
    for item in (
        (result.get("rulings") or [])
        + (result.get("fix_queue") or [])
        + [result.get("pending") or {}]
    ):
        yield item.get("reviewed_version")
        yield item.get("decision_version")


def _protected(db, pid):
    project = db.execute("SELECT base,current,settings FROM projects WHERE id=?", (pid,)).fetchone()
    if not project:
        raise Problem("找不到這個專案，請重新開啟設定。")
    reasons = {}

    def keep(vid, reason):
        if type(vid) is int and vid > 0:
            reasons.setdefault(vid, reason)

    keep(project["current"], "目前基準")
    keep(project["base"], "加入專案時的基準")
    opts = json.loads(project["settings"])
    for key in ("scoped_base", "folder_version"):
        keep(opts.get(key), "專案索引基準")
    for branch in db.execute(
        "SELECT ref,tip,anchor,memory,learn FROM branches WHERE project=?", (pid,)
    ):
        for field, purpose in (
            ("tip", "追蹤分支"),
            ("anchor", "上次核對"),
            ("memory", "有效記憶"),
            ("learn", "待更新記憶"),
        ):
            keep(branch[field], f"{purpose} · {branch['ref']}")
    for run in db.execute(
        "SELECT id,parent,source,target,result FROM runs WHERE project=? ORDER BY id DESC", (pid,)
    ):
        reason = f"任務 #{run['id']} 引用"
        for column in ("parent", "source", "target"):
            keep(run[column], reason)
        for vid in _task_versions(json.loads(run["result"])):
            keep(vid, reason)
    return reasons


def preview_versions(store, pid):
    """Read metadata only, on demand. A preview is never permission to delete."""
    with store.connection() as db:
        db.execute("BEGIN")
        protected = _protected(db, pid)
        rows = db.execute(
            """
            SELECT v.id,v.created,v.rev,
            (SELECT count(*) FROM json_each(v.files)) AS files,
            coalesce(json_array_length(k.cards),0) AS cards
            FROM versions v LEFT JOIN knowledge k ON k.version=v.id
            WHERE v.project=? ORDER BY v.created DESC,v.id DESC""",
            (pid,),
        )
        return [
            VersionInfo(
                row["id"],
                row["created"],
                row["rev"],
                row["files"],
                row["cards"],
                protected.get(row["id"], ""),
                "提交快照" if row["rev"] else "本機快照" if row["files"] else "空白快照",
            )
            for row in rows
        ]


def delete_versions(store, pid, ids):
    try:
        return _delete_versions(store, pid, ids)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise Problem("無法清理所選版本，未刪除任何資料。請重新整理後再試。") from exc


def _delete_versions(store, pid, ids):
    """Delete just the confirmed IDs or roll back the entire operation."""
    if not ids or any(type(i) is not int or i <= 0 for i in ids):
        raise Problem("請勾選要清理的舊版本。")
    selected = set(ids)
    with store.connection(True) as db:
        # A running pipeline can reuse a snapshot before it saves the ID in its task.
        if db.execute(
            "SELECT 1 FROM runs WHERE project=? AND state IN ('執行中','排隊中') LIMIT 1", (pid,)
        ).fetchone():
            raise Problem("仍有任務執行中或排隊中，請等任務結束後再清理。")
        protected = _protected(db, pid)
        keys = json.dumps(sorted(selected))
        existing = {
            row[0]
            for row in db.execute(
                "SELECT id FROM versions WHERE project=? AND id IN (SELECT value FROM json_each(?))",
                (pid, keys),
            )
        }
        if existing != selected or not selected.isdisjoint(protected):
            raise Problem(
                "所選版本已變動、仍被使用或不屬於此專案。請重新整理後再選，這次沒有刪除任何版本。"
            )

        # Only reclaim contents from these snapshots. Hashes can be shared across
        # every project, including projects that are not currently open.
        db.execute("CREATE TEMP TABLE candidates(hash TEXT PRIMARY KEY) WITHOUT ROWID")
        db.execute(
            """INSERT OR IGNORE INTO candidates
            SELECT f.value FROM versions v,json_each(v.files) f
            WHERE v.project=? AND v.id IN (SELECT value FROM json_each(?))""",
            (pid, keys),
        )
        db.execute(
            """UPDATE revisions SET version=NULL WHERE project=?
            AND version IN (SELECT value FROM json_each(?))""",
            (pid, keys),
        )
        # versions -> knowledge and coverage are ON DELETE CASCADE.
        count = db.execute(
            """DELETE FROM versions WHERE project=?
            AND id IN (SELECT value FROM json_each(?))""",
            (pid, keys),
        ).rowcount
        if count != len(selected):
            raise Problem("所選版本已變動，已取消本次清理。")
        db.execute("""DELETE FROM blobs WHERE hash IN (
            SELECT hash FROM candidates EXCEPT
            SELECT f.value FROM versions v,json_each(v.files) f
        )""")
        return count

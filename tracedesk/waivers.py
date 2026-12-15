"""User-approved, project-local exceptions for exact unstaged changes."""

from pathlib import PurePosixPath

from .files import Problem, Snapshot, digest


def remembered(db, pid):
    return db.all("SELECT branch,path,run FROM waivers WHERE project=? ORDER BY branch,path", pid)


def forget_rules(db, pid, rows):
    with db.connection(True) as conn:
        conn.executemany(
            "DELETE FROM waivers WHERE project=? AND branch=? AND path=? AND run=?",
            [(pid, r["branch"], r["path"], r["run"]) for r in rows],
        )


def eligible(p, scope, path, old, new):
    return (
        scope["kind"] == "workspace"
        and scope.get("base")
        and path in old.files
        and path in new.files
        and old.files[path] != new.files[path]
        and PurePosixPath(path).name.casefold() not in ("agents.md", "agents.override.md")
        and not any(pin["path"] == path for pin in p["settings"]["pins"])
    )


def validate_rule(p, scope, path, old, new):
    from .git_evidence import local_only

    if not eligible(p, scope, path, old, new) or path not in local_only(p, scope, [path]):
        raise Problem("僅能記住已追蹤、未暫存且未提交的本機修改。規範或鎖定檔案不能略過。")


def remember(db, p, scope, path, old, new, rid):
    validate_rule(p, scope, path, old, new)
    db.execute(
        "INSERT OR REPLACE INTO waivers(project,branch,path,before_hash,after_hash,run) "
        "VALUES(?,?,?,?,?,?)",
        p["id"],
        scope["branch"],
        path,
        digest(old.files[path]),
        digest(new.files[path]),
        rid,
    )


def matching(db, p, scope, old, new):
    if scope["kind"] != "workspace" or not scope.get("base"):
        return set()
    paths = set()
    for rule in db.all(
        "SELECT * FROM waivers WHERE project=? AND branch=?", p["id"], scope["branch"]
    ):
        path = rule["path"]
        if (
            eligible(p, scope, path, old, new)
            and rule["before_hash"] == digest(old.files[path])
            and rule["after_hash"] == digest(new.files[path])
        ):
            paths.add(path)
    if not paths:
        return set()
    from .git_evidence import local_only

    return local_only(p, scope, paths)


def review_view(snap, ignored):
    if not ignored:
        return snap
    return Snapshot(
        {n: v for n, v in snap.files.items() if n not in ignored}, snap.skipped, snap.rev
    )

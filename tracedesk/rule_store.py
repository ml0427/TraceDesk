"""Versioned shared rules. Only explicitly saved fields enter the library."""

import json
from itertools import islice

from .files import Problem

RULE_SCHEMA = """
CREATE TABLE IF NOT EXISTS shared_rules(
 id INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER NOT NULL, name_key TEXT NOT NULL,
 fields TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, stamp TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS shared_rule_name ON shared_rules(name_key) WHERE archived=0;
CREATE TABLE IF NOT EXISTS shared_rule_projects(
 rule_id INTEGER NOT NULL REFERENCES shared_rules ON DELETE CASCADE,
 project INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
 PRIMARY KEY(rule_id,project));
CREATE INDEX IF NOT EXISTS project_rules ON shared_rule_projects(project,rule_id);
CREATE TABLE IF NOT EXISTS shared_rule_history(
 rule_id INTEGER NOT NULL REFERENCES shared_rules, version INTEGER NOT NULL,
 snapshot TEXT NOT NULL, PRIMARY KEY(rule_id,version));
"""

STALE = "共用規範已變更，請重新整理後再試。"


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise Problem("專案、規範編號或版本無效，請重新整理。")
    return value


def _ids(values):
    if isinstance(values, (str, bytes)):
        raise Problem("請重新選擇專案或規範。")
    try:
        return {_id(value) for value in values}
    except TypeError as exc:
        raise Problem("請重新選擇專案或規範。") from exc


def _check_projects(db, projects):
    if projects and not projects <= {r[0] for r in db.execute("SELECT id FROM projects")}:
        raise Problem("選取的專案已不存在，請重新整理。")


def _current(db):
    rows = db.execute("""SELECT id,version,fields,stamp,
        (SELECT json_group_array(project) FROM shared_rule_projects WHERE rule_id=r.id) AS projects
        FROM shared_rules r WHERE archived=0 ORDER BY id""")
    return {
        row["id"]: json.loads(row["fields"])
        | dict(
            id=row["id"],
            version=row["version"],
            stamp=row["stamp"],
            projects=sorted(json.loads(row["projects"])),
        )
        for row in rows
    }


def all_rules(store):
    with store.connection() as db:
        return list(_current(db).values())


def active_rules_in(db, pid):
    """Read the active rules in the same transaction that freezes a review."""
    rows = db.execute(
        """SELECT id,version,fields FROM shared_rules r
        JOIN shared_rule_projects p ON p.rule_id=r.id
        WHERE p.project=? AND r.archived=0 ORDER BY id""",
        (_id(pid),),
    )
    return [json.loads(row["fields"]) | dict(id=row["id"], version=row["version"]) for row in rows]


def active_rules(store, pid):
    with store.connection() as db:
        return active_rules_in(db, pid)


def history(store, rule_id):
    rows = store.all(
        "SELECT snapshot FROM shared_rule_history WHERE rule_id=? ORDER BY version DESC",
        _id(rule_id),
    )
    return [json.loads(row["snapshot"]) for row in rows]


def _check_size(db, projects):
    from .rule_context import MAX_RULE_CHARS, rule_size

    for pid in projects:
        if rule_size(active_rules_in(db, pid)) > MAX_RULE_CHARS:
            raise Problem(
                f"專案 #{pid} 的共用規範超過 {MAX_RULE_CHARS:,} 字，請縮短規範或減少勾選。"
            )


def _version(db, rule_id, expected):
    row = db.execute(
        "SELECT version FROM shared_rules WHERE id=? AND archived=0", (_id(rule_id),)
    ).fetchone()
    if not row or row["version"] != _id(expected):
        raise Problem(STALE)
    return row["version"]


def name_key(rule):
    """Use the same canonical category/title pair for preview and persistence."""
    return json.dumps([rule[key].strip().casefold() for key in ("category", "title")])


def _check_name(db, key, rule_id=0):
    if db.execute(
        "SELECT 1 FROM shared_rules WHERE name_key=? AND archived=0 AND id!=?", (key, rule_id)
    ).fetchone():
        raise Problem("此分類已有同名規範，請編輯原規範或更換名稱。")


def _write(db, fields, projects, rule_id=None, version=0, archived=False):
    from .store import dump, now

    version += 1
    stamp = now()
    params = (version, name_key(fields), dump(fields), archived, stamp)
    if rule_id is None:
        rule_id = db.execute(
            "INSERT INTO shared_rules(version,name_key,fields,archived,stamp) VALUES(?,?,?,?,?)",
            params,
        ).lastrowid
    else:
        db.execute(
            "UPDATE shared_rules SET version=?,name_key=?,fields=?,archived=?,stamp=? WHERE id=?",
            (*params, rule_id),
        )
        db.execute("DELETE FROM shared_rule_projects WHERE rule_id=?", (rule_id,))
    db.executemany(
        "INSERT INTO shared_rule_projects(rule_id,project) VALUES(?,?)",
        ((rule_id, pid) for pid in projects),
    )
    snapshot = fields | dict(
        id=rule_id, version=version, stamp=stamp, projects=sorted(projects), archived=archived
    )
    db.execute(
        "INSERT INTO shared_rule_history(rule_id,version,snapshot) VALUES(?,?,?)",
        (rule_id, version, dump(snapshot)),
    )
    return rule_id


def save_rule(store, fields, projects, *, rule_id=None, expected_version=None):
    from .rule_draft import validate_rule_fields

    fields = validate_rule_fields(fields)
    projects = _ids(projects)
    with store.connection(True) as db:
        if rule_id is None and expected_version is not None:
            raise Problem(STALE)
        version = _version(db, rule_id, expected_version) if rule_id is not None else 0
        _check_projects(db, projects)
        _check_name(db, name_key(fields), rule_id or 0)
        saved = _write(db, fields, projects, rule_id, version)
        _check_size(db, projects)
        return saved


def save_rules(store, rules, projects) -> list[int]:
    """Add a confirmed batch in input order. Never overwrite an existing rule."""
    from .rule_draft import validate_rule_fields

    try:
        batch = list(islice(rules, 101))
    except TypeError as exc:
        raise Problem("請提供規範清單。") from exc
    if not 1 <= len(batch) <= 100:
        raise Problem("一次可新增 1 至 100 條規範。")
    fields = [validate_rule_fields(rule) for rule in batch]
    names = [name_key(rule) for rule in fields]
    if len(set(names)) != len(names):
        raise Problem("本批同一分類有重複的規範名稱，請先確認。")
    projects = _ids(projects)
    with store.connection(True) as db:
        _check_projects(db, projects)
        for key in names:
            _check_name(db, key)
        saved = [_write(db, rule, projects) for rule in fields]
        _check_size(db, projects)
        return saved


def retire_rule(store, rule_id, expected_version):
    with store.connection(True) as db:
        version = _version(db, rule_id, expected_version)
        row = db.execute("SELECT fields FROM shared_rules WHERE id=?", (rule_id,)).fetchone()
        _write(db, json.loads(row["fields"]), set(), rule_id, version, archived=True)


def apply_selection(store, pid, selected_ids, *, expected):
    from .rule_draft import FIELDS

    pid = _id(pid)
    selected = _ids(selected_ids)
    if not isinstance(expected, dict):
        raise Problem(STALE)
    expected = {_id(k): _id(v) for k, v in expected.items()}
    with store.connection(True) as db:
        _check_projects(db, {pid})
        rules = _current(db)
        if (
            expected != {key: rule["version"] for key, rule in rules.items()}
            or not selected <= rules.keys()
        ):
            raise Problem(STALE)
        affected = {pid}
        for key, rule in rules.items():
            projects = set(rule["projects"])
            if (pid in projects) == (key in selected):
                continue
            if key in selected:
                projects.add(pid)
            else:
                projects.remove(pid)
            fields = {k: rule[k] for k in FIELDS}
            _write(db, fields, projects, key, rule["version"])
            # Version numbers are part of the prompt shared by all subscribers.
            affected.update(projects)
        _check_size(db, affected)

"""Manual snapshot cleanup against temporary SQLite stores only."""

import pytest

from tracedesk.files import Problem, Snapshot, digest
from tracedesk.store import Store, now
from tracedesk.version_cleanup import delete_versions, preview_versions


@pytest.fixture
def project(tmp_path):
    db = Store(tmp_path / "store")
    pid = db.add(tmp_path / "app", "app", "main", "", Snapshot({"a.py": "base"}))
    return db, pid


def save(db, pid, text):
    return db.save(pid, Snapshot({"a.py": text}))


def add_revision(db, pid, version):
    db.execute(
        "INSERT INTO revisions(project,version,reason,stamp) VALUES(?,?,?,?)",
        pid,
        version,
        "同步基準分支 other",
        now(),
    )
    return db.history(pid)[0]


def test_all_project_and_branch_versions_are_protected(project):
    db, pid = project
    current, scoped, folder, tip, anchor, memory, learn, free = [
        save(db, pid, name)
        for name in ("current", "scoped", "folder", "tip", "anchor", "memory", "learn", "free")
    ]
    db.execute(
        """UPDATE projects SET current=?,
           settings=json_set(settings, '$.scoped_base', ?, '$.folder_version', ?) WHERE id=?""",
        current,
        scoped,
        folder,
        pid,
    )
    # Not the currently selected branch. Its previous tip is awaiting incremental learning.
    db.execute(
        "INSERT INTO branches(project,ref,tip,anchor,memory,learn,stamp) VALUES(?,?,?,?,?,?,?)",
        pid,
        "other",
        tip,
        anchor,
        memory,
        learn,
        now(),
    )
    rows = preview_versions(db, pid)
    assert {v.id for v in rows if v.protected} == {
        db.project(pid)["base"],
        current,
        scoped,
        folder,
        tip,
        anchor,
        memory,
        learn,
    }
    assert [v.id for v in rows if not v.protected] == [free]
    with pytest.raises(Problem):
        delete_versions(db, pid, {free, learn})
    assert db.snapshot(free).files == {"a.py": "free"}


def test_run_references_include_earlier_rounds_pending_and_queued_decisions(project):
    db, pid = project
    names = (
        "parent",
        "source",
        "target",
        "baseline",
        "start",
        "end",
        "incremental",
        "round",
        "first_fix",
        "second_fix",
        "manual",
        "pending",
        "queued",
    )
    ids = {name: save(db, pid, name) for name in names}
    free = save(db, pid, "not a version reference")
    result = dict(
        scope=dict(baseline_id=ids["baseline"]),
        interval=[ids["start"], ids["end"]],
        incremental=ids["incremental"],
        rounds=[dict(target=ids["round"]), dict(target=ids["target"])],
        rulings=[
            dict(key="1.0.0", reviewed_version=ids["first_fix"]),
            dict(key="1.0.0", reviewed_version=ids["second_fix"]),
            dict(key="1.0.1", decision_version=ids["manual"]),
        ],
        pending=dict(decision_version=ids["pending"]),
        fix_queue=[dict(decision_version=ids["queued"])],
        shared_rules=[dict(version=free)],
        prior_review=dict(id=free),
    )
    rid = db.new_run(pid, "審查變更", "retry")
    db.update(
        rid,
        state="已停止",
        parent=ids["parent"],
        source=ids["source"],
        target=ids["target"],
        result=result,
    )
    rows = preview_versions(db, pid)
    assert {v.id for v in rows if v.protected} == {db.project(pid)["base"], *ids.values()}
    assert [v.id for v in rows if not v.protected] == [free]
    assert delete_versions(db, pid, {free}) == 1
    assert db.run(rid)["result"] == result
    db.delete_run(pid, rid)
    assert {v.id for v in preview_versions(db, pid) if not v.protected} == set(ids.values())


def test_selected_old_memory_is_removed_but_history_and_shared_blobs_survive(project, tmp_path):
    db, pid = project
    other = db.add(tmp_path / "second", "second", "main", "", Snapshot({"copy.py": "shared"}))
    keep = save(db, pid, "kept")
    db.remember(keep, [{"title": "active"}], ["active-unit"])
    rev = "a" * 40
    first = db.save(pid, Snapshot({"a.py": "shared", "b.py": "disposable"}, rev=rev))
    second = db.save(pid, Snapshot({"b.py": "disposable", "c.py": "kept"}))
    db.remember(first, [{"title": "old"}], ["old-unit"])
    original = db.history(pid)
    revision = add_revision(db, pid, first)
    rows = {v.id: v for v in preview_versions(db, pid)}
    assert db.project(other)["base"] not in rows
    item = rows[first]
    assert not item.protected and item.files == 2 and item.cards == 1
    assert item.rev == rev and item.created == db.manifest(first)["created"]
    assert isinstance(item.label, str)
    assert delete_versions(db, pid, {first, second}) == 2
    assert {v.id for v in preview_versions(db, pid)} == {db.project(pid)["base"], keep}
    assert not db.cards(first) and not db.done(first)
    assert db.cards(keep) == [{"title": "active"}] and db.done(keep) == ["active-unit"]
    assert db.snapshot(keep).files == {"a.py": "kept"}
    assert db.snapshot(db.project(other)["base"]).files == {"copy.py": "shared"}
    assert not db.all("SELECT hash FROM blobs WHERE hash=?", digest("disposable"))
    assert db.history(pid) == [revision | {"version": None}, *original]
    assert not db.all("PRAGMA foreign_key_check")


@pytest.mark.parametrize("state", ["執行中", "排隊中"])
def test_active_task_prevents_deleting_even_unreferenced_versions(project, state):
    db, pid = project
    orphan = save(db, pid, "not yet linked")
    rid = db.new_run(pid, "審查變更", "")
    db.update(rid, state=state)
    with pytest.raises(Problem):
        delete_versions(db, pid, {orphan})
    assert db.snapshot(orphan).files == {"a.py": "not yet linked"}


@pytest.mark.parametrize("change", ["claimed", "missing", "foreign"])
def test_entire_selection_is_revalidated_after_preview(project, tmp_path, change):
    db, pid = project
    first, second = save(db, pid, "first"), save(db, pid, "second")
    assert {v.id for v in preview_versions(db, pid) if not v.protected} == {first, second}
    if change == "claimed":
        rid = db.new_run(pid, "審查變更", "")
        db.update(rid, state="已結案", result=dict(rulings=[dict(reviewed_version=second)]))
    elif change == "missing":
        assert delete_versions(db, pid, {second}) == 1
    else:
        other = db.add(tmp_path / "second", "second", "main", "", Snapshot({"a.py": "other"}))
        second = save(db, other, "second")
    with pytest.raises(Problem):
        delete_versions(db, pid, {first, second})
    assert db.snapshot(first).files == {"a.py": "first"}
    if change != "missing":
        assert db.snapshot(second).files == {"a.py": "second"}


def test_late_failure_rolls_back_snapshots_memory_and_blobs(project):
    db, pid = project
    victim = save(db, pid, "unique")
    db.remember(victim, [{"title": "preserve"}], ["covered"])
    revision = add_revision(db, pid, victim)
    db.execute(
        """CREATE TRIGGER interrupt_cleanup AFTER DELETE ON blobs
           BEGIN SELECT RAISE(FAIL, 'simulated disk failure'); END"""
    )
    with pytest.raises(Problem):
        delete_versions(db, pid, {victim})
    assert db.snapshot(victim).files == {"a.py": "unique"}
    assert db.cards(victim) == [{"title": "preserve"}] and db.done(victim) == ["covered"]
    assert db.history(pid)[0] == revision
    assert not db.all("PRAGMA foreign_key_check")

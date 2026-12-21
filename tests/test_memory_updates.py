"""Branch memory publication is distinct from Git sync and accepting a report."""

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.baseline import sync
from tracedesk.engine import LEARN, RANGE, Pipeline, accept
from tracedesk.files import Problem, git
from tracedesk.knowledge import units
from tracedesk.store import Store

repo = branches.repo


def setup_memory(db, pid):
    db.configure(pid, {"auto_memory": True})
    initial = sync(db, pid)
    result, _ = branches.task(db, pid, LEARN)
    assert result["state"] == "完成"
    return initial["vid"]


def review(db, pid, client):
    b = db.branch(pid, "main")
    data = dict(interval=[b["anchor"], b["tip"]], interval_branch="main", memory_review=True)
    rid = db.new_run(pid, RANGE, "", data)
    Pipeline(db, rid, client=client).execute()
    return db.run(rid)


def test_blocked_review_keeps_original_memory_across_multiple_tips(repo):
    root, db, pid = repo
    original = setup_memory(db, pid)
    branches.put(root, "a.py", "a=101\n")
    branches.commit(root, "bad")
    sync(db, pid)
    finding = cases.finding() | dict(path="a.py", line=1)
    run = review(db, pid, cases.Fake(cases.review("BLOCK", [finding]), cases.review()))
    assert run["state"] == "需處理"
    b = db.branch(pid, "main")
    assert db.tracked_review(b)["id"] == run["id"]
    assert b["anchor"] == b["memory"] == original != b["tip"]
    with pytest.raises(Problem):
        accept(db, run["id"])
    blocked, client = branches.task(db, pid, LEARN, incremental=original)
    assert blocked["state"] == "失敗" and not client.calls
    branches.put(root, "a.py", "a=102\n")
    branches.put(root, "b.py", "b=22\n")
    branches.commit(root, "fixed")
    data = sync(db, pid)
    b = db.branch(pid, "main")
    assert not db.tracked_review(b) and b["memory"] == original
    run = review(db, pid, branches.Pass())
    assert run["parent"] == original and run["target"] == data["vid"]
    accept(db, run["id"])
    assert db.branch(pid, "main")["memory"] == original
    previous = db.claim_memory(db.project(pid))
    assert previous == original
    updated, client = branches.task(db, pid, LEARN, incremental=previous)
    assert updated["state"] == "完成"
    (prompt,) = [p for p, _ in client.calls]
    assert "a=102" in prompt and "b=22" in prompt and "print(3)" not in prompt
    assert db.memory_version(db.project(pid)) == data["vid"]
    assert not db.claim_memory(db.project(pid))


def test_historical_review_and_rereview_use_only_the_frozen_memory(repo):
    from tracedesk.rereview import prepare

    root, db, pid = repo
    old = sync(db, pid)
    git(root, "branch", "history")
    branches.put(root, "b.py", "b=3\n")
    tip = branches.commit(root, "later change")
    current = sync(db, pid)

    def remember(vid, title):
        db.remember(
            vid,
            [
                dict(
                    path="a.py",
                    title=title,
                    category="業務邏輯",
                    detail=title,
                    quote="a=1",
                    line=1,
                    hash=db.manifest(vid)["files"]["a.py"],
                )
            ],
            [],
        )

    remember(old["vid"], "舊版當時的說明")
    remember(current["vid"], "僅新版才有的說明")
    db.use_memory(db.project(pid), current["vid"], manual=True)
    branches.put(root, "a.py", "a=9\n")
    choice = dict(
        pinned=True, branch="history", project_ref="main", head="main", base=old["oid"], tip=tip
    )
    run, client = branches.task(db, pid, workspace_selection=choice)
    assert run["state"] == "待結案", run["result"].get("error")
    prompts = "\n".join(p for p, _ in client.calls)
    assert "僅新版才有的說明" not in prompts and "舊版當時的說明" in prompts
    repeat = prepare(db.project(pid), run)
    assert repeat["workspace_selection"]["project_ref"] == "main"
    again, client = branches.task(db, pid, **repeat)
    assert again["state"] == "待結案", again["result"].get("error")
    accept(db, again["id"])
    assert db.project(pid)["ref"] == "main" and db.memory_version(db.project(pid)) == current["vid"]


def test_missing_branch_before_first_sync_needs_explicit_replacement(repo):
    root, db, pid = repo
    git(root, "switch", "-c", "alternate")
    git(root, "branch", "-d", "main")
    with pytest.raises(Problem, match="同步設定"):
        sync(db, pid)
    assert db.project(pid)["ref"] == "main"
    assert sync(db, pid, "alternate")["ref"] == "alternate"


@pytest.mark.parametrize("route", ["setting", "retry", "rollback"])
def test_older_commit_never_inherits_newer_notes_or_coverage(repo, route):
    root, db, pid = repo
    old = sync(db, pid)
    git(root, "branch", "earlier")
    branches.put(root, "b.py", "b=23\n")
    branches.commit(root, "update")
    now = sync(db, pid)
    vid = now["vid"]
    card = cases.card("a=1") | dict(
        path="a.py", title="新版說明", hash=db.manifest(vid)["files"]["a.py"]
    )
    db.remember(vid, [card], [u[-1] for u in units(db.snapshot(vid))])
    db.use_memory(db.project(pid), vid, manual=True)
    if route == "retry":
        result, client = branches.task(
            db, pid, LEARN, memory_choice=dict(branch="main", oid=old["oid"])
        )
        assert result["state"] == "完成", result["result"].get("error")
        assert "a=1" in client.calls[0][0]
    else:
        if route == "rollback":
            git(root, "switch", "earlier")
            git(root, "branch", "-f", "main", old["oid"])
            sync(db, pid)
        else:
            sync(db, pid, "earlier")
        assert not db.done(old["vid"])
    assert db.memory_version(db.project(pid)) == old["vid"]
    assert not db.cards(old["vid"])
    assert db.cards(vid) == [card]


@pytest.mark.parametrize("built", [False, True])
def test_old_settings_and_obsolete_initial_schedule(repo, built):
    _, db, pid = repo
    version = sync(db, pid)["vid"]
    if built:
        setup_memory(db, pid)
    db.execute("UPDATE projects SET settings=json_remove(settings,'$.auto_review') WHERE id=?", pid)
    db.execute("ALTER TABLE branches DROP COLUMN memory_ready")
    db.execute("UPDATE branches SET learn=-1")
    db = Store(db.folder)
    p = db.project(pid)
    assert not p["settings"]["auto_review"]
    assert bool(db.branch(pid, "main")["memory_ready"]) is built
    assert not db.branch(pid, "main")["learn"]
    db.configure(pid, dict(auto_memory=True, auto_review=True))
    assert not db.claim_memory(db.project(pid))
    for prior in (-1, 0, version):
        run, client = branches.task(db, pid, LEARN, incremental=prior)
        assert run["state"] == "失敗" and not client.calls


def test_manual_review_can_update_memory_but_switches_cannot_start_it(repo):
    root, db, pid = repo
    original = setup_memory(db, pid)
    db.configure(pid, {"auto_review": False})
    branches.put(root, "a.py", "a=41\n")
    branches.commit(root, "second")
    target = sync(db, pid)["vid"]
    result, _ = branches.task(db, pid, RANGE, interval=[original, target], interval_branch="main")
    accept(db, result["id"])
    assert db.branch(pid, "main")["learn"] == original
    db.configure(pid, {"auto_memory": False})
    db.configure(pid, {"auto_memory": True})
    assert not db.claim_memory(db.project(pid))
    assert not db.project(pid)["settings"]["auto_review"]
    branches.put(root, "a.py", "a=42\n")
    branches.commit(root, "third")
    next_tip = sync(db, pid)["vid"]
    result, _ = branches.task(db, pid, RANGE, interval=[target, next_tip], interval_branch="main")
    accept(db, result["id"])
    assert db.claim_memory(db.project(pid)) == original
    db.configure(pid, {"auto_memory": False})
    result, client = branches.task(db, pid, LEARN, incremental=original)
    assert result["state"] == "失敗" and not client.calls


def test_new_branch_requires_its_own_manual_start(repo):
    root, db, pid = repo
    setup_memory(db, pid)
    git(root, "switch", "-c", "feature")
    branches.put(root, "a.py", "a=41\n")
    branches.commit(root, "side branch")
    version = sync(db, pid, "feature")["vid"]
    assert not db.done(version)
    assert not db.branch(pid, "feature")["memory_ready"]
    assert not db.claim_memory(db.project(pid))
    assert db.branch(pid, "main")["memory_ready"]


def test_new_commit_before_approval_does_not_advance_memory(repo):
    root, db, pid = repo
    original = setup_memory(db, pid)
    branches.put(root, "a.py", "a=7\n")
    branches.commit(root, "second")
    sync(db, pid)
    run = review(db, pid, branches.Pass())
    branches.put(root, "b.py", "b=8\n")
    branches.commit(root, "third")
    with pytest.raises(Problem):
        accept(db, run["id"])
    sync(db, pid)
    b = db.branch(pid, "main")
    assert not db.tracked_review(b)
    assert b["memory"] == b["anchor"] == original


def test_migration_uses_anchor_and_manual_version_must_be_on_branch(repo):
    root, db, pid = repo
    initial = sync(db, pid)["vid"]
    git(root, "switch", "-c", "other")
    branches.put(root, "a.py", "side_branch=123\n")
    side = branches.commit(root, "other")
    git(root, "switch", "main")
    branches.put(root, "a.py", "a=77\n")
    branches.commit(root, "main")
    sync(db, pid)
    db.execute("ALTER TABLE branches DROP COLUMN memory")
    db = Store(db.folder)
    assert db.memory_version(db.project(pid)) == initial
    run, client = branches.task(db, pid, LEARN, memory_choice=dict(branch="main", oid=side))
    assert run["state"] == "失敗" and not client.calls
    assert db.memory_version(db.project(pid)) == initial


def test_empty_change_only_advances_after_acknowledgement(repo):
    root, db, pid = repo
    initial = setup_memory(db, pid)
    git(root, "commit", "--allow-empty", "-m", "same files")
    version = sync(db, pid)["vid"]
    run = review(db, pid, cases.Fake())
    assert run["state"] == "無差異"
    assert db.memory_version(db.project(pid)) == initial
    db.acknowledge(run["id"])
    result, client = branches.task(db, pid, LEARN, incremental=db.claim_memory(db.project(pid)))
    assert result["state"] == "完成" and not client.calls
    assert db.memory_version(db.project(pid)) == version


def test_manual_memory_built_after_tip_sync_is_inherited_on_approval(repo):
    root, db, pid = repo
    sync(db, pid)
    branches.put(root, "a.py", "a=201\n")
    middle = branches.commit(root, "intermediate")
    branches.put(root, "b.py", "b=301\n")
    latest = branches.commit(root, "latest")
    tip = sync(db, pid)["vid"]
    assert not db.done(tip)
    rid = db.new_run(pid, LEARN, "", dict(memory_choice=dict(branch="main", oid=middle)))
    card = cases.card("a=201") | dict(path="a.py", title="已核對的設定")
    assert Pipeline(db, rid, client=cases.Fake(dict(cards=[card]))).execute() == "完成"
    selected = db.memory_version(db.project(pid))
    assert db.cards(selected)[0]["quote"] == "a=201"
    db.configure(pid, {"auto_memory": True})
    run = review(db, pid, branches.Pass())
    assert run["state"] == "待結案" and db.memory_version(db.project(pid)) == selected
    accept(db, run["id"])
    updated, client = branches.task(db, pid, LEARN, incremental=db.claim_memory(db.project(pid)))
    assert updated["state"] == "完成" and updated["result"]["remaining"] == 0
    assert db.memory_version(db.project(pid)) == tip and db.manifest(tip)["rev"] == latest
    assert db.cards(tip) == db.cards(selected)
    assert set(db.done(tip)) == {unit[-1] for unit in units(db.snapshot(tip))}
    (prompt,) = [p for p, _ in client.calls]
    assert "b=301" in prompt and "a=201" not in prompt

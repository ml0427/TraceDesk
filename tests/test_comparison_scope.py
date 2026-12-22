"""Comparison selectors freeze exact Git inputs without changing the working branch."""

import pytest
from test_branches import commit, make, put, task

from tracedesk.baseline import REMOTE, head, sync, verify_interval
from tracedesk.engine import LOCAL, RANGE, Pipeline, accept
from tracedesk.files import Problem, capture, git
from tracedesk.git_evidence import evidence
from tracedesk.rereview import prepare
from tracedesk.store import Store


@pytest.fixture
def history(tmp_path):
    root = make(tmp_path / "project")
    put(root, "a.py", "a=1\n")
    old = commit(root, "first")
    db = Store(tmp_path / "db")
    pid = db.add(root, "sample", "main", "", capture(root, old))
    sync(db, pid)
    put(root, "a.py", "a=2\n")
    new = commit(root, "second")
    data = sync(db, pid)
    assert (data["head"], data["tip"]) == ("main", new)
    choice = dict(branch="main", base=old, pinned=True, head="main", tip=new)
    return root, db, pid, choice


def test_pinned_workspace_review_accept_and_rereview(history):
    root, db, pid, choice = history
    current = db.project(pid)["current"]
    tracked = db.branch(pid, "main")
    put(root, "a.py", "a=3\n")
    run, reviewer = task(db, pid, workspace_selection=choice)
    assert run["state"] == "待結案", run["result"].get("error")
    assert choice["base"][:10] in reviewer.calls[0][0]
    scope = run["result"]["scope"]
    assert scope["pinned"] and scope["base"] == choice["base"]
    assert db.snapshot(run["parent"]).files == {"a.py": "a=1\n"}
    assert db.snapshot(run["target"]).files == {"a.py": "a=3\n"}
    accept(db, run["id"])
    assert db.project(pid)["current"] == current and db.branch(pid, "main") == tracked
    new_tip = commit(root, "another change")
    initial = prepare(db.project(pid), run)
    second, _ = task(db, pid, **initial)
    assert second["state"] == "待結案"
    assert second["parent"] == run["parent"] and second["result"]["scope"]["tip"] == new_tip
    put(root, "a.py", "a=4\n")
    with pytest.raises(Problem, match="工作目錄已變動"):
        accept(db, second["id"])


def test_file_confirmation_sees_only_pinned_commit_and_worktree(tmp_path):
    root = make(tmp_path / "project")
    put(root, "a.py", "a=1\n")
    removed = put(root, "old.py", "removed=True\n")
    old = commit(root, "old")
    removed.unlink()
    new = commit(root, "new")
    db = Store(tmp_path / "db")
    pid = db.add(root, "sample", "main", "", capture(root, new))
    put(root, "local.py", "private=True\n")
    choice = dict(branch="main", base=old, pinned=True, head="main", tip=new)
    rid = db.new_run(pid, LOCAL, "", dict(workspace_selection=choice))
    seen = []

    def choose(names):
        seen.append(names)
        return {"old.py"}, set()

    assert Pipeline(db, rid, choose=choose).execute() == "完成"
    assert seen == [{"old.py", "local.py"}]
    run = db.run(rid)
    assert run["result"]["changes"] == ["old.py"]
    assert "local.py" not in db.snapshot(run["target"]).files


def test_head_note_follows_the_selected_workspace_base(history):
    root, db, pid, choice = history
    put(root, "a.py", "a=3\n")
    git(root, "add", "a.py")
    put(root, "a.py", "a=4\n")
    for selected in (choice | dict(base=choice["tip"], pinned=False), choice):
        run, reviewer = task(db, pid, workspace_selection=selected)
        assert run["state"] == "待結案", run["result"].get("error")
        scope = run["result"]["scope"]
        assert "uncommitted" not in scope and scope["base"] == selected["base"]
        assert ("只審查相對 HEAD" in reviewer.calls[0][0]) == (scope["base"] == choice["tip"])
        assert db.snapshot(run["target"]).files == {"a.py": "a=4\n"}


def test_following_baseline_rejects_drift(history):
    root, db, pid, choice = history
    latest = choice | dict(base=choice["tip"], pinned=False)
    run, _ = task(db, pid, LOCAL, workspace_selection=latest)
    assert run["state"] == "無差異" and not run["result"]["scope"]["pinned"]
    git(root, "switch", "-c", "topic")
    for selection in (latest, choice):
        run, client = task(db, pid, workspace_selection=selection)
        assert run["state"] == "失敗" and not client.calls
    put(root, "a.py", "a=3\n")
    oid = commit(root, "move")
    git(root, "branch", "-f", "main", oid)
    run, client = task(db, pid, workspace_selection=latest | dict(head="topic", tip=oid))
    assert run["state"] == "失敗" and not client.calls


def test_cross_branch_cannot_clear_pending_commits(history):
    root, db, pid, choice = history
    git(root, "update-ref", "refs/remotes/origin/main", choice["tip"])
    put(root, "a.py", "must_not_enter_range=True\n")
    interval = dict(
        interval=[choice["base"], choice["tip"]],
        interval_branch="main",
        interval_target_branch=REMOTE + "origin/main",
    )
    pending = sync(db, pid)["pending"]
    run, reviewer = task(db, pid, RANGE, **interval)
    assert run["state"] == "待結案"
    assert "跨分支比較" in reviewer.calls[0][0]
    assert run["result"]["scope"]["target_branch"] == interval["interval_target_branch"]
    assert db.snapshot(run["target"]).files == {"a.py": "a=2\n"}
    accept(db, run["id"])
    assert sync(db, pid)["pending"] == pending
    assert head(root) == ("main", choice["tip"])
    same, _ = task(db, pid, LOCAL, **(interval | dict(interval_target_branch="main")))
    assert same["state"] == "完成"
    assert same["result"]["scope"]["target_branch"] == "main"
    for target in ("main", REMOTE + "origin/main"):
        for end in (choice["base"], choice["tip"]):
            run, client = task(
                db,
                pid,
                RANGE,
                interval=[choice["tip"], end],
                interval_branch="main",
                interval_target_branch=target,
            )
            assert run["state"] == "失敗" and not client.calls
    git(root, "switch", "--detach", choice["tip"])
    interval["interval_target_branch"] = "分離 HEAD"
    detached, _ = task(db, pid, LOCAL, **interval)
    assert detached["state"] == "完成"
    assert detached["result"]["scope"]["target_branch"] == "分離 HEAD"
    with pytest.raises(Problem, match="已包含"):
        verify_interval(root, "分離 HEAD", "main", [choice["tip"], choice["base"]])


def test_merged_side_commit_only_allowed_on_its_own_branch(history):
    root, db, pid, choice = history
    git(root, "switch", "-c", "topic", choice["base"])
    put(root, "topic.py", "topic=True\n")
    side = commit(root, "side")
    git(root, "switch", "main")
    git(root, "merge", "topic", "--no-ff", "-m", "merge")
    tip = sync(db, pid)["tip"]
    run, _ = task(db, pid, LOCAL, workspace_selection=choice | dict(base=side, tip=tip))
    assert run["state"] == "失敗" and "主線" in run["result"]["error"]
    interval = dict(interval=[choice["tip"], side], interval_branch="main")
    run, _ = task(db, pid, LOCAL, interval_target_branch="main", **interval)
    assert run["state"] == "失敗"
    run, _ = task(db, pid, LOCAL, interval_target_branch="topic", **interval)
    assert run["state"] == "完成" and run["result"]["changes"] == ["a.py"]
    # The side commit is reachable through the merge's second parent, but not
    # from the pre-merge main commit selected above.
    run, client = task(
        db, pid, RANGE, interval=[tip, side], interval_branch="main", interval_target_branch="topic"
    )
    assert run["state"] == "失敗" and "已包含" in run["result"]["error"] and not client.calls
    git(root, "switch", "topic")
    put(root, "topic.py", "topic=False\n")
    next_side = commit(root, "new work after merge")
    verify_interval(root, "main", "topic", [tip, next_side])


def test_reverse_range_is_rejected_before_offering_new_files(history):
    root, db, pid, choice = history
    put(root, "not-indexed.py", "new=True\n")
    new = commit(root, "new file")
    tracked = sync(db, pid)
    for pair in (
        [new, choice["base"]],
        ["main", "main~1"],
        [tracked["pending"]["new"], tracked["pending"]["old"]],
    ):
        options = dict(interval=pair, interval_branch="main")
        if pair[0] == new:
            options["interval_target_branch"] = "main"
        rid = db.new_run(pid, LOCAL, "", options)
        review = Pipeline(db, rid, choose=lambda _: pytest.fail("invalid range queried the index"))
        assert review.execute() == "失敗"
        assert "基準" in db.run(rid)["result"]["error"]


def test_retry_cannot_reuse_a_reverse_range_from_an_old_inventory(history):
    root, db, pid, choice = history
    pending = sync(db, pid)["pending"]
    scope = dict(kind="range", branch="main", base=choice["tip"], end=choice["base"])
    rid = db.new_run(pid, LOCAL, "", dict(scope=scope))
    db.update(rid, state="已停止", parent=pending["new"], target=pending["old"])
    assert Pipeline(db, rid).execute() == "失敗"
    assert "已包含" in db.run(rid)["result"]["error"]


def uncommitted(root):
    branch, oid = head(root)
    return dict(branch=branch, head=branch, base=oid, tip=oid, pinned=True, uncommitted=True)


def test_only_uncommitted_uses_actual_head_and_keeps_tracked_baseline(tmp_path):
    root = make(tmp_path / "project")
    for name in ("merged", "staged", "unstaged", "mixed", "excluded"):
        put(root, name + ".py", "old=1\n")
    main = commit(root, "initial")
    db = Store(tmp_path / "db")
    patterns = "excluded.py"
    pid = db.add(root, "sample", "main", patterns, capture(root, main, patterns))
    sync(db, pid)
    git(root, "switch", "-c", "topic")
    put(root, "merged.py", "already_committed=1\n")
    topic = commit(root, "topic change")
    original = db.project(pid)
    tracked = db.branch(pid, "main")
    choice = uncommitted(root)
    clean, client = task(db, pid, workspace_selection=choice)
    assert clean["state"] == "無差異" and not client.calls
    put(root, "staged.py", "staged=1\n")
    put(root, "mixed.py", "intermediate=1\n")
    git(root, "add", "staged.py", "mixed.py")
    put(root, "unstaged.py", "unstaged=1\n")
    put(root, "mixed.py", "final=1\n")
    put(root, "excluded.py", "private=1\n")
    put(root, "new.py", "unindexed=1\n")
    rid = db.new_run(pid, LOCAL, "", dict(workspace_selection=choice))
    seen = []

    def choose(paths):
        seen.append(paths)
        return set(), set()

    assert Pipeline(db, rid, choose=choose).execute() == "完成"
    assert seen == [{"new.py"}]
    local = db.run(rid)
    changes = {"staged.py", "unstaged.py", "mixed.py"}
    assert set(local["result"]["changes"]) == changes
    assert db.manifest(local["parent"])["rev"] == topic
    target = db.snapshot(local["target"])
    assert target.files["mixed.py"] == "final=1\n"
    assert not {"excluded.py", "new.py"} & target.files.keys()
    run, client = task(db, pid, workspace_selection=choice)
    assert run["state"] == "待結案", run["result"].get("error")
    assert set(run["result"]["changes"]) == changes
    assert "只審查相對 HEAD" in client.calls[0][0]
    scope = run["result"]["scope"]
    assert scope["uncommitted"] and scope["branch"] == "topic" and scope["project_ref"] == "main"
    assert scope["base"] == scope["tip"] == topic
    facts = evidence(db.project(pid), scope, sorted(changes))
    assert "已暫存" in facts and "未暫存" in facts and "HEAD 無差異" in facts
    accept(db, run["id"])
    again, _ = task(db, pid, **prepare(db.project(pid), run))
    assert again["state"] == "待結案" and again["result"]["scope"] == scope
    assert db.project(pid) == original and db.branch(pid, "main") == tracked
    assert not db.branch(pid, "topic")
    assert head(root) == ("topic", topic)
    commit(root, "advanced")
    with pytest.raises(Problem, match="HEAD"):
        accept(db, again["id"])
    stale, client = task(db, pid, **prepare(db.project(pid), run))
    assert stale["state"] == "失敗" and "HEAD" in stale["result"]["error"] and not client.calls


def test_uncommitted_detached_head_requires_exact_oid(history):
    root, db, pid, previous = history
    git(root, "switch", "--detach", previous["tip"])
    choice = uncommitted(root)
    put(root, "a.py", "a=4\n")
    original = db.branch(pid, "main")
    run, _ = task(db, pid, workspace_selection=choice)
    assert run["state"] == "待結案" and run["result"]["scope"]["branch"] == "分離 HEAD"
    accept(db, run["id"])
    assert db.branch(pid, "main") == original
    for invalid in (dict(base=previous["base"]), dict(branch="main"), dict(pinned=False)):
        stale, client = task(db, pid, workspace_selection=choice | invalid)
        assert stale["state"] == "失敗" and "HEAD" in stale["result"]["error"] and not client.calls
    git(root, "switch", "main")
    stale, client = task(db, pid, workspace_selection=choice)
    assert stale["state"] == "失敗" and not client.calls


def test_uncommitted_does_not_approve_new_files_after_head_moves(history):
    root, db, pid, _ = history
    put(root, "new.py", "new=1\n")
    rid = db.new_run(pid, LOCAL, "", dict(workspace_selection=uncommitted(root)))

    def choose(paths):
        assert paths == {"new.py"}
        commit(root, "moved while picking")
        return set(paths), set()

    assert Pipeline(db, rid, choose=choose).execute() == "失敗"
    assert "HEAD" in db.run(rid)["result"]["error"]
    assert "new.py" not in db.project(pid)["settings"]["file_index"]


def test_uncommitted_single_review_does_not_follow_new_head(history):
    from test_engine import Fake, finding, review

    from tracedesk.disputes import FIX, unresolved
    from tracedesk.engine import REVIEW_ONLY, submit_dispute

    root, db, pid, _ = history
    put(root, "a.py", "a=3\n")
    rid = db.new_run(pid, REVIEW_ONLY, "", dict(workspace_selection=uncommitted(root)))
    item = finding() | dict(path="a.py", line=1)
    client = Fake(review(), review("BLOCK", [item]))
    assert Pipeline(db, rid, client=client).execute() == "需處理"
    key = next(iter(unresolved(db.run(rid)["result"]["rounds"][-1])))
    commit(root, "advanced")
    submit_dispute(db, rid, key, FIX, "")
    retry = Fake()
    assert Pipeline(db, rid, client=retry).execute() == "失敗"
    assert "HEAD" in db.run(rid)["result"]["error"] and not retry.calls

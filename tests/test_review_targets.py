"""Real temporary branches, local snapshots, and no network or model calls."""

from pathlib import Path

import pytest
from test_branches import commit, make, put

from tracedesk import review_targets
from tracedesk.baseline import REMOTE, workspace_scope
from tracedesk.engine import RANGE, REVIEW_ONLY
from tracedesk.files import Problem, capture, git
from tracedesk.review_targets import load_targets, verify_target
from tracedesk.store import Store


def reviewed(root, scope, *, patterns="", ignored=()):
    db = Store(root.parent / "store")
    snap = capture(root, scope.get("end", ""), patterns)
    pid = db.add(root, "sample", "main", patterns, snap)
    rid = db.new_run(pid, RANGE if scope.get("end") else REVIEW_ONLY, "")
    db.update(
        rid,
        target=db.project(pid)["current"],
        state="需處理",
        result=dict(scope=scope, ignored_changes=ignored),
    )
    return db, db.run(rid)


def values(rows):
    return [value for _, value in rows]


def test_original_dirty_files_and_later_commit_of_uncommitted_review(tmp_path):
    root = make(tmp_path / "app")
    put(root, "a.py", "first\n")
    base = commit(root, "initial")
    scope = dict(
        kind="workspace",
        head="main",
        tip=base,
        branch="main",
        base=base,
        uncommitted=True,
        pinned=True,
    )
    put(root, "a.py", "already reviewed\n")
    db, run = reviewed(root, scope)
    rows, default, cursor, _ = load_targets(db, run)
    assert values(rows) == ["original", "workspace"] and default == "original" and not cursor
    assert all("main" in title and base[:10] in title for title, _ in rows)
    assert "HEAD" in rows[1][0]
    put(root, "a.py", "more changes\n")
    assert load_targets(db, run)[1] == "workspace"
    put(root, "a.py", "already reviewed\n")
    tip = commit(root, "now committed")
    rows, default, cursor, _ = load_targets(db, run)
    assert values(rows) == ["original", "workspace", tip] and default == tip and not cursor
    assert all(part in rows[-1][0] for part in ("main", tip[:10], "now committed"))
    assert verify_target(root, scope) == verify_target(root, scope, tip) == ("main", tip)
    put(root, "a.py", "other work\n")
    assert load_targets(db, run)[1] is None
    with pytest.raises(Problem, match="原審查版本"):
        verify_target(root, scope, base)
    with pytest.raises(Problem, match="完整"):
        verify_target(root, scope, tip[:10])


def test_only_approved_files_are_read_and_pending_paths_still_prompt(tmp_path, monkeypatch):
    root = make(tmp_path / "app")
    for name in ("a.py", "ignored.py", "local.py"):
        put(root, name, "first\n")
    base = commit(root, "initial")
    db, run = reviewed(
        root,
        dict(kind="workspace", head="main", tip=base),
        patterns="local.py",
        ignored=["ignored.py"],
    )
    put(root, "local.py", "local\n")
    put(root, "ignored.py", "ignored\n")
    real = Path.open

    def monitor(path, mode="r", *args, **kwargs):
        if path.is_relative_to(root) and "r" in mode:
            assert path.name == "a.py"
        return real(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor)
    assert load_targets(db, run)[1] == "original"
    put(root, "new.py", "unapproved\n")
    _, default, _, message = load_targets(db, run)
    assert default == "workspace" and "尚未確認" in message
    tip = commit(root, "new pending file")
    _, default, _, message = load_targets(db, run)
    assert default == tip and "尚未確認" in message
    put(root, "new.py", "same name, more changes\n")
    assert load_targets(db, run)[1] is None
    git(root, "add", "new.py")
    assert load_targets(db, run)[1] is None


def test_workspace_uses_head_mainline_and_revalidates_paged_commits(tmp_path, monkeypatch):
    root = make(tmp_path / "app")
    put(root, "a.py", "base\n")
    base = commit(root, "main")
    git(root, "switch", "-c", "topic")
    put(root, "a.py", "reviewed\n")
    start = commit(root, "topic")
    scope = dict(kind="workspace", branch="main", base=base, head="topic", tip=start)
    db, run = reviewed(root, scope)
    git(root, "switch", "-c", "other")
    put(root, "extra.py", "side\n")
    side = commit(root, "side")
    git(root, "switch", "topic")
    put(root, "a.py", "repair\n")
    first = commit(root, "first fix")
    git(root, "merge", "--no-ff", "other", "-m", "merge")
    monkeypatch.setattr(review_targets, "PAGE_SIZE", 1)
    rows, latest, cursor, _ = load_targets(db, run)
    assert values(rows) == ["original", "workspace", latest] and cursor == first
    assert "merge" in rows[-1][0] and "topic" in rows[-1][0]
    older, default, cursor, _ = load_targets(db, run, cursor)
    assert values(older) == [first] and default is None and not cursor
    for invalid in (side, base, start):
        with pytest.raises(Problem):
            verify_target(root, scope, invalid)
    git(root, "switch", "main")
    rows, _, _, message = load_targets(db, run)
    assert values(rows) == ["original", latest] and "分支" in message
    with pytest.raises(Problem, match="工作分支"):
        verify_target(root, scope)
    assert verify_target(root, scope, first) == ("topic", first)
    # The chosen commit and even the original endpoint are no longer on topic.
    git(root, "branch", "-f", "topic", base)
    rows, default, cursor, message = load_targets(db, run)
    assert values(rows) == ["original"] and default is None and not cursor and message
    assert not load_targets(db, run, first)[0]
    with pytest.raises(Problem):
        verify_target(root, scope, latest)
    git(root, "switch", "topic")
    with pytest.raises(Problem):
        verify_target(root, scope)


def test_range_uses_exact_remote_target_without_matching_local_names(tmp_path):
    root = make(tmp_path / "app")
    put(root, "a.py", "first\n")
    base = commit(root, "initial")
    put(root, "a.py", "second\n")
    end = commit(root, "end")
    remote = REMOTE + "origin/main"
    scope = dict(kind="range", branch="main", target_branch=remote, base=base, end=end)
    db, run = reviewed(root, scope)
    put(root, "a.py", "third\n")
    tip = commit(root, "remote repair")
    git(root, "update-ref", "refs/remotes/origin/main", tip)
    git(root, "switch", "-c", "origin/main")
    put(root, "a.py", "fourth\n")
    local = commit(root, "local only")
    rows, default, _, message = load_targets(db, run)
    assert values(rows) == ["original", tip] and default == tip and message
    assert all(remote in caption for caption, _ in rows)
    assert verify_target(root, scope, tip) == (remote, tip)
    with pytest.raises(Problem):
        verify_target(root, scope, local)
    with pytest.raises(Problem, match="原審查分支"):
        verify_target(root, scope)
    git(root, "update-ref", "-d", "refs/remotes/origin/main")
    assert values(load_targets(db, run)[0]) == ["original"]


@pytest.mark.parametrize("unborn", [False, True])
def test_folder_or_unborn_first_review(tmp_path, unborn):
    root = tmp_path / "app"
    if unborn:
        make(root)
    put(root, "a.py", "first\n")
    original = capture(root)
    scope = workspace_scope(root, "初始快照", original, original, "")
    db, run = reviewed(root, scope)
    assert load_targets(db, run)[1] == "original"
    put(root, "a.py", "repair\n")
    assert load_targets(db, run)[1] == "workspace"
    assert verify_target(root, scope) == (("main", "") if unborn else ("", ""))
    if unborn:
        tip = commit(root, "first commit")
        assert load_targets(db, run)[1] == tip
        assert verify_target(root, scope, tip) == ("main", tip)
        scope.pop("unborn_branch")
        with pytest.raises(Problem, match="未記錄工作分支"):
            verify_target(root, scope)
    else:
        root.rename(tmp_path / "moved")
        rows, default, _, message = load_targets(db, run)
        assert values(rows) == ["original"] and default is None and message

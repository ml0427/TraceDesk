"""Use a temporary project and the offline reviewer to exercise first-version reviews."""

import pytest
from test_branches import commit, make, put, task

from tracedesk.engine import LOCAL, RANGE, accept
from tracedesk.files import capture
from tracedesk.store import Store


def project(tmp_path, history="folder"):
    root = tmp_path / "project"
    if history != "folder":
        make(root)
    put(root, "app.py", "value = 1\n")
    put(root, "lib.py", "another = 2\n")
    put(root, "local.py", "excluded_marker = 3\n")
    first = commit(root, "first") if history in ("single", "multiple") else ""
    tip = first
    if history == "multiple":
        put(root, "local.py", "excluded_marker = 4\n")
        tip = commit(root, "second")
    db = Store(tmp_path / "db")
    ref = "main" if tip else "初始快照"
    pid = db.add(
        root,
        "sample",
        ref,
        "local.py",
        capture(root, tip, "local.py"),
        {"auto_memory": False, "remote": False},
    )
    put(root, "pending.py", "unapproved_marker = 5\n")
    return root, db, pid, first, tip


def assert_no_diff(run, client):
    assert run["state"] == "無差異", run["result"].get("error")
    assert not run["result"]["scope"].get("first_review")
    assert not run["result"]["changes"] and not client.calls


@pytest.mark.parametrize("history", ["folder", "unborn", "single"])
def test_first_review_adds_only_approved_text_once(tmp_path, history):
    _, db, pid, _, tip = project(tmp_path, history)
    options = dict(first_review_if_clean=True)
    if tip:
        options["workspace_selection"] = dict(
            branch="main", base=tip, head="main", tip=tip, pinned=False
        )
    run, client = task(db, pid, **options)
    assert run["state"] == "待結案", run["result"].get("error")
    assert run["result"]["scope"]["first_review"] is True
    assert run["result"]["changes"] == ["app.py", "lib.py"]
    assert not db.snapshot(run["parent"]).files
    prompts = "\n".join(prompt for prompt, _ in client.calls)
    assert "value = 1" in prompts and "another = 2" in prompts
    assert "excluded_marker" not in prompts and "unapproved_marker" not in prompts
    accept(db, run["id"])
    assert_no_diff(*task(db, pid, **options))


def test_real_difference_takes_precedence_over_first_review(tmp_path):
    root, db, pid, _, _ = project(tmp_path)
    put(root, "app.py", "value = 9\n")
    run, client = task(db, pid, first_review_if_clean=True)
    assert run["state"] == "待結案" and client.calls
    assert not run["result"]["scope"].get("first_review")
    assert run["result"]["changes"] == ["app.py"]
    assert db.snapshot(run["parent"]).files["app.py"] == "value = 1\n"


def test_local_preview_is_opt_in_and_does_not_consume_first_review(tmp_path):
    _, db, pid, _, _ = project(tmp_path)
    assert_no_diff(*task(db, pid))
    assert_no_diff(*task(db, pid, LOCAL))
    run, client = task(db, pid, LOCAL, first_review_if_clean=True)
    assert run["state"] == "完成" and not client.calls
    assert run["result"]["scope"]["first_review"] is True
    assert run["result"]["changes"] == ["app.py", "lib.py"]
    review, client = task(db, pid, first_review_if_clean=True)
    assert review["state"] == "待結案" and client.calls
    assert review["result"]["scope"]["first_review"] is True


@pytest.mark.parametrize("uncommitted", [False, True])
def test_explicit_workspace_selection_never_expands_to_first_review(tmp_path, uncommitted):
    _, db, pid, _, tip = project(tmp_path, "single")
    choice = dict(
        branch="main", base=tip, head="main", tip=tip, pinned=True, uncommitted=uncommitted
    )
    assert_no_diff(*task(db, pid, first_review_if_clean=True, workspace_selection=choice))


def test_existing_history_and_commit_range_keep_empty_diff(tmp_path):
    _, db, pid, first, tip = project(tmp_path, "multiple")
    assert_no_diff(*task(db, pid, first_review_if_clean=True))
    run, client = task(
        db,
        pid,
        RANGE,
        interval=[first, tip],
        interval_branch="main",
        interval_target_branch="main",
        first_review_if_clean=True,
    )
    assert_no_diff(run, client)


def test_first_review_keeps_real_baseline_for_stale_checks_and_rereview(tmp_path):
    from tracedesk.changes import StaleReview
    from tracedesk.reports import full_diff, report
    from tracedesk.rereview import prepare

    root, db, pid, _, _ = project(tmp_path)
    before = db.project(pid)
    run, client = task(db, pid, first_review_if_clean=True)
    assert "第一版" in report(db, run["id"]) and "+value = 1" in full_diff(db, run["id"])
    assert all("這是第一版審查" in prompt for prompt, _ in client.calls)
    put(root, "app.py", "value = 7\n")
    with pytest.raises(StaleReview):
        accept(db, run["id"])
    changed, _ = task(db, pid, **prepare(before, run))
    assert changed["result"]["scope"]["first_review"]
    assert changed["result"]["changes"] == ["app.py", "lib.py"]
    assert "+value = 7" in full_diff(db, changed["id"])
    accept(db, changed["id"])
    assert db.project(pid)["current"] == before["current"]


def test_shallow_history_is_not_the_first_version(tmp_path):
    from tracedesk.files import git

    root, db, pid, _, tip = project(tmp_path, "multiple")
    (root / ".git" / "shallow").write_bytes((tip + "\n").encode())
    assert git(root, "rev-list", "--count", "HEAD").strip() == b"1"
    assert_no_diff(*task(db, pid, first_review_if_clean=True))


def test_rules_in_first_version_are_applied_without_reporting_a_rule_change(tmp_path):
    root = tmp_path / "project"
    put(root, "AGENTS.md", "請確認輸出格式")
    put(root, "app.py", "print(1)\n")
    db = Store(tmp_path / "db")
    pid = db.add(root, root.name, "初始快照", "", capture(root))
    run, client = task(db, pid, first_review_if_clean=True)
    assert run["result"]["guides"] == ["AGENTS.md"] and not run["result"]["rule_changes"]
    assert client.calls and all("請確認輸出格式" in prompt for prompt, _ in client.calls)

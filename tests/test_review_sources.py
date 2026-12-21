"""Use real local Git histories with a fake reviewer. Never contact an external service."""

from types import SimpleNamespace

import pytest
import test_engine as cases
from test_branches import commit, make, put

from tracedesk.disputes import FIX, RECHECK, unresolved
from tracedesk.engine import RANGE, REVIEW_ONLY, Pipeline, submit_dispute
from tracedesk.files import capture, git
from tracedesk.reports import report
from tracedesk.store import Store


def history(tmp_path, *, mode="workspace", pair=False):
    root = make(tmp_path / "sample")
    put(root, "main.py", "def price():\n    return 1\n")
    put(root, "ignored.py", "not_visible=1")
    first = commit(root, "before")
    db = Store(tmp_path / "data")
    pid = db.add(
        root, "sample", "main", "/ignored.py", capture(root, first, patterns="/ignored.py")
    )
    put(root, "main.py", "def price():\n    return 2\n")
    init = {}
    if mode == "range":
        end = commit(root, "original")
        init = {"interval": [first, end]}
    elif mode == "uncommitted":
        init = {
            "workspace_selection": dict(
                uncommitted=True, pinned=True, head="main", branch="main", base=first, tip=first
            )
        }
    elif mode == "first":
        put(root, "main.py", "def price():\n    return 1\n")
        init = {"first_review_if_clean": True}
    rid = db.new_run(pid, RANGE if mode == "range" else REVIEW_ONLY, "核對價格", init)
    items = [cases.finding() | dict(issue=f"價格不符 {i}") for i in range(2 if pair else 1)]
    initial = cases.Fake(cases.review("BLOCK", items), cases.review())
    assert Pipeline(db, rid, client=initial).execute() == "需處理", db.run(rid)["result"].get(
        "error"
    )
    run = db.run(rid)
    keys = list(unresolved(run["result"]["rounds"][-1]))
    put(root, "main.py", "def price():\n    return Calculator.value()\n")
    put(root, "Calculator.cs", "class Calculator { int value() => 302; }")
    put(root, "Skip.cs", "dontSendThisFile();")
    put(root, "ignored.py", "not_visible=2")
    fixed = commit(root, "fix")
    return SimpleNamespace(root=root, db=db, rid=rid, pid=pid, keys=keys, fixed=fixed, run=run)


def ruling(quote="=> 302"):
    return dict(outcome="已修正", reason="已確認", path="Calculator.cs", quote=quote)


@pytest.mark.parametrize("mode", ["first", "range", "uncommitted", "workspace"])
@pytest.mark.parametrize("worktree", [True, False])
def test_approved_paths_and_bytes_come_from_selected_version(tmp_path, mode, worktree):
    c = history(tmp_path, mode=mode)
    put(c.root, "Calculator.cs", "class Calculator { int value() => 901; }")
    put(c.root, "Later.cs", "afterFixOnly();")
    commit(c.root, "unrelated later version")
    put(c.root, "Calculator.cs", "class Calculator { int value() => 407; }")
    put(c.root, "Local.cs", "worktreeOnly();")
    seen = []

    def choose(paths):
        seen.append(paths)
        return {"Calculator.cs"}, {"Skip.cs"}

    target = "workspace" if worktree else c.fixed
    note = "" if mode == "first" else "請核對 Calculator.cs 的轉換。"
    submit_dispute(c.db, c.rid, c.keys[0], FIX, note, target)
    client = cases.Fake(ruling("=> 407" if worktree else "=> 302"))
    state = Pipeline(c.db, c.rid, client=client, choose=choose).execute()
    run = c.db.run(c.rid)
    assert state == "單項複核完成", run["result"].get("error")
    assert seen == [
        {"Calculator.cs", "Skip.cs"} | ({"Local.cs", "Later.cs"} if worktree else set())
    ]
    assert len(client.calls) == 1
    prompt = client.calls[0][0]
    assert ("=> 407" if worktree else "=> 302") in prompt
    for hidden in (
        "=> 302" if worktree else "=> 407",
        "=> 901",
        "not_visible",
        "afterFixOnly",
        "dontSendThisFile",
        "worktreeOnly",
    ):
        assert hidden not in prompt
    assert run["target"] == c.run["target"] and run["result"]["scope"] == c.run["result"]["scope"]
    assert "Calculator.cs" not in c.db.manifest(run["target"])["files"]
    assert "Calculator.cs" in c.db.project(c.pid)["settings"]["file_index"]
    rule = run["result"]["rulings"][-1]
    assert rule["review_branch"] == "main" and rule["fix_target"] == target
    assert rule["review_head"] == (
        git(c.root, "rev-parse", "HEAD").decode().strip() if worktree else c.fixed
    )
    assert rule["review_head"] in report(c.db, c.rid)
    assert "passed" not in run["result"]


def test_original_version_can_be_chosen_after_commit_without_later_evidence(tmp_path):
    c = history(tmp_path)
    submit_dispute(c.db, c.rid, c.keys[0], RECHECK, "核對原版", "original")
    client = cases.Fake(
        dict(outcome="確認誤判", reason="核對原版", path="main.py", quote="return 2")
    )
    state = Pipeline(
        c.db, c.rid, client=client, choose=lambda _: pytest.fail("no index prompt for original")
    ).execute()
    run = c.db.run(c.rid)
    assert state == "單項複核完成", run["result"].get("error")
    assert "return 2" in client.calls[0][0] and "Calculator" not in client.calls[0][0]
    rule = run["result"]["rulings"][-1]
    assert rule["original_snapshot"] and rule["review_head"] == run["result"]["scope"]["tip"]
    assert "passed" not in run["result"]


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_skip_never_sends_unapproved_file(tmp_path, cancel):
    c = history(tmp_path)
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "核對 Calculator.cs", c.fixed)
    client = cases.Fake(ruling())

    def choose(paths):
        return None if cancel else (set(), set())

    state = Pipeline(c.db, c.rid, choose=choose, client=client).execute()
    assert "Calculator.cs" not in c.db.project(c.pid)["settings"]["file_index"]
    if cancel:
        assert state == "已停止" and not client.calls
    else:
        assert state == "待確認" and "=> 302" not in client.calls[0][0]


def test_branch_change_during_approval_stops_before_index_or_ai(tmp_path):
    c = history(tmp_path)
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "", "workspace")

    def choose(paths):
        git(c.root, "switch", "-c", "other")
        return paths, set()

    client = cases.Fake()
    assert Pipeline(c.db, c.rid, choose=choose, client=client).execute() == "失敗"
    assert "Calculator.cs" not in c.db.project(c.pid)["settings"]["file_index"] and not client.calls


def test_index_expansion_preserves_other_items_and_original_snapshot(tmp_path):
    c = history(tmp_path, pair=True)
    submit_dispute(c.db, c.rid, c.keys[0], FIX, "核對 Calculator.cs", c.fixed)
    state = Pipeline(
        c.db, c.rid, choose=lambda paths: ({"Calculator.cs"}, set()), client=cases.Fake(ruling())
    ).execute()
    assert state == "需處理"
    submit_dispute(c.db, c.rid, c.keys[1], RECHECK, "", "original")
    client = cases.Fake(
        dict(outcome="確認誤判", reason="核對原版", path="main.py", quote="return 2")
    )
    assert Pipeline(c.db, c.rid, client=client).execute() == "單項複核完成"
    assert "Calculator" not in client.calls[0][0]
    r = c.db.run(c.rid)["result"]
    assert len(r["rulings"]) == 2 and "passed" not in r

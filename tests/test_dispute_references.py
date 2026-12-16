"""Exercise both dispute routes with frozen snapshots, local fixtures and a fake reviewer."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.changes import StaleReview
from tracedesk.disputes import FIX, RECHECK, SKIP
from tracedesk.engine import RANGE, REVIEW_ONLY
from tracedesk.files import Snapshot, capture
from tracedesk.single_review import selected_paths

project = cases.ctx
MAIN = "Catalog.java"
CALLER = "Client.java"
OTHER = "Unrelated.java"
OLD = "class Catalog {\n    public int readEntry() { return 1; }\n}"
NEW = "class Catalog {\n" + "// extra detail\n" * 13 + "    public int loadEntry() { return 1; }\n}"
USE = "class Client { int value() { return api.readEntry(); } }"


def review_change(c):
    for path, text in ((MAIN, OLD), (CALLER, USE), (OTHER, "class Unrelated {}")):
        (c.root / path).write_bytes(text.encode())
    c.pid = c.db.add(c.root, "目錄", "v1", "", capture(c.root))
    (c.root / MAIN).write_bytes(NEW.encode())
    finding = cases.finding() | dict(path=MAIN, line=15, issue="其他檔案仍在使用舊介面嗎？")
    client = cases.Fake(cases.review(), cases.review("BLOCK", [finding]))
    run = cases.task(c, REVIEW_ONLY, client, "調整查詢")
    assert run["state"] == "需處理"
    return run["id"]


@pytest.mark.parametrize("action", [RECHECK, FIX])
def test_frozen_counts_survive_narrow_live_selection(project, action, monkeypatch):
    c = project
    rid = review_change(c)
    (c.root / OTHER).write_bytes(b"class Unrelated { int x = api.readEntry(); }")
    (c.root / "New.java").write_bytes(b"class New { int x = api.readEntry(); }")
    if action == FIX:
        # Only the caller changed since the original report. Keep the removed name in scope.
        (c.root / CALLER).write_bytes(USE.replace("readEntry", "loadEntry").encode())
    opened = set()
    original_open = Path.open

    def monitor(path, *args, **kwargs):
        if path.is_relative_to(c.root):
            opened.add(path.name)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor)
    fake = cases.Fake(dict(outcome="證據不足", reason="尚待釐清", path="", quote=""))
    assert cases.respond(c, rid, action, fake, "核對舊介面") == "待確認"
    assert len(fake.calls) == 1
    prompt = fake.calls[0][0]
    assert prompt.count("改動前 5 檔、待審查版本 5 檔") == 1
    assert "api.readEntry()" in prompt and "loadEntry()" in prompt
    assert {MAIN, CALLER} <= opened
    assert not opened.intersection({OTHER, "New.java", "main.py"})
    assert "class Unrelated" not in prompt and "class New" not in prompt
    if action == FIX:
        latest = prompt.split("最新工作區的搜尋", 1)[1].split("最新工作區原文", 1)[0]
        assert "最新工作區已選取檔案 3 檔" in latest
        assert "readEntry" in latest and "api.loadEntry()" in latest
    else:
        assert "最新工作區已選取檔案" not in prompt


def test_moved_method_caller_is_checked_for_staleness(project):
    rid = review_change(project)
    (project.root / CALLER).write_bytes(b"class Client {}")
    with pytest.raises(StaleReview):
        cases.respond(project, rid, RECHECK, cases.Fake())


def test_range_recheck_searches_both_commits_and_never_the_worktree(project):
    c = project
    root = branches.make(c.root.parent / "range")
    branches.put(root, MAIN, OLD)
    branches.put(root, CALLER, USE)
    branches.put(root, "Hidden.java", "class Hidden { int hiddenUse = api.readEntry(); }")
    before = branches.commit(root, "before")
    branches.put(root, MAIN, NEW)
    after = branches.commit(root, "after")
    pattern = "/Hidden.java"
    c.pid = c.db.add(root, "查詢", "main", pattern, capture(root, "main", pattern))
    rid = c.db.new_run(c.pid, RANGE, "調整查詢", {"interval": [before, after]})
    finding = cases.finding() | dict(path=MAIN, line=15)
    client = cases.Fake(cases.review(), cases.review("BLOCK", [finding]))
    assert cases.task(c, RANGE, client, rid=rid)["state"] == "需處理"
    branches.put(root, CALLER, "class Client { int liveUse = api.loadEntry(); }")
    fake = cases.Fake(dict(outcome="證據不足", reason="尚待釐清", path="", quote=""))
    assert cases.respond(c, rid, RECHECK, fake) == "待確認"
    prompt = fake.calls[0][0]
    assert "改動前 2 檔、待審查版本 2 檔" in prompt
    assert "api.readEntry()" in prompt and "liveUse" not in prompt and "hiddenUse" not in prompt


def test_manual_decision_does_not_expand_its_live_dependencies(project):
    rid = review_change(project)
    (project.root / CALLER).write_bytes(b"class Client {}")
    fake = cases.Fake()
    assert cases.respond(project, rid, SKIP, fake) == "單項複核完成"
    assert not fake.calls


def test_newly_waived_caller_is_removed_from_both_reports_and_rechecked(project, monkeypatch):
    rid = review_change(project)
    private = "class Client { int localOnly = api.readEntry(); }"
    (project.root / CALLER).write_bytes(private.encode())
    checks = []

    def matching(db, project, scope, base, current):
        checks.append((base.files.get(CALLER), current.files.get(CALLER)))
        return {CALLER} if checks[-1] == (USE, private) else set()

    monkeypatch.setattr("tracedesk.single_review.matching", matching)
    fake = cases.Fake(dict(outcome="證據不足", reason="尚待釐清", path="", quote=""))
    assert cases.respond(project, rid, FIX, fake) == "待確認"
    assert checks == [(USE, private)] * 2
    prompt = fake.calls[0][0]
    assert "改動前 4 檔、待審查版本 4 檔" in prompt
    assert all(text not in prompt for text in (CALLER, "localOnly", "api.readEntry()"))


def test_both_frozen_searches_exclude_unapproved_hidden_and_ignored_paths(tmp_path):
    omitted = {"Unapproved.java", "Private.java", "Waived.java"}
    files = {MAIN: NEW, CALLER: USE, **dict.fromkeys(omitted, USE)}
    reads = []

    def snapshot(vid, *, paths):
        reads.append((vid, paths))
        assert not paths.intersection(omitted)
        return Snapshot({p: OLD if p == MAIN and vid == 1 else files[p] for p in paths})

    pipe = SimpleNamespace(
        p={
            "settings": {"file_index": sorted(files.keys() - {"Unapproved.java"})},
            "patterns": "/Private.java",
            "root": str(tmp_path),
        },
        r={"ignored_changes": ["Waived.java"]},
        db=SimpleNamespace(snapshot=snapshot),
        run={"parent": 1, "target": 2},
    )
    paths, _, evidence = selected_paths(pipe, {}, dict(path=MAIN, line=15), "")
    assert paths == {MAIN, CALLER}
    assert sorted(reads) == [(1, paths), (2, paths)]
    assert "改動前 2 檔、待審查版本 2 檔" in evidence
    assert all(name not in evidence for name in omitted)

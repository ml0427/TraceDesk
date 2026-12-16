"""Review accounting uses the original run, including files that were never read."""

import pytest

from tracedesk.baseline import FIXED
from tracedesk.brief import business_report
from tracedesk.engine import LOCAL, REVIEW_ONLY, Pipeline
from tracedesk.files import capture
from tracedesk.handoff import enqueue
from tracedesk.reports import report
from tracedesk.scope_report import counts_text, recorded_scope
from tracedesk.store import Store


class Reviewer:
    def __init__(self):
        self.prompts = []

    def messages(self, tid, cutoff):
        return dict(
            thread=tid,
            messages=[dict(id="1", turn="t", stamp=cutoff - 1, text="檢查變更")],
            omitted=0,
            more=False,
        )

    def ask(self, prompt, *args):
        self.prompts.append(prompt)
        return dict(
            verdict="PASS",
            findings=[],
            reader=dict(goal="", change="", effects=[], clarification="", concern=""),
            summary="核對完成",
        ), {}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for name in ("app.py", "local.py", "same.py", "dev.yml"):
        (root / name).write_bytes(b"before")
    db = Store(tmp_path / "db")
    snap = capture(root, patterns="*.yml")
    pid = db.add(root, "project", FIXED, "*.yml", snap, {"auto_memory": False})
    (root / "postman.json").write_bytes(b"unapproved_postman")
    (root / "later.py").write_bytes(b"unapproved_later")
    db.decide_index(db.project(pid), set(), {"postman.json", "no-longer-present.py"})
    return db, pid, root


def check_reports(db, rid, expected):
    coverage = recorded_scope(db, db.run(rid))
    assert counts_text(coverage) == expected
    assert expected in report(db, rid)
    assert expected in business_report(db, rid).text()
    return coverage


def test_only_reviewed_diffs_count_once_and_history_stays_frozen(project, monkeypatch):
    db, pid, root = project
    (root / "app.py").write_bytes(b"sent_change")
    (root / "local.py").write_bytes(b"waived_change")
    (root / "dev.yml").write_bytes(b"excluded_change")
    # The Git evidence for a waiver is tested separately. Exercise its downstream handling.
    monkeypatch.setattr("tracedesk.engine.matching", lambda *_: {"local.py"})

    def choose(paths):
        assert paths == {"later.py"}
        return set(), set()

    rid = db.new_run(pid, REVIEW_ONLY, "")
    reviewer = Reviewer()
    pipeline = Pipeline(db, rid, client=reviewer, choose=choose)
    assert pipeline.execute() == "待結案", db.run(rid)
    assert len(reviewer.prompts) > 1
    for prompt in reviewer.prompts:
        assert "sent_change" in prompt
        assert not any(
            token in prompt for token in ("waived_change", "unapproved_", "excluded_change")
        )
    expected = (
        "檔案索引 3  ·  有變更 2  ·  送審差異 1  ·  記住並略過 1  ·  排除清單 1"
        "  ·  尚未納入 1  ·  不再詢問 1"
    )
    scope = check_reports(db, rid, expected)
    assert scope["indexed"] == {"app.py", "local.py", "same.py"}
    assert set(scope["changed"]) == {"app.py", "local.py"}
    assert scope["sent"] == {"app.py"}
    assert scope["ignored"] == ["local.py"]
    assert scope["excluded"] == {"dev.yml": "自訂排除"}
    assert scope["unindexed"] == ["later.py"]
    assert scope["dismissed"] == ["postman.json"]

    db.decide_index(db.project(pid), {"postman.json", "later.py"}, set())
    db.configure(pid, {}, patterns="/same.py")
    assert check_reports(Store(db.folder), rid, expected) == scope


@pytest.mark.parametrize(("mode", "state"), [(REVIEW_ONLY, "無差異"), (LOCAL, "完成")])
def test_no_diffs_and_inventory_do_not_imply_ai_review(project, mode, state):
    db, pid, root = project
    # An approved path can be absent from both snapshots, e.g. on another branch.
    db.decide_index(db.project(pid), {"elsewhere.py"}, set())
    if mode == LOCAL:
        (root / "app.py").unlink()
    rid = db.new_run(pid, mode, "")
    reviewer = Reviewer()
    assert Pipeline(db, rid, client=reviewer).execute() == state, db.run(rid)
    assert not reviewer.prompts
    expected = (
        f"檔案索引 4  ·  有變更 {int(mode == LOCAL)}  ·  送審差異 0  ·  記住並略過 0"
        "  ·  排除清單 1  ·  尚未納入 1  ·  不再詢問 1"
    )
    scope = check_reports(db, rid, expected)
    assert scope["indexed"] == {"app.py", "local.py", "same.py", "elsewhere.py"}
    assert scope["changed"] == (["app.py"] if mode == LOCAL else [])
    assert not scope["sent"]
    assert scope["dismissed"] == ["postman.json"]
    assert scope["unindexed"] == ["later.py"]


def test_partial_mcp_selection_keeps_remaining_paths_at_handoff(project):
    db, pid, root = project
    (root / "selected.py").write_bytes(b"confirmed")
    (root / "skip.py").write_bytes(b"unapproved_skip")
    params = dict(
        name="tracedesk_handoff",
        arguments={"workspace": str(root)},
        _meta={"threadId": "12345678-1234-4567-8042-123456789abc"},
    )
    enqueue(db, params, wake=lambda _: None)
    rid = db.next_handoff()["id"]
    (root / "after.py").write_bytes(b"unapproved_after_handoff")

    def choose(paths):
        assert paths == {"selected.py", "later.py", "skip.py"}
        return {"selected.py"}, {"skip.py"}

    reviewer = Reviewer()
    pipeline = Pipeline(db, rid, client=reviewer, choose=choose)
    assert pipeline.execute() == "待結案", db.run(rid)
    assert all("confirmed" in p and "unapproved_" not in p for p in reviewer.prompts)
    expected = (
        "檔案索引 4  ·  有變更 1  ·  送審差異 1  ·  記住並略過 0  ·  排除清單 1"
        "  ·  尚未納入 1  ·  不再詢問 2"
    )
    scope = check_reports(db, rid, expected)
    assert scope["sent"] == {"selected.py"}
    assert scope["indexed"] == {"app.py", "local.py", "same.py", "selected.py"}
    assert scope["dismissed"] == ["postman.json", "skip.py"]
    assert scope["unindexed"] == ["later.py"]


def test_legacy_run_never_invents_unrecorded_file_scope(project):
    db, pid, _ = project
    rid = db.new_run(pid, LOCAL, "")
    assert recorded_scope(db, db.run(rid)) is None

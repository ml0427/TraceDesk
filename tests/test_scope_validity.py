import pytest

from tracedesk.baseline import effective_index
from tracedesk.changes import StaleReview, verify
from tracedesk.engine import LOCAL, REVIEW_ONLY, Pipeline, accept
from tracedesk.files import Problem, Snapshot, capture
from tracedesk.store import Store


class Reviewer:
    def ask(self, prompt, *args):
        assert "excluded content" not in prompt
        return {
            "summary": "已確認",
            "verdict": "PASS",
            "reader": dict(goal="", change="", effects=[], clarification="", concern=""),
            "findings": [],
        }, {}


@pytest.fixture
def reviewed(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_bytes(b"before")
    (root / "local.yml").write_bytes(b"excluded content")
    folder = root / "src" / "common" / "generated"
    folder.mkdir(parents=True)
    (folder / "local.py").write_bytes(b"excluded content")
    db = Store(tmp_path / "db")
    pid = db.add(root, "sample", "初始快照", "", capture(root))
    assert "src/common/generated/local.py" in effective_index(db.project(pid))
    # These names remain in the persisted index, but not in this review.
    db.configure(pid, {}, patterns="*.yml\nsrc/*/generated")
    assert effective_index(db.project(pid)) == {"app.py"}
    (root / "app.py").write_bytes(b"after")
    rid = db.new_run(pid, REVIEW_ONLY, "")
    assert Pipeline(db, rid, client=Reviewer()).execute() == "待結案", db.run(rid)
    return db, pid, root, rid


def test_excluded_additions_and_deletions_do_not_invalidate_review(reviewed):
    db, _, root, rid = reviewed
    (root / "local.yml").unlink()
    (root / "other.yml").write_bytes(b"excluded content")
    folder = root / "src" / "common" / "generated"
    (folder / "local.py").unlink()
    folder.rmdir()
    accept(db, rid)
    assert db.run(rid)["state"] == "已結案"


def test_rule_change_invalidates_review_even_when_no_files_match(reviewed):
    db, pid, _, rid = reviewed
    db.configure(pid, {}, patterns=db.project(pid)["patterns"] + "\n*.csv")
    with pytest.raises(StaleReview):
        accept(db, rid)


def test_indexed_content_change_invalidates_review(reviewed):
    db, _, root, rid = reviewed
    (root / "app.py").write_bytes(b"changed again")
    with pytest.raises(StaleReview):
        accept(db, rid)


@pytest.mark.parametrize(
    "skipped",
    [
        {"src/a.py": "二進位"},
        {"src/a.py/": "略過目錄"},
        {"src/": "略過目錄"},
        {"src": "連結或子模組"},
    ],
)
def test_skip_on_an_indexed_path_or_parent_still_invalidates_review(skipped):
    before, after = Snapshot(), Snapshot(skipped=skipped)
    with pytest.raises(StaleReview):
        verify(before, after, {"src/a.py"})
    with pytest.raises(StaleReview):
        verify(after, before, {"src/a.py"})
    verify(before, after, {"src2/a.py"})


def test_no_index_keeps_strict_checks_and_signatures_are_never_filtered():
    with pytest.raises(StaleReview):
        verify(Snapshot(), Snapshot(skipped={"folder/": "略過目錄"}))
    with pytest.raises(StaleReview):
        verify(Snapshot(), Snapshot(files={"other.py": "new"}), set())


@pytest.mark.parametrize("mode", [REVIEW_ONLY, LOCAL])
def test_hidden_directory_cannot_be_reported_as_a_deletion_or_approved(tmp_path, mode):
    root = tmp_path / "source"
    folder = root / "src" / "shared"
    folder.mkdir(parents=True)
    (root / "public.py").write_bytes(b"value = 1")
    (folder / "private.py").write_bytes(b"still_here = True")
    db = Store(tmp_path / "storage")
    pid = db.add(root, "shop", "初始快照", "", capture(root))
    (folder / ".git").mkdir()
    rid = db.new_run(pid, mode, "")
    assert Pipeline(db, rid, client=Reviewer()).execute() == "失敗"
    run = db.run(rid)
    assert "src/shared/private.py" in run["result"]["error"]
    assert run["result"]["calls"] == 0
    # A report created before the new guard must not bypass it at acceptance.
    if mode == REVIEW_ONLY:
        db.update(rid, state="待結案")
        with pytest.raises(Problem, match="排除範圍"):
            accept(db, rid)
    assert (folder / "private.py").exists()

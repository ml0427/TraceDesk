import pytest
from PySide6.QtCore import Qt

from tracedesk.baseline import REMOTE
from tracedesk.dialogs import IntervalDialog
from tracedesk.files import commit_page, git, resolve_ref


@pytest.fixture
def history(tmp_path):
    root = tmp_path / "sample"
    root.mkdir()
    git(root, "init", "-b", "topic")
    for key, value in {
        "user.name": "TraceDesk Tests",
        "user.email": "test@example.invalid",
        "core.hooksPath": str(tmp_path / "none"),
        "commit.gpgsign": "false",
        "tag.gpgSign": "false",
    }.items():
        git(root, "config", key, value)
    git(root, "commit", "--allow-empty", "-m", "first")
    base = resolve_ref(root, "HEAD")
    git(root, "tag", "-a", "v1", "-m", "release")
    git(root, "update-ref", "refs/remotes/origin/topic", base)
    git(root, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/topic")
    git(root, "commit", "--allow-empty", "-m", "second")
    return root, base, resolve_ref(root, "HEAD")


def opened(qtbot, root, pending=None):
    dlg = IntervalDialog(None, root, pending)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitUntil(lambda: not dlg.working, timeout=15000)
    return dlg


def test_select_two_frozen_commits_before_explicit_review(qtbot, history):
    root, base, tip = history
    dlg = opened(qtbot, root)
    assert dlg.branch.currentData() == "topic"
    assert dlg.first.currentIndex() == dlg.last.currentIndex() == -1
    assert not dlg.start.isEnabled() and not dlg.preview_btn.isEnabled()
    for pick in dlg.picks:
        assert not pick.isEditable()
        assert [pick.itemData(i) for i in range(pick.count())] == [tip, base]
        assert "second" in pick.itemText(0) and "first" in pick.itemText(1)
    dlg.first.setCurrentIndex(0)
    assert not dlg.start.isEnabled()
    assert dlg.last.count() == 0 and not dlg.last.isEnabled()
    assert not dlg.preview_btn.isEnabled() and "較早" in dlg.status.text()
    dlg.first.setCurrentIndex(1)
    assert dlg.last.count() == 1 and dlg.last.itemData(0) == tip
    assert dlg.last.isEnabled() and dlg.last.currentIndex() == -1
    dlg.last.setCurrentIndex(0)
    assert dlg.start.isEnabled() and dlg.preview_btn.isEnabled()
    assert f"{base[:10]} → {tip[:10]}" in dlg.status.text()
    assert dlg.isVisible() and not dlg.interval
    git(root, "commit", "--allow-empty", "-m", "third")
    qtbot.mouseClick(dlg.start, Qt.MouseButton.LeftButton)
    assert dlg.result() == dlg.DialogCode.Accepted and not dlg.local
    assert dlg.interval == [base, tip] and dlg.interval_branch == "topic"


def test_branch_groups_reload_and_clear_both_choices(qtbot, history):
    root, base, tip = history
    git(root, "tag", "topic", base)  # A tag must not obscure the checked-out branch.
    for name in ("a10", "a2"):
        git(root, "branch", name, base)
        git(root, "update-ref", "refs/remotes/origin/" + name, tip)
    dlg = opened(qtbot, root)
    assert [dlg.branch.itemData(i) for i in range(dlg.branch.count())] == [
        "a2",
        "a10",
        "topic",
        REMOTE + "origin/a2",
        REMOTE + "origin/a10",
        REMOTE + "origin/topic",
    ]
    assert dlg.branch.currentData() == "topic"
    dlg.first.setCurrentIndex(1)
    dlg.last.setCurrentIndex(0)
    assert dlg.start.isEnabled()
    dlg.branch.setCurrentIndex(dlg.branch.findData(REMOTE + "origin/topic"))
    assert not dlg.start.isEnabled() and not dlg.preview_btn.isEnabled()
    qtbot.waitUntil(lambda: not dlg.working, timeout=10000)
    assert all(
        p.currentIndex() == -1 and p.count() == 1 and p.itemData(0) == base for p in dlg.picks
    )
    assert "不足兩筆" in dlg.status.text()
    dlg.branch.setCurrentIndex(dlg.branch.findData(REMOTE + "origin/a2"))
    qtbot.waitUntil(lambda: not dlg.working, timeout=10000)
    assert not dlg.start.isEnabled()
    dlg.first.setCurrentIndex(1)
    dlg.last.setCurrentIndex(0)
    qtbot.mouseClick(dlg.preview_btn, Qt.MouseButton.LeftButton)
    assert dlg.local and dlg.interval == [base, tip]
    assert dlg.interval_branch == REMOTE + "origin/a2"
    assert git(root, "symbolic-ref", "HEAD").strip() == b"refs/heads/topic"


def test_merge_mainline_and_frozen_next_page(qtbot, history, monkeypatch):
    root, base, tip = history
    git(root, "switch", "-c", "side", base)
    git(root, "commit", "--allow-empty", "-m", "side change")
    git(root, "switch", "topic")
    git(root, "merge", "--no-ff", "side", "-m", "merge")
    merge = resolve_ref(root, "HEAD")
    monkeypatch.setattr("tracedesk.dialogs.commit_page", lambda r, rev: commit_page(r, rev, 2))
    dlg = opened(qtbot, root)
    assert dlg.more.isVisible()
    dlg.last.setCurrentIndex(0)
    git(root, "commit", "--allow-empty", "-m", "newer")
    dlg.more.click()
    qtbot.waitUntil(lambda: not dlg.working, timeout=10000)
    assert dlg.last.currentData() == merge and dlg.first.currentIndex() == -1
    assert not dlg.more.isVisible()
    assert [dlg.first.itemData(i) for i in range(dlg.first.count())] == [merge, tip, base]
    dlg.first.setCurrentIndex(2)
    assert dlg.start.isEnabled()


def test_empty_history(qtbot, tmp_path):
    git(tmp_path, "init")
    dlg = opened(qtbot, tmp_path)
    assert not dlg.start.isEnabled() and not dlg.preview_btn.isEnabled()
    assert "尚無" in dlg.status.text()


@pytest.mark.parametrize("custom", [True, False])
def test_saved_range_preserves_snapshot_ids(qtbot, history, custom):
    root, base, tip = history
    pending = dict(
        old=7,
        new=9,
        left="first",
        right="second",
        start=base,
        end=tip,
        branch="topic",
        custom=custom,
    )
    dlg = opened(qtbot, root, pending)
    assert base[:10] in dlg.first.currentText() and tip[:10] in dlg.last.currentText()
    assert dlg.isVisible() and not dlg.interval
    qtbot.mouseClick(dlg.start, Qt.MouseButton.LeftButton)
    assert dlg.interval == [7, 9] and dlg.interval_branch == "topic"

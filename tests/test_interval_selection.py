import pytest
from PySide6.QtCore import Qt

from tracedesk.dialogs import IntervalDialog
from tracedesk.files import git, resolve_ref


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
    assert "topic" in dlg.head.text() and tip[:10] in dlg.head.text()
    assert dlg.first.currentIndex() == dlg.last.currentIndex() == -1
    assert not dlg.start.isEnabled() and not dlg.preview_btn.isEnabled()
    titles = [dlg.first.itemText(i) for i in range(dlg.first.count())]
    assert f"標籤  ·  v1  ·  {base[:10]}" in titles
    assert all("origin/HEAD" not in title for title in titles)
    dlg.first.setCurrentIndex(titles.index(f"遠端  ·  origin/topic  ·  {base[:10]}"))
    assert not dlg.start.isEnabled()
    dlg.last.setCurrentIndex(titles.index(f"本機  ·  topic  ·  {tip[:10]}"))
    assert dlg.start.isEnabled() and dlg.preview_btn.isEnabled()
    assert f"{base[:10]} → {tip[:10]}" in dlg.status.text()
    qtbot.keyClick(dlg.last.lineEdit(), Qt.Key.Key_Return)
    assert dlg.isVisible() and not dlg.interval
    git(root, "update-ref", "refs/remotes/origin/topic", tip)
    qtbot.mouseClick(dlg.start, Qt.MouseButton.LeftButton)
    assert dlg.result() == dlg.DialogCode.Accepted and not dlg.local
    assert dlg.interval == [base, tip]


def test_manual_input_validates_aliases_and_freezes_local_preview(qtbot, history):
    root, base, tip = history
    dlg = opened(qtbot, root)
    dlg.first.setEditText("HEAD")
    dlg.last.setEditText("topic")
    qtbot.waitUntil(lambda: "同一個提交" in dlg.status.text(), timeout=10000)
    assert not dlg.start.isEnabled() and not dlg.preview_btn.isEnabled()
    dlg.first.setEditText("HEAD~1")
    qtbot.waitUntil(dlg.preview_btn.isEnabled, timeout=10000)
    dlg.first.setEditText("invalid ref")
    assert not dlg.preview_btn.isEnabled()
    qtbot.waitUntil(lambda: "無法讀取" in dlg.status.text(), timeout=10000)
    assert not dlg.start.isEnabled()
    dlg.first.setEditText("v1")
    qtbot.waitUntil(dlg.preview_btn.isEnabled, timeout=10000)
    qtbot.mouseClick(dlg.preview_btn, Qt.MouseButton.LeftButton)
    assert dlg.local and dlg.interval == [base, tip]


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
    assert dlg.interval == [7, 9]

"""Exercise the workbench against local Git history, including remote-tracking refs."""

from threading import Event

import pytest
import test_ui as ui
from test_branches import commit, make, put
from test_on_demand import choose, idle

from tracedesk import comparison
from tracedesk.baseline import REMOTE
from tracedesk.files import Problem, capture, commit_page, git, resolve_ref

themed_app = ui.themed_app
window = ui.window


def open_project(window, qtbot, root):
    pid = window.db.add(
        root,
        root.name,
        "main",
        "",
        capture(root, "main"),
        dict(auto_review=False, auto_memory=False, remote=False),
    )
    window.refresh(pid)
    idle(qtbot, window)
    return window.compare


def test_base_change_invalidates_selected_target_without_picking_another(window, qtbot, tmp_path):
    root = make(tmp_path / "local")
    commits = []
    for version in range(4):
        put(root, "a.py", f"a={version}\n")
        commits.append(commit(root, str(version)))
    first, second, third, tip = commits
    c = open_project(window, qtbot, root)
    assert c.workspace and all(c.end.findData(oid) < 0 for oid in commits)
    choose(c.base, first)
    idle(qtbot, window)
    assert c.end.findData(first) < 0 and c.end.findData(second) >= 0
    choose(c.end, third)
    idle(qtbot, window)
    assert c.parameters()["interval"] == [first, third]
    choose(c.base, second)
    idle(qtbot, window)
    assert c.parameters()["interval"] == [second, third]

    choose(c.base, third)
    idle(qtbot, window)
    assert all(c.end.findData(oid) < 0 for oid in (first, second, third))
    assert not c.workspace and c.end.currentData() is None
    assert not window.dash.go.isEnabled() and not window.dash.preview.isEnabled()
    choose(c.end, tip)
    idle(qtbot, window)
    assert c.parameters()["interval"] == [third, tip]
    assert window.dash.go.isEnabled() and window.dash.preview.isEnabled()

    choose(c.base, tip)
    idle(qtbot, window)
    assert not c.workspace and c.end.currentData() is None
    assert not window.dash.go.isEnabled() and not window.dash.preview.isEnabled()
    choose(c.end, "")
    idle(qtbot, window)
    assert c.workspace and window.dash.go.isEnabled() and window.dash.preview.isEnabled()
    assert c.end.count() == 1 and c.end.currentText() == "目前工作區"
    assert c.base.currentData() == tip and c.base.isEnabled() and c.branch.isEnabled()
    assert "uncommitted" not in c.parameters()["workspace_selection"]
    assert not window.db.runs(window.pid)


def test_detached_head_is_an_editable_workspace_base(window, qtbot, tmp_path):
    root = make(tmp_path / "detached")
    put(root, "a.py", "a=1\n")
    first = commit(root, "initial")
    put(root, "a.py", "a=2\n")
    tip = commit(root, "next")
    git(root, "switch", "--detach", first)
    put(root, "a.py", "a=3\n")
    c = open_project(window, qtbot, root)
    choose(c.branch, "分離 HEAD")
    idle(qtbot, window)
    assert c.workspace and c.base.isEnabled() and c.base.currentData() == first
    assert "HEAD" in c.base.display() and c.at_head
    window.dash.preview.click()
    idle(qtbot, window)
    run = window.db.run(window.rid)
    assert run["state"] == "完成", run["result"].get("error")
    assert run["result"]["scope"]["base"] == first
    assert window.db.project(window.pid)["ref"] == "main"
    choose(c.branch, "main")
    idle(qtbot, window)
    assert c.workspace and c.base.currentData() == tip and not c.at_head
    assert "HEAD" not in c.base.display()


def test_remote_branch_hides_merged_side_but_keeps_new_work(window, qtbot, tmp_path):
    root = make(tmp_path / "merged")
    put(root, "a.py", "a=1\n")
    first = commit(root, "initial")
    git(root, "switch", "-c", "topic")
    put(root, "side.py", "b=1\n")
    merged = commit(root, "side")
    git(root, "switch", "main")
    git(root, "merge", "--no-ff", "topic", "-m", "merge")
    base = resolve_ref(root, "HEAD")
    git(root, "switch", "topic")
    put(root, "side.py", "b=2\n")
    new = commit(root, "new side work")
    git(root, "update-ref", "refs/remotes/origin/topic", new)
    git(root, "switch", "main")

    c = open_project(window, qtbot, root)
    choose(c.target, REMOTE + "origin/topic")
    idle(qtbot, window)
    assert c.end.findData(first) < 0 and c.end.findData(merged) < 0
    assert c.parameters()["interval"] == [base, new]
    assert window.dash.go.isEnabled() and window.dash.preview.isEnabled()


def test_restored_target_and_later_pages_respect_the_base(window, qtbot, tmp_path, monkeypatch):
    root = make(tmp_path / "pages")
    commits = []
    for i in range(6):
        git(root, "commit", "--allow-empty", "-m", str(i))
        commits.append(resolve_ref(root, "HEAD"))
    old, base, valid, middle, recent, tip = commits
    data = dict(head="main", tip=tip, names=["main"], ref="main", oid=tip)
    prefs = dict(branch="main", base_oid=base, target="main", target_oid=old)
    monkeypatch.setattr(
        comparison,
        "commit_page",
        lambda root, rev, limit=2, **kwargs: commit_page(root, rev, limit, **kwargs),
    )
    c = window.compare
    c.update_choices(root, data, prefs, comparison.history(root, data, prefs))
    assert c.base.currentData() == base and not c.ready and not c.workspace
    assert c.end.findData(old) < 0 and c.end.findData(base) < 0
    with pytest.raises(Problem, match="重新選擇"):
        c.parameters()
    assert c.end.more == middle
    c.end.pick(c.end.count() - 1)
    qtbot.waitUntil(lambda: not c.paging)
    assert not c.end.more and not c.ready
    assert [c.end.itemData(i) for i in range(c.end.count())] == ["", tip, recent, middle, valid]
    prefs["target_oid"] = valid
    c.update_choices(root, data, prefs, comparison.history(root, data, prefs))
    assert c.ready and c.parameters()["interval"] == [base, valid]


def test_return_home_while_target_history_loads(window, qtbot, tmp_path, monkeypatch):
    root = make(tmp_path / "interrupted")
    put(root, "a.py", "a=1\n")
    first = commit(root, "initial")
    put(root, "a.py", "a=2\n")
    tip = commit(root, "next")
    c = open_project(window, qtbot, root)
    resume = Event()

    def delayed(*args):
        assert resume.wait(10)
        return comparison.target_history(*args)

    monkeypatch.setattr("tracedesk.window.target_history", delayed)
    try:
        choose(c.base, first)
        assert window.watching
        window.home_button.click()
    finally:
        resume.set()
    idle(qtbot, window)
    window.welcome.resume.click()
    idle(qtbot, window)
    assert c.ready and c.workspace and window.dash.go.isEnabled()
    assert c.base.currentData() == tip and c.end.findData(tip) < 0

from PySide6.QtWidgets import QPushButton

from tracedesk.activity_format import comparison
from tracedesk.activity_history import technical_log
from tracedesk.brief import business_report
from tracedesk.engine import LOCAL
from tracedesk.files import capture
from tracedesk.panels import ResultDialog
from tracedesk.reports import report
from tracedesk.store import Store


def recorded(tmp_path, scope):
    db = Store(tmp_path / "db")
    root = tmp_path / "shop"
    root.mkdir()
    (root / "app.py").write_text("x=1")
    pid = db.add(root, "shop", "main", "", capture(root))
    rid = db.new_run(pid, LOCAL, "", dict(scope=scope))
    db.update(rid, state="無差異")
    return db, rid


def test_cross_branch_report_uses_recorded_endpoints(tmp_path, qtbot, monkeypatch):
    scope = dict(
        kind="range",
        branch="main",
        target_branch="topic",
        base="a" * 40,
        end="b" * 40,
        left="v1.0",
        right="v1.1",
    )
    db, rid = recorded(tmp_path, scope)
    pair = "main (aaaaaaaaa) → topic (bbbbbbbbb)"
    assert comparison(scope) == pair
    assert pair in business_report(db, rid).text()
    details = report(db, rid)
    assert "比較分支  main  →  topic" in details
    assert "起點提交  " + scope["base"] in details and "終點提交  " + scope["end"] in details
    assert "main → topic" in technical_log(db.run(rid), "")

    # Even if both endpoint snapshots coincide with an outstanding single-branch review,
    # a cross-branch comparison cannot acknowledge it.
    run = db.run(rid)
    tracked = dict(anchor=run["parent"], tip=run["target"])
    monkeypatch.setattr(db, "branch", lambda *_: tracked)
    for name, expected in (("topic", False), ("main", True)):
        db.update(rid, result=dict(scope=scope | {"target_branch": name}))
        dialog = ResultDialog(None, db, rid)
        qtbot.addWidget(dialog)
        actions = {button.text() for button in dialog.findChildren(QPushButton)}
        assert ("確認無文字差異" in actions) == expected


def test_pinned_workspace_and_legacy_ranges(tmp_path):
    scope = dict(
        kind="workspace",
        branch="main",
        pinned=True,
        head="topic",
        base="a" * 40,
        left="main",
        right="工作區",
        title="2026-01-01 · update",
    )
    db, rid = recorded(tmp_path, scope)
    assert comparison(scope) == "固定基準 main (aaaaaaaaa) → topic 工作區"
    assert comparison(scope) in business_report(db, rid).text()
    assert "固定基準  2026-01-01 · update" in report(db, rid)
    assert "固定基準 main → topic 工作區" in technical_log(db.run(rid), "")
    legacy = dict(kind="range", branch="main", left="v1.0", right="v1.1")
    assert comparison(legacy) == "main    v1.0 → v1.1"
    assert comparison(legacy, branch=False) == "v1.0 → v1.1"


def test_uncommitted_report_shows_head_and_worktree(tmp_path):
    scope = dict(
        kind="workspace",
        branch="topic",
        head="topic",
        base="b" * 40,
        tip="b" * 40,
        pinned=True,
        uncommitted=True,
        left="topic",
        right="工作區（只看未提交修改）",
        title="2026-01-01 · update",
    )
    db, rid = recorded(tmp_path, scope)
    assert comparison(scope) == "topic HEAD (bbbbbbbbb) → 工作區（只看未提交修改）"
    for text in (business_report(db, rid).text(), report(db, rid), technical_log(db.run(rid), "")):
        assert "只看未提交修改" in text and "HEAD" in text

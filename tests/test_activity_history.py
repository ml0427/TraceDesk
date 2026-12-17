"""Frozen history rendering and navigation, without a model or real project."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton

from tracedesk.activity_history import goals
from tracedesk.disputes import ROLES, SKIP
from tracedesk.engine import RANGE
from tracedesk.files import capture
from tracedesk.panels import ResultDialog
from tracedesk.store import Store


@pytest.fixture
def saved(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    db = Store(tmp_path / "storage")
    paths = ["SourcePanel.vue", "useGalleryData.ts", "useExternalChanges.ts"]
    for path in paths:
        (root / path).write_text("before\n" * 320)
    pid = db.add(root, "custom-tag-preview", "main", "", capture(root))
    for path in paths:
        (root / path).write_text("after\n" * 320)
    target = db.save(pid, capture(root))
    first = dict(
        level="待確認",
        path=paths[0],
        line=301,
        issue="無法核對引文，尚不能判定標示是否消失。",
        question="資料夾樹還能顯示已追蹤的標示嗎？",
        evidence="核對第一則",
        fix="請核對原本的顯示條件。",
    )
    second = dict(
        level="阻擋",
        path=paths[1],
        line=54,
        issue="同一目錄取消篩選時沒有重新載入清單，畫面可能保持空白。",
        question="取消標籤篩選後，原目錄的檔案會重新出現嗎？",
        evidence="核對第二則",
        fix="重新載入",
    )
    third = first | dict(line=306, evidence="核對第三則")
    checks = [
        dict(
            role=role,
            part=1,
            origin="main",
            summary="範例",
            findings=findings,
            paths=paths,
            verdict=verdict,
        )
        for role, verdict, findings in zip(
            ROLES, ["UNCERTAIN", "BLOCK"], [[first], [second, third]]
        )
    ]
    rd = dict(number=1, target=target, attempt=2, checks=checks, review_complete=True)
    initial = dict(
        stamp="2026-12-17T23:52:55+08:00",
        stage="補查引用",
        attempt=2,
        goal="a",
        role=ROLES[0],
        path=paths[2],
        line=18,
        title="資料夾超過 1,000 筆時，圖庫和健檢會讀完所有頁面嗎？",
        part=1,
        total=3,
        scope="比對 3 檔，命中 2 處。",
        outcome="",
        key="",
    )
    events = [
        initial | dict(attempt=1, key="1.0.0", title="上次中斷"),
        initial,
        initial
        | dict(
            stage="補查實作",
            outcome="已排除",
            result="兩者都會逐頁讀取直到沒有下一頁，圖庫讀完後才比對外部變更。",
        ),
        initial | dict(goal="b", path=paths[0], line=301, title=first["question"]),
        initial
        | dict(
            goal="b",
            path=paths[0],
            line=301,
            title=first["question"],
            key="1.0.0",
            outcome="待確認",
            result="引文不足",
        ),
    ]
    result = dict(
        scope=dict(
            kind="range",
            branch="main",
            base="a" * 40,
            end="b" * 40,
            left="v0.150.0",
            right="v0.150.1",
        ),
        file_scope=dict(extra=[], unindexed=[], dismissed=[]),
        changes=paths,
        activity=events,
        rounds=[rd],
    )
    rid = db.new_run(pid, RANGE, "核對資料夾變更", result)
    db.update(rid, state="需處理", target=target)
    db.event(rid, "對話 ID xyz")
    return db, rid


def button(widget, name):
    return next(w for w in widget.findChildren(QPushButton) if w.text().startswith(name))


def test_history_links_and_evidence(saved, qtbot, monkeypatch):
    db, rid = saved
    before = db.run(rid)
    dialog = ResultDialog(None, db, rid)
    qtbot.addWidget(dialog)
    page = dialog.activity
    dialog.tabs.setCurrentWidget(page)
    dialog.show()
    assert not page.technical.isVisible()
    assert "3 則意見需要處理" in "".join(w.text() for w in page.findChildren(QLabel))
    assert [g[0].status for g in page.groups] == ["需修正", "待確認", "已排除"]
    assert [e.number for e in page.groups[1]] == [1, 3]
    assert "上次中斷" not in page.groups[1][0].detail
    assert "上次中斷" in page.timeline.toPlainText()
    assert page.timeline.toPlainText().count("第 2 次執行") == 1
    assert "命中 2 處" in page.groups[2][0].detail and "補查實作" in page.groups[2][0].detail
    page.only_pending.click()
    assert page.rows[2].isHidden() and not page.rows[1].isHidden()
    button(page.rows[1], "展開").click()
    button(page.rows[1], "前往第 3 項爭議").click()
    assert dialog.tabs.currentWidget() is dialog.disputes
    assert dialog.disputes.current == "1.1.1"
    dialog.tabs.setCurrentWidget(page)
    button(page.rows[0], "展開").click()
    button(page.rows[0], "查看檔案差異").click()
    assert dialog.tabs.currentWidget() is dialog.changes
    assert dialog.changes.paths[dialog.changes.files.currentRow()] == "useGalleryData.ts"
    dialog.tabs.setCurrentWidget(page)
    button(page, "查看比對範圍").click()
    assert dialog.tabs.currentWidget() is dialog.scope_report
    dialog.tabs.setCurrentWidget(page)
    page.raw.click()
    assert page.technical.isVisible()
    files = []
    monkeypatch.setattr("tracedesk.panels.save_text", lambda _, name, data: files.append(data))
    dialog.export_report()
    assert all(
        value in files[0] for value in ("核對第三則", "對話 ID xyz", "上次中斷", "a" * 40, "b" * 40)
    )
    assert db.run(rid) == before


def test_rulings_do_not_merge_items_or_replace_original_evidence(saved):
    db, rid = saved
    r = db.run(rid)["result"]
    rd = r["rounds"][-1]
    rd["checks"][0]["resolved"] = ["1.0.0"]
    r["rulings"] = [
        dict(
            key="1.0.0",
            role=ROLES[0],
            outcome=SKIP,
            action=SKIP,
            issue="標示",
            file="SourcePanel.vue",
            line=301,
            reason="人工略過此項",
        )
    ]
    rows = [e for group in goals(r, rd) for e in group]
    assert [e.number for e in rows if e.pending] == [2, 3]
    skipped = next(e for e in rows if e.number == 1)
    assert skipped.status == SKIP
    assert "人工略過此項" in skipped.detail and "核對第一則" in skipped.detail


def test_markup_and_legacy_history(saved, qtbot):
    db, rid = saved
    r = db.run(rid)["result"]
    long_quote = "long_method_name" * 50
    r["activity"][1]["detail"] = long_quote
    r["activity"][1]["title"] = '<a href="https://example.invalid">目標</a>'
    db.update(rid, result=r)
    dialog = ResultDialog(None, db, rid)
    qtbot.addWidget(dialog)
    link = next(w for w in dialog.activity.findChildren(QLabel) if "https://" in w.text())
    assert link.textFormat() == Qt.TextFormat.PlainText
    dialog.tabs.setCurrentWidget(dialog.activity)
    dialog.show()
    card = next(row for row in dialog.activity.rows if link in row.findChildren(QLabel))
    button(card, "展開").click()
    evidence = card.findChild(QPlainTextEdit)
    qtbot.waitUntil(lambda: evidence.isVisible())
    assert long_quote in evidence.toPlainText()
    cursor = evidence.document().find(long_quote)
    evidence.setTextCursor(cursor)
    qtbot.waitUntil(lambda: cursor.block().lineCount() > 1)
    assert evidence.horizontalScrollBar().maximum() == 0
    r.pop("activity")
    db.update(rid, result=r)
    legacy = ResultDialog(None, db, rid)
    qtbot.addWidget(legacy)
    page = legacy.activity
    assert not page.groups and "未記錄目標" in page.timeline.toPlainText()
    assert (
        "引文" not in page.timeline.toPlainText() and "對話 ID xyz" in page.technical.toPlainText()
    )

    r["rounds"][0].pop("attempt")
    r["activity"] = [
        dict(
            stamp="2026-12-17T23:52:55",
            stage="單項複核",
            attempt=0,
            key="1.0.0",
            goal="1",
            title="目前複核問題",
        )
    ]
    db.update(rid, result=r)
    followup = ResultDialog(None, db, rid)
    qtbot.addWidget(followup)
    assert "初審未記錄目標" in followup.activity.timeline.toPlainText()
    entry = next(e for g in followup.activity.groups for e in g if e.key == "1.0.0")
    assert "目前複核問題" not in entry.title
    assert "目前複核問題" in entry.detail and "初審未記錄目標" in entry.detail


def test_clear_review_still_explains_the_goal_and_result(saved, qtbot):
    db, rid = saved
    r = db.run(rid)["result"]
    rd = r["rounds"][0]
    rd["ok"] = True
    for check in rd["checks"]:
        check.update(verdict="PASS", findings=[])
    event = r["activity"][1] | dict(stage="初審", title="畫面能正常載入嗎？")
    r["activity"] = [event, event | dict(outcome="通過", result="可以讀取多頁檔案。")]
    db.update(rid, result=r, state="待結案")
    dialog = ResultDialog(None, db, rid)
    qtbot.addWidget(dialog)
    [[entry]] = dialog.activity.groups
    assert entry.status == "通過" and entry.conclusion == "可以讀取多頁檔案。"
    assert "畫面能正常載入嗎？" in entry.title and "命中 2 處" in entry.detail

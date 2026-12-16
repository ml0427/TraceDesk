"""One physical double-click must not both open the scope page and confirm it."""

import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tracedesk.files import Snapshot
from tracedesk.rule_editor import RuleEditor
from tracedesk.rule_store import active_rules, all_rules
from tracedesk.rule_templates import TemplateDialog
from tracedesk.store import Store

RULE = dict(
    category="表單",
    title="必填欄位",
    condition="表單送出時",
    rule="必填欄位不得留白。",
    suggestion="檢查空值與全空白。",
    severity="建議",
    source="團隊規範",
)


@pytest.mark.parametrize("dialog_type", [RuleEditor, TemplateDialog])
def test_double_click_stops_at_project_confirmation(tmp_path, qtbot, dialog_type):
    store = Store(tmp_path / "db")
    pid = store.add(tmp_path / "alpha", "alpha", "初始快照", "", Snapshot({"a.py": "x"}), {})
    rules = [RULE]
    if dialog_type is TemplateDialog:
        rules.append(RULE | {"title": "再確認"})
        folder = store.folder / "rule-templates"
        folder.mkdir()
        (folder / "sample.json").write_text(json.dumps(rules), encoding="utf-8")

    dialog = dialog_type(None, store, pid)
    qtbot.addWidget(dialog)
    dialog.show()
    if dialog_type is RuleEditor:
        dialog.manual.click()
        dialog.fill(RULE)
    QApplication.processEvents()

    # Qt delivers a click, a double-click press and a release at the same screen position.
    button = dialog.next
    left = Qt.MouseButton.LeftButton
    center = button.rect().center()
    position = button.mapToGlobal(center)
    qtbot.mouseClick(button, left, pos=center)
    QApplication.processEvents()
    pos = button.mapFromGlobal(position)
    qtbot.mouseDClick(button, left, pos=pos)
    qtbot.mouseRelease(button, left, pos=pos)

    assert dialog.isVisible()
    assert dialog.stack.currentIndex() == dialog.stack.count() - 1
    assert all_rules(store) == []
    assert not store.all("SELECT * FROM shared_rule_history")
    assert not store.all("SELECT * FROM shared_rule_projects")

    qtbot.mouseClick(dialog.next, left)
    assert dialog.result() == dialog.DialogCode.Accepted
    assert {r["title"] for r in active_rules(store, pid)} == {r["title"] for r in rules}

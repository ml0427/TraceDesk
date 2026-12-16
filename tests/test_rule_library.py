"""End-to-end entry points and library actions on isolated projects."""

import test_rule_store as cases
import test_ui as ui
from PySide6.QtCore import Qt

from tracedesk import rule_library
from tracedesk.dialogs import Settings
from tracedesk.disputes import RECHECK
from tracedesk.rule_editor import RuleEditor
from tracedesk.rule_library import ProjectRules, RuleLibrary
from tracedesk.rule_store import active_rules, all_rules, history, save_rule
from tracedesk.rule_templates import TemplateDialog
from tracedesk.sample import create_demo

projects = cases.projects
themed_app = ui.themed_app
window = ui.window
RULE = cases.FIELDS


def test_library_create_search_filter_edit_history_and_archive(qtbot, projects, monkeypatch):
    store, first, second = projects
    dialog = RuleLibrary(None, store, first)
    qtbot.addWidget(dialog)
    dialog.show()
    assert not dialog.manage.isEnabled()
    assert "從案例建立" in dialog.details.toPlainText()

    def add(editor):
        assert editor.pid == first
        editor.manual.click()
        editor.fill(RULE)
        editor.advance()
        assert not all_rules(store)
        editor.advance()
        return editor.result()

    monkeypatch.setattr(RuleEditor, "exec", add)
    dialog.add.click()
    rule_id = dialog.tree.current_rule()["id"]
    assert dialog.manage.isEnabled() and len(active_rules(store, first)) == 1
    assert "one" in dialog.details.toPlainText()
    save_rule(store, RULE | {"title": "訊息 10"}, [second])
    save_rule(store, RULE | {"title": "訊息 2"}, [])
    dialog.load()
    dialog.search.setText("訊息")
    assert [item.text(0) for item in dialog.tree.leaves] == ["訊息 2", "訊息 10"]
    dialog.mine.setChecked(True)
    assert not dialog.tree.leaves and not dialog.edit.isEnabled()
    dialog.search.clear()
    assert len(dialog.tree.leaves) == 1 and dialog.tree.current_rule()["id"] == rule_id

    def edit(editor):
        assert editor.stack.currentIndex() == 1
        editor.title.setText("更新後的規範")
        editor.projects[second].setChecked(True)
        editor.advance()
        editor.advance()
        return editor.result()

    monkeypatch.setattr(RuleEditor, "exec", edit)
    dialog.edit.click()
    assert dialog.versions.count() == 2
    assert "更新後的規範" in dialog.details.toPlainText()
    dialog.versions.setCurrentIndex(1)
    assert RULE["title"] in dialog.details.toPlainText()
    assert not dialog.edit.isEnabled() and not dialog.archive.isEnabled()
    dialog.versions.setCurrentIndex(0)
    monkeypatch.setattr(rule_library, "confirm", lambda *a: False)
    dialog.archive.click()
    assert len(history(store, rule_id)) == 2
    monkeypatch.setattr(rule_library, "confirm", lambda *a: True)
    dialog.archive.click()
    assert history(store, rule_id)[0]["archived"]
    assert not active_rules(store, first)
    assert [r["title"] for r in active_rules(store, second)] == ["訊息 10"]


def test_project_rules_toggle_a_category_with_one_exception(qtbot, projects, monkeypatch):
    store, first, second = projects
    for title in ("欄位 2", "欄位 3", "欄位 10"):
        save_rule(store, RULE | {"title": title}, [second])
    cancel = ProjectRules(None, store, first)
    qtbot.addWidget(cancel)
    cancel.select(True)
    cancel.reject()
    assert not active_rules(store, first)
    dialog = RuleLibrary(None, store, first)
    qtbot.addWidget(dialog)

    def choose(settings):
        settings.tree.topLevelItem(0).setCheckState(0, Qt.CheckState.Checked)
        settings.tree.leaves[1].setCheckState(0, Qt.CheckState.Unchecked)
        assert len(settings.tree.checked()) == 2
        assert not active_rules(store, first)
        settings.next.click()
        return settings.result()

    monkeypatch.setattr(ProjectRules, "exec", choose)
    dialog.manage.click()
    assert "2 / 3" in dialog.summary.text()
    assert [r["title"] for r in active_rules(store, first)] == ["欄位 2", "欄位 10"]
    assert len(active_rules(store, second)) == 3


def test_settings_and_memory_open_current_library_and_template(window, qtbot, monkeypatch):
    pid = create_demo(window.db)
    window.refresh(pid)
    qtbot.waitUntil(lambda: not window.watching, timeout=15000)
    window.navigate(1)
    seen = []

    def browse(dlg):
        seen.append(("template", dlg.pid))
        return False

    def launch(dlg):
        seen.append(("library", dlg.pid))
        dlg.templates.click()
        return False

    monkeypatch.setattr(TemplateDialog, "exec", browse)
    monkeypatch.setattr(RuleLibrary, "exec", launch)
    window.memory.shared.click()
    settings = Settings(window, window.db, pid)
    settings.tabs.setCurrentIndex(1)
    settings.shared.click()
    settings.reject()
    assert seen == [("library", pid), ("template", pid)] * 2
    assert not all_rules(window.db)


def test_memory_and_ruling_prefill_only_visible_summary(window, qtbot, monkeypatch):
    pid = create_demo(window.db)
    vid = window.db.project(pid)["current"]
    window.db.remember(
        vid,
        [
            dict(
                category="業務邏輯",
                title="購物車數量",
                detail="數量應為正整數",
                path="cart.py",
                line=3,
                quote="def valid_quantity(quantity):",
            )
        ],
        [],
    )
    ruling = dict(
        task=1,
        role="寫法審查",
        file="cart.py",
        line=3,
        action=RECHECK,
        note="反證摘要",
        outcome="證據不足",
        issue="欄位驗證問題",
        reason="判定摘要",
        hashes={},
        quote="private source",
        path="cart.py",
        git_evidence="private Git state",
    )
    monkeypatch.setattr(window.db, "rulings", lambda project: [ruling])
    seen = []

    def prefill(dlg):
        seen.append(dlg.case.toPlainText())
        assert dlg.stack.currentIndex() == 0 and dlg.control is None
        return False

    monkeypatch.setattr(RuleEditor, "exec", prefill)
    window.refresh(pid)
    qtbot.waitUntil(lambda: not window.watching, timeout=15000)
    window.navigate(1)
    memory = window.memory
    for kind in ("AI 記憶", "爭議裁決"):
        memory.kind.setCurrentText(kind)
        tree = memory.left
        tree.expandAll()
        item = tree.topLevelItem(0)
        if item.childCount():
            item = item.child(0)
        tree.setCurrentItem(item)
        tree.scrollToItem(item)
        memory.file_menu(tree.visualItemRect(item).center())
        action = memory.path_menu.actions()[0]
        assert "整理為共用規範" in action.text()
        memory.path_menu.hide()
        action.trigger()
    assert len(seen) == 2 and "數量應為正整數" in seen[0]
    assert "valid_quantity" not in seen[0] and "cart.py" not in seen[0]
    assert "判定摘要" in seen[1] and "private" not in seen[1]
    assert not all_rules(window.db)

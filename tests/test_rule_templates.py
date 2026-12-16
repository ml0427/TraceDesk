"""Preview synthetic JSON templates with an isolated library and Qt dialog."""

import json
from types import SimpleNamespace

import pytest
import test_rule_store as cases
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tracedesk import rule_templates as templates
from tracedesk.files import Problem
from tracedesk.rule_store import active_rules, all_rules, history, save_rule
from tracedesk.store import Store

projects = cases.projects
FIRST = cases.FIELDS | {"category": "Form", "title": "欄位 2"}
SECOND = FIRST | {"title": "欄位 10", "severity": "待確認"}
OTHER = FIRST | {"category": "List", "title": "清單排序", "rule": "依名稱排序。"}


def write(path, rules):
    path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8-sig")
    return path


@pytest.fixture
def folder(projects):
    store, *_ = projects
    path = store.folder / "rule-templates"
    path.mkdir()
    return path


@pytest.fixture
def open_dialog(qtbot, projects, monkeypatch):
    store, pid, _ = projects
    monkeypatch.setattr(templates, "info", lambda _, message: pytest.fail(str(message)))

    def open_one():
        dialog = templates.TemplateDialog(None, store, pid)
        qtbot.addWidget(dialog)
        dialog.show()
        return dialog

    return open_one


def button(owner, text):
    return next(b for b in owner.findChildren(QPushButton) if b.text() == text)


def assert_empty(store):
    assert all_rules(store) == []
    assert not store.all("SELECT * FROM shared_rule_history")
    assert not store.all("SELECT * FROM shared_rule_projects")


def test_read_template_validates_whole_file_before_preview(folder):
    path = write(folder / "form.json", [FIRST | {"title": "  欄位 2  "}, SECOND])
    assert templates.read_template(path) == [FIRST, SECOND]
    for invalid in (
        FIRST,
        [],
        [FIRST | {"title": str(i)} for i in range(101)],
        [FIRST, FIRST | {"category": " form "}],
        [FIRST, SECOND | {"projects": [1]}],
        [FIRST, OTHER | {"source": "password=secret123"}],
    ):
        with pytest.raises(Problem):
            templates.read_template(write(path, invalid))
    valid = json.dumps([FIRST]).encode("utf-8")
    for raw, reason in (
        (b"\xff", "無法讀取"),
        (valid.replace(b"{", b'{"title":"one",', 1), "重複的欄位"),
        (valid.ljust(templates.MAX_BYTES + 1), "範本過大"),
    ):
        path.write_bytes(raw)
        with pytest.raises(Problem, match=reason):
            templates.read_template(path)
    with pytest.raises(Problem):
        templates.read_template(folder / "missing.json")


def test_both_preview_pages_and_cancel_are_read_only(projects, folder, open_dialog):
    store, pid, other = projects
    write(folder / "list10.json", [OTHER])
    write(folder / "list2.json", [SECOND, FIRST])
    dialog = open_dialog()
    assert dialog.files.currentText() == "list2"
    assert dialog.tree.checked() == [FIRST, SECOND]
    assert dialog.details.isReadOnly() and dialog.preview_all.isReadOnly()
    dialog.tree.setCurrentItem(dialog.tree.leaves[1])
    assert all(value in dialog.details.toPlainText() for value in SECOND.values())
    assert_empty(store)
    dialog.next.click()
    assert dialog.stack.currentIndex() == 1 and dialog.projects.selected() == [pid]
    assert all(r["title"] in dialog.preview_all.toPlainText() for r in (FIRST, SECOND))
    dialog.projects.projects[other].click()
    assert_empty(store)
    button(dialog, "取消").click()
    assert not dialog.isVisible() and dialog.saved_ids == []
    assert_empty(store)


def test_category_leaf_back_and_confirm_across_projects(projects, folder, open_dialog):
    store, a, b = projects
    write(folder / "batch.json", [SECOND, OTHER, FIRST])
    dialog = open_dialog()
    dialog.select(False)
    assert not dialog.next.isEnabled()
    group = dialog.tree.topLevelItem(0)
    group.setCheckState(0, Qt.CheckState.Checked)
    assert dialog.tree.checked() == [FIRST, SECOND]
    dialog.next.click()
    assert OTHER["title"] not in dialog.preview_all.toPlainText()
    dialog.projects.projects[b].click()
    dialog.back.click()
    assert dialog.stack.currentIndex() == 0 and dialog.tree.checked() == [FIRST, SECOND]
    group.child(1).setCheckState(0, Qt.CheckState.Unchecked)
    assert group.checkState(0) == Qt.CheckState.PartiallyChecked
    dialog.tree.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
    dialog.next.click()
    assert dialog.batch == [FIRST, OTHER]
    assert SECOND["title"] not in dialog.preview_all.toPlainText()
    assert set(dialog.projects.selected()) == {a, b}
    assert_empty(store)
    dialog.next.click()
    assert dialog.result() == dialog.DialogCode.Accepted
    reopened = Store(store.folder)
    assert len(dialog.saved_ids) == 2
    for pid in (a, b):
        assert active_rules(reopened, pid) == [
            fields | dict(id=key, version=1)
            for fields, key in zip((FIRST, OTHER), dialog.saved_ids)
        ]


def test_skip_existing_without_overwriting_and_save_unassigned(projects, folder, open_dialog):
    store, a, b = projects
    key = save_rule(store, FIRST, [b])
    before = history(store, key)
    write(folder / "batch.json", [FIRST | {"category": " form ", "rule": "不應覆寫"}, OTHER])
    dialog = open_dialog()
    assert "略過 1 條" in dialog.subtitle.text()
    assert dialog.tree.checked() == [OTHER]
    dialog.next.click()
    button(dialog.projects, "清除").click()
    assert not dialog.projects.selected() and "僅存入規範庫" in dialog.projects.applies.text()
    dialog.next.click()
    assert len(dialog.saved_ids) == 1 and history(store, key) == before
    assert [row["projects"] for row in all_rules(store)] == [[b], []]
    assert not active_rules(store, a)
    again = open_dialog()
    assert "都已存在" in again.details.toPlainText()
    assert not again.tree.checked() and not again.next.isEnabled()


def test_invalid_file_discards_previous_preview_and_project_choices(
    projects, folder, open_dialog, monkeypatch
):
    store, pid, _ = projects
    write(folder / "a.json", [FIRST])
    bad = folder / "b.json"
    bad.write_bytes(b"{")
    dialog = open_dialog()
    dialog.next.click()
    dialog.projects.check_all(True)
    dialog.back.click()
    dialog.files.setCurrentIndex(1)
    assert not dialog.tree.leaves and not dialog.next.isEnabled()
    assert "無法讀取" in dialog.details.toPlainText()
    assert not dialog.preview_all.toPlainText() and not dialog.batch
    assert dialog.projects.selected() == [pid]
    write(bad, [SECOND])
    monkeypatch.setattr(
        templates, "QFileDialog", SimpleNamespace(getOpenFileName=lambda *_: (bad.as_posix(), ""))
    )
    dialog.browse.click()
    assert dialog.files.count() == 2 and dialog.tree.checked() == [SECOND]
    assert_empty(store)


def test_duplicate_added_during_preview_does_not_save_partial_batch(
    projects, folder, open_dialog, monkeypatch
):
    store, _, other = projects
    write(folder / "batch.json", [FIRST, SECOND])
    dialog = open_dialog()
    dialog.next.click()
    existing = save_rule(Store(store.folder), SECOND, [other])
    errors = []
    monkeypatch.setattr(templates, "info", lambda _, exc: errors.append(str(exc)))
    dialog.next.click()
    assert dialog.isVisible() and not dialog.saved_ids
    assert errors and "同名" in errors[0]
    assert [r["id"] for r in all_rules(store)] == [existing]
    assert len(history(store, existing)) == 1

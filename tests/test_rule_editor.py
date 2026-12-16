"""Exercise the real Qt job and shared-rule store without contacting a model."""

from threading import Event

import pytest

from tracedesk import rule_editor
from tracedesk.files import Problem, Snapshot
from tracedesk.rule_draft import FIELDS
from tracedesk.rule_store import active_rules, all_rules, history, save_rule
from tracedesk.store import Store

CASE = "/home/runner/work/1/s/src/Checkout.java\n表單欄位只輸入空白也通過驗證。"
DRAFT = dict(
    category="輸入驗證",
    title="必填欄位不可只有空白",
    condition="接收表單時",
    rule="拒絕只有空白的必填欄位。",
    suggestion="檢查空值、空字串與全空白。",
    severity="待確認",
    source="待確認，請核對欄位規格。",
)


@pytest.fixture
def projects(tmp_path):
    store = Store(tmp_path / "db")
    ids = [
        store.add(
            tmp_path / name, name, "初始快照", "", Snapshot({"entry.py": name}), {"model": name}
        )
        for name in ("alpha", "beta", "gamma")
    ]
    return store, *ids


@pytest.fixture
def editor(projects, monkeypatch, qtbot):
    store, pid, *_ = projects
    dialogs = []

    def open_editor(*, draft=None, **kwargs):
        def unexpected(*args):
            raise AssertionError("本次編輯不應要求 AI 整理")

        monkeypatch.setattr(rule_editor, "draft_rule", draft or unexpected)
        dialog = rule_editor.RuleEditor(None, store, pid, **kwargs)
        qtbot.addWidget(dialog)
        dialogs.append(dialog)
        dialog.show()
        return dialog

    yield open_editor
    # Even when an assertion fails, let the real Job finish before destroying its QThread.
    for dialog in dialogs:
        if dialog.control is not None:
            dialog.control.stop.set()
            qtbot.waitUntil(lambda: dialog.control is None, timeout=8000)


def assert_empty(store):
    assert all_rules(store) == []
    assert not store.all("SELECT * FROM shared_rule_history")
    assert not store.all("SELECT * FROM shared_rule_projects")


def test_draft_is_editable_and_scoped_only_after_confirmation(editor, projects, qtbot):
    store, first, second, untouched = projects
    calls = []

    def organize(text, categories, settings, control):
        calls.append((text, categories, settings["model"]))
        return DRAFT.copy()

    dialog = editor(draft=organize)
    dialog.case.insertPlainText(CASE)
    dialog.next.click()
    qtbot.waitUntil(lambda: dialog.control is None)
    assert calls == [(CASE, [], "alpha")]
    assert dialog.stack.currentIndex() == 1
    assert dialog.values() == DRAFT
    assert_empty(store)

    edited = dict(
        category="表單檢核",
        title="欄位必須有實際內容",
        condition="接收線上申請表單",
        rule="必填欄位移除首尾空白後至少要有一個字。",
        suggestion="補上只輸入空白的測試。",
        severity="建議",
        source="團隊討論紀錄",
    )
    assert dialog.category.isEditable()
    dialog.category.setEditText(edited["category"])
    dialog.title.setText(edited["title"])
    dialog.severity.setCurrentText(edited["severity"])
    for key in ("condition", "rule", "suggestion", "source"):
        field = dialog.fields[key]
        assert not field.isReadOnly()
        field.setPlainText(edited[key])
    dialog.next.click()
    assert dialog.stack.currentIndex() == 2
    assert all(value in dialog.preview.toPlainText() for value in edited.values())
    assert [p for p, box in dialog.projects.items() if box.isChecked()] == [first]
    dialog.projects[second].click()
    assert_empty(store)
    dialog.next.click()
    assert dialog.result() == dialog.DialogCode.Accepted
    saved = edited | dict(id=dialog.saved_id, version=1)
    assert active_rules(store, first) == active_rules(store, second) == [saved]
    assert not active_rules(store, untouched)
    assert "Checkout.java" not in str(history(store, dialog.saved_id))


def test_cancel_at_final_preview_discards_the_entire_case(editor, projects, qtbot):
    dialog = editor(case=CASE, draft=lambda *args: DRAFT.copy())
    dialog.next.click()
    qtbot.waitUntil(lambda: dialog.control is None)
    dialog.next.click()
    assert dialog.stack.currentIndex() == 2
    dialog.check_all(True)
    dialog.cancel.click()
    assert not dialog.isVisible() and dialog.saved_id is None
    assert_empty(projects[0])


def test_manual_rule_then_edit_and_move_assignment(editor, projects):
    store, first, second, _ = projects
    create = editor()
    create.manual.click()
    create.next.click()
    assert create.stack.currentIndex() == 1 and create.error.isVisible()
    assert_empty(store)
    create.fill(DRAFT)
    create.next.click()
    create.next.click()
    (original,) = all_rules(store)
    assert original["projects"] == [first]
    edit = editor(existing=original)
    assert edit.stack.currentIndex() == 1
    assert {key: original[key] for key in FIELDS} == edit.values() == DRAFT
    edit.title.setText("改用明確的必填條件")
    edit.next.click()
    edit.projects[first].click()
    edit.projects[second].click()
    assert all_rules(store) == [original]
    edit.next.click()
    assert edit.saved_id == original["id"]
    assert not active_rules(store, first)
    (current,) = active_rules(store, second)
    assert current["version"] == 2 and current["title"] == edit.title.text()
    assert [v["projects"] for v in history(store, edit.saved_id)] == [[second], [first]]


def test_existing_categories_and_failure_leave_all_versions_unchanged(editor, projects, qtbot):
    store, _, second, _ = projects
    saved = save_rule(store, DRAFT, [second])
    before = history(store, saved)
    received = []

    def failure(text, categories, settings, control):
        received.append(categories)
        raise Problem("模擬整理失敗")

    dialog = editor(case=CASE, draft=failure)
    dialog.next.click()
    qtbot.waitUntil(lambda: dialog.control is None)
    assert received == [[DRAFT["category"]]]
    assert "模擬整理失敗" in dialog.error.text()
    assert dialog.stack.currentIndex() == 0 and dialog.case.toPlainText() == CASE
    assert not dialog.case.isReadOnly() and dialog.next.isEnabled()
    assert history(store, saved) == before and len(all_rules(store)) == 1


def test_preview_rejects_stale_version_and_keeps_unsaved_edits(editor, projects):
    store, first, second, _ = projects
    rid = save_rule(store, DRAFT, [first])
    (original,) = all_rules(store)
    dialog = editor(existing=original)
    dialog.title.setText("本機尚未確認的編輯")
    dialog.next.click()
    latest = DRAFT | {"severity": "建議"}
    save_rule(store, latest, [second], rule_id=rid, expected_version=1)
    dialog.next.click()
    assert dialog.isVisible() and dialog.saved_id is None and dialog.error.isVisible()
    assert dialog.title.text() == "本機尚未確認的編輯"
    assert not active_rules(store, first)
    assert active_rules(store, second) == [latest | dict(id=rid, version=2)]
    assert len(history(store, rid)) == 2


def test_case_without_selected_projects_stays_in_library_only(editor, projects):
    store, first, second, third = projects
    dialog = editor()
    dialog.manual.click()
    dialog.fill(DRAFT)
    dialog.next.click()
    dialog.check_all(False)
    assert_empty(store)
    dialog.next.click()
    assert all_rules(store)[0]["projects"] == []
    assert not any(active_rules(store, pid) for pid in (first, second, third))


def test_declining_to_regenerate_preserves_the_edited_draft(editor, projects, monkeypatch, qtbot):
    calls = []

    def organize(*args):
        calls.append(args[0])
        return DRAFT.copy()

    dialog = editor(case=CASE, draft=organize)
    dialog.next.click()
    qtbot.waitUntil(lambda: dialog.control is None)
    dialog.title.setText("先保留修改過的版本")
    dialog.back.click()
    monkeypatch.setattr(rule_editor, "confirm", lambda *args: False)
    dialog.next.click()
    assert dialog.control is None and calls == [CASE]
    dialog.manual.click()
    assert dialog.stack.currentIndex() == 1
    assert dialog.values() == DRAFT | {"title": "先保留修改過的版本"}
    assert_empty(projects[0])


@pytest.mark.parametrize("key", ["category", "condition", "suggestion", "source", "severity"])
def test_back_preserves_partial_manual_input_without_title_or_rule(
    key, editor, projects, monkeypatch
):
    dialog = editor(case=CASE)
    dialog.manual.click()
    if key == "severity":
        dialog.severity.setCurrentText("建議")
    elif key == "category":
        dialog.category.setEditText("新分類")
    else:
        dialog.fields[key].setPlainText(DRAFT[key])
    before = dialog.values()
    dialog.back.click()
    prompts = []

    def decline(*args):
        prompts.append(args)
        return False

    monkeypatch.setattr(rule_editor, "confirm", decline)
    dialog.next.click()
    assert len(prompts) == 1 and dialog.control is None
    dialog.manual.click()
    assert dialog.stack.currentIndex() == 1 and dialog.values() == before
    assert_empty(projects[0])


@pytest.mark.parametrize("action", ["stop", "cancel", "close"])
def test_stop_or_close_while_drafting_discards_late_result(action, editor, projects, qtbot):
    started = Event()

    def delayed(text, categories, settings, control):
        started.set()
        if not control.stop.wait(timeout=5):
            raise Problem("測試未收到停止要求")
        return DRAFT.copy()

    dialog = editor(case=CASE, draft=delayed)
    dialog.next.click()
    qtbot.waitUntil(started.is_set)
    assert not dialog.next.isEnabled() and dialog.case.isReadOnly()
    control = dialog.control
    if action == "close":
        dialog.close()
    else:
        getattr(dialog, action).click()
    qtbot.waitUntil(lambda: dialog.control is None, timeout=8000)
    assert control.stop.is_set()
    assert not dialog.has_draft and dialog.saved_id is None
    assert dialog.isVisible() == (action == "stop")
    if action == "stop":
        assert dialog.stack.currentIndex() == 0 and dialog.case.toPlainText() == CASE
        assert not dialog.case.isReadOnly() and dialog.next.isEnabled()
    assert_empty(projects[0])


@pytest.mark.parametrize("case", ["  ", "password: plaintext"])
def test_invalid_case_does_not_start_a_job(case, editor, projects):
    dialog = editor(case=case)
    dialog.next.click()
    assert dialog.control is None and dialog.stack.currentIndex() == 0
    assert dialog.error.isVisible()
    assert_empty(projects[0])

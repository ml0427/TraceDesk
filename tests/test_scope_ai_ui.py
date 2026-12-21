import json
from threading import Event

import pytest
from PySide6.QtCore import QThread
from test_scope_dialog import paths, select

from tracedesk import scope_dialog, scope_suggestions
from tracedesk.files import Problem, capture, reason

PATTERNS = "*.yml\n!/pinned.yml"
ADVICE = {
    "app.py": ("納入", "程式入口"),
    "generated.py": ("排除", "自動產生的程式"),
    "sample.py": ("待確認", "可能是範例"),
}


@pytest.fixture
def scope(tmp_path, qtbot, monkeypatch):
    fixed = ("AGENTS.md", "AGENTS.override.md", ".env")
    for name in (*ADVICE, *fixed, "local.yml", "other.yml", "pinned.yml"):
        (tmp_path / name).write_text("file content", encoding="utf8")
    snap = capture(tmp_path, patterns=PATTERNS)
    assert "pinned.yml" in snap.files
    calls = []

    def suggest(paths, control, progress):
        calls.append(list(paths))
        progress(1, 1)
        return {path: ADVICE[path] for path in paths}

    monkeypatch.setattr(scope_dialog, "suggest", suggest)
    dialog = scope_dialog.ScopeDialog(None, tmp_path, snap, PATTERNS)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.ai_btn.text() == "AI 建議範圍"
    assert not calls
    return dialog, snap, calls


def test_suggest_only_untouched_eligible_paths_and_restore_manual_draft(scope, qtbot):
    dialog, snap, calls = scope
    select(dialog.included, "app.py", "sample.py")
    dialog.exclude_btn.click()
    select(dialog.excluded, "app.py", "local.yml")
    dialog.include_btn.click()
    before = dialog.chosen.copy()
    assert before == (snap.files.keys() - {"sample.py"}) | {"local.yml"}

    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert calls == [["generated.py"]]
    assert dialog.chosen == before - {"generated.py"}
    assert "還原" in dialog.ai_btn.text()
    dialog.ai_btn.click()
    assert len(calls) == 1
    assert dialog.chosen == set(paths(dialog.included)) == before
    assert set(paths(dialog.excluded)) == set(dialog.paths) - before
    assert dialog.snap is snap and dialog.patterns == PATTERNS
    assert dialog.ai_btn.text() == "AI 建議範圍"


def test_apply_advice_preserves_uncertain_and_previously_included_files(scope, qtbot):
    dialog, snap, _ = scope
    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    dialog.uncertain_btn.click()
    assert "可能是範例" in dialog.hint.text()
    dialog.apply_btn.click()
    qtbot.waitUntil(lambda: dialog.result() == dialog.DialogCode.Accepted)
    assert dialog.snap.files.keys() == snap.files.keys() - {"generated.py"}
    assert reason("generated.py", dialog.patterns) == "自訂排除"
    assert not reason("pinned.yml", dialog.patterns)
    assert not reason("sample.py", dialog.patterns)


def test_preview_reasons_and_manual_overrides_are_applied_only_on_accept(scope, qtbot):
    dialog, snap, calls = scope
    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert len(calls) == 1 and sorted(calls[0]) == sorted(ADVICE)
    assert set(paths(dialog.included)) == snap.files.keys() - {"generated.py"}
    assert set(paths(dialog.excluded)) == snap.skipped.keys() | {"generated.py"}
    for name, (decision, why) in ADVICE.items():
        select(dialog.excluded if decision == "排除" else dialog.included, name)
        assert why in dialog.hint.text()
    select(dialog.excluded, "generated.py")
    dialog.include_btn.click()
    select(dialog.included, "sample.py")
    dialog.exclude_btn.click()
    assert dialog.chosen == snap.files.keys() - {"sample.py"}
    assert dialog.snap is snap and dialog.patterns == PATTERNS
    assert snap == capture(dialog.root, patterns=PATTERNS)

    dialog.apply_btn.click()
    qtbot.waitUntil(lambda: dialog.result() == dialog.DialogCode.Accepted)
    assert dialog.snap.files.keys() == snap.files.keys() - {"sample.py"}
    assert (
        reason("sample.py", dialog.patterns) == reason("future.yml", dialog.patterns) == "自訂排除"
    )
    assert not reason("generated.py", dialog.patterns)


def test_restore_after_manual_override_keeps_only_manual_moves(scope, qtbot):
    dialog, snap, _ = scope
    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    select(dialog.included, "sample.py")
    dialog.exclude_btn.click()
    dialog.ai_btn.click()
    assert not dialog.suggestions
    assert dialog.chosen == snap.files.keys() - {"sample.py"}
    assert set(paths(dialog.excluded)) == snap.skipped.keys() | {"sample.py"}
    assert dialog.patterns == PATTERNS and dialog.snap is snap


def test_real_prompt_uses_only_unprotected_names_and_never_empties_scope(
    tmp_path, qtbot, monkeypatch
):
    for name in ("source.py", "other.py", "local.yml", ".env"):
        (tmp_path / name).write_text("private file contents", encoding="utf8")
    snapshot = capture(tmp_path, patterns="*.yml")
    prompts = []

    class Fake:
        def ask(self, prompt, schema, settings, control, log):
            prompts.append(prompt)
            return {"groups": [{"ids": [1, 2], "decision": "排除", "reason": "建議排除"}]}, {}

    monkeypatch.setattr(scope_suggestions, "Codex", Fake)
    dialog = scope_dialog.ScopeDialog(None, tmp_path, snapshot, "*.yml")
    qtbot.addWidget(dialog)
    dialog.show()
    assert not prompts
    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    (prompt,) = prompts
    assert [x["path"] for x in json.loads(prompt.splitlines()[-1])] == ["other.py", "source.py"]
    assert not any(
        s in prompt for s in (str(tmp_path), "private file contents", "local.yml", ".env")
    )
    assert dialog.chosen == {"source.py", "other.py"}
    assert dialog.uncertain_btn.isVisible()
    assert all(value[0] == "待確認" for value in dialog.suggestions.values())
    dialog.reject()
    assert dialog.snap is snapshot and dialog.patterns == "*.yml"


def test_failure_leaves_draft_editable(scope, qtbot, monkeypatch):
    dialog, snap, _ = scope

    def fail(paths, control, progress):
        progress(1, 1)
        raise Problem("建議服務暫停")

    monkeypatch.setattr(scope_dialog, "suggest", fail)
    select(dialog.included, "sample.py")
    dialog.exclude_btn.click()
    before = dialog.chosen.copy()
    dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working)
    assert "建議服務暫停" in dialog.hint.text()
    assert dialog.ai_btn.isEnabled() and dialog.apply_btn.isEnabled()
    assert dialog.chosen == set(paths(dialog.included)) == before
    assert dialog.snap is snap and dialog.patterns == PATTERNS


@pytest.mark.parametrize("action", ["stop", "close"])
def test_stop_or_close_waits_for_worker_and_discards_results(scope, qtbot, monkeypatch, action):
    dialog, snap, _ = scope
    started, stopped = Event(), Event()

    def delayed(paths, control, progress):
        started.set()
        if not control.stop.wait(timeout=5):
            raise Problem("未收到停止要求")
        stopped.set()
        if action == "stop":
            control.check()
        return ADVICE.copy()

    monkeypatch.setattr(scope_dialog, "suggest", delayed)
    dialog.ai_btn.click()
    qtbot.waitUntil(started.is_set)
    busy = dialog.working and not dialog.apply_btn.isEnabled() and "停止" in dialog.ai_btn.text()
    if action == "close":
        dialog.close()
    else:
        dialog.ai_btn.click()
    qtbot.waitUntil(lambda: not dialog.working, timeout=8000)
    assert busy and stopped.is_set()
    assert not any(thread.isRunning() for thread in dialog.findChildren(QThread))
    assert dialog.isVisible() == (action == "stop")
    assert dialog.chosen == set(paths(dialog.included)) == snap.files.keys()
    assert dialog.snap is snap and dialog.patterns == PATTERNS

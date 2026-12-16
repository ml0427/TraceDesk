"""The library uses temporary databases and confirmed rules only."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tracedesk.files import Problem, Snapshot
from tracedesk.rule_store import (
    RULE_SCHEMA,
    active_rules,
    active_rules_in,
    all_rules,
    apply_selection,
    history,
    name_key,
    retire_rule,
    save_rule,
    save_rules,
)
from tracedesk.store import SCHEMA, Store

FIELDS = dict(
    category="輸入驗證",
    title="判斷必填欄位",
    condition="接收表單時",
    rule="必填欄位不得留白。",
    suggestion="一併檢查全空白字串。",
    severity="建議",
    source="待確認",
)


@pytest.fixture
def projects(tmp_path):
    store = Store(tmp_path / "db")
    ids = [
        store.add(tmp_path / n, n, "初始快照", "", Snapshot({"file.py": n})) for n in ("one", "two")
    ]
    return store, *ids


def test_upgrade_legacy_database_and_reopen(tmp_path):
    folder = tmp_path / "db"
    folder.mkdir()
    old = sqlite3.connect(folder / "memory.sqlite3")
    old.executescript(SCHEMA.removesuffix(RULE_SCHEMA))
    old.execute("INSERT INTO preferences VALUES('existing','1')")
    old.commit()
    old.close()
    store = Store(folder)
    assert all_rules(store) == [] and store.pref("existing") == 1
    rid = save_rule(store, FIELDS | {"title": "  判斷必填欄位 "}, [])
    reopened = Store(folder)
    (rule,) = all_rules(reopened)
    assert rule == FIELDS | dict(id=rid, version=1, projects=[], stamp=rule["stamp"])
    assert rule["stamp"] and history(reopened, rid) == [rule | dict(archived=False)]


def test_edit_retire_and_delete_project(projects):
    store, a, b = projects
    rid = save_rule(store, FIELDS, iter([b, a, b]))
    assert all_rules(store)[0]["projects"] == [a, b]
    revised = FIELDS | {"severity": "阻擋"}
    assert save_rule(store, revised, [b, a], rule_id=rid, expected_version=1) == rid
    other = Store(store.folder)
    with other.connection(True) as db:
        assert (
            active_rules_in(db, a) == active_rules_in(db, b) == [revised | dict(id=rid, version=2)]
        )
    store.forget(a)
    assert all_rules(other)[0]["projects"] == [b]
    assert not active_rules(other, a)
    assert active_rules(other, b) == [revised | dict(id=rid, version=2)]
    retire_rule(other, rid, 2)
    assert not all_rules(store) and not active_rules(store, b)
    newest, second, original = history(store, rid)
    assert newest["version"] == 3 and newest["archived"] and not newest["projects"]
    assert second["version"] == 2 and second["projects"] == [a, b]
    assert original["version"] == 1 and original["severity"] == "建議"
    with pytest.raises(Problem):
        save_rule(store, FIELDS, [b], rule_id=rid, expected_version=3)
    assert save_rule(store, FIELDS, []) != rid


def test_project_selection_preserves_other_subscribers_and_unmodified_versions(projects):
    store, a, b = projects
    first = save_rule(store, FIELDS, [a, b])
    second = save_rule(store, FIELDS | {"category": "資料檢核"}, [b])
    third = save_rule(store, FIELDS | {"title": "校驗"}, [a])
    selected = {second, third}
    expected = {first: 1, second: 1, third: 1}
    apply_selection(store, a, selected, expected=expected)
    assert [r["id"] for r in active_rules(store, a)] == [second, third]
    assert [r["id"] for r in active_rules(store, b)] == [first, second]
    assert [r["version"] for r in all_rules(store)] == [2, 2, 1]
    assert [r["projects"] for r in history(store, first)] == [[b], [a, b]]
    with pytest.raises(Problem):
        apply_selection(store, b, [], expected=expected)
    with pytest.raises(Problem):
        retire_rule(store, first, 1)
    assert len(active_rules(store, b)) == 2


def test_duplicate_or_invalid_fields_do_not_enter_history(projects):
    store, a, b = projects
    save_rule(store, FIELDS | {"title": "API"}, [a])
    rid = save_rule(store, FIELDS, [a])
    before = all_rules(store)
    for bad in (
        {"title": " Api "},
        {"case": "pasted private example"},
        {"draft": True},
        {"rule": "password=Abcdef1234567890"},
        {"severity": "unknown"},
    ):
        with pytest.raises(Problem):
            save_rule(store, FIELDS | bad, [b], rule_id=rid, expected_version=1)
    assert all_rules(store) == before and len(history(store, rid)) == 1
    assert not active_rules(store, b)


@pytest.mark.parametrize("bad", [999, 0, -1, 2**64, True, "1", None])
def test_untrusted_ids_rejected_atomically(projects, bad):
    store, a, b = projects
    rid = save_rule(store, FIELDS, [a])
    with pytest.raises(Problem):
        save_rule(store, FIELDS, [b, bad], rule_id=rid, expected_version=1)
    with pytest.raises(Problem):
        apply_selection(store, a, [bad], expected={rid: 1})
    with pytest.raises(Problem):
        apply_selection(store, bad, [], expected={rid: 1})
    with pytest.raises(Problem):
        apply_selection(store, a, [], expected={rid: bad})
    with pytest.raises(Problem):
        retire_rule(store, bad, 1)
    assert all_rules(store)[0]["projects"] == [a] and len(history(store, rid)) == 1


def test_two_writers_cannot_overwrite_each_other(projects):
    store, a, b = projects
    rid = save_rule(store, FIELDS, [a])
    ready = Barrier(2)

    def write(pid):
        ready.wait(timeout=10)
        try:
            save_rule(store, FIELDS | {"title": str(pid)}, [pid], rule_id=rid, expected_version=1)
        except Problem:
            return None
        return pid

    with ThreadPoolExecutor(max_workers=2) as workers:
        (winner,) = [result for result in workers.map(write, (a, b)) if result is not None]
    (row,) = all_rules(store)
    assert row["projects"] == [winner] and row["title"] == str(winner)
    assert len(history(store, rid)) == 2


def test_bulk_edit_fails_if_library_changed_while_open(projects):
    store, a, b = projects
    first = save_rule(store, FIELDS, [a])
    other = Store(store.folder)
    second = save_rule(other, FIELDS | {"title": "第二條"}, [a, b])
    with pytest.raises(Problem):
        apply_selection(store, a, [], expected={first: 1})
    assert [r["id"] for r in active_rules(store, a)] == [first, second]
    retire_rule(other, second, 1)
    with pytest.raises(Problem):
        apply_selection(store, a, [], expected={first: 1, second: 1})
    assert [r["id"] for r in active_rules(store, a)] == [first]


def test_bulk_selection_checks_other_subscribers_as_versions_grow(projects, monkeypatch):
    from tracedesk import rule_context

    store, a, b = projects
    rid = save_rule(store, FIELDS, [a, b])
    for version in range(1, 9):
        apply_selection(store, b, [] if version % 2 else [rid], expected={rid: version})
    before = active_rules(store, a)
    assert before[0]["version"] == 9
    monkeypatch.setattr(rule_context, "MAX_RULE_CHARS", rule_context.rule_size(before))
    with pytest.raises(Problem):
        apply_selection(store, b, [], expected={rid: 9})
    assert active_rules(store, b) == active_rules(store, a) == before
    assert len(history(store, rid)) == 9


def test_over_limit_rolls_back_all_changes_for_every_project(projects, monkeypatch):
    from tracedesk import rule_context

    store, a, b = projects
    first = save_rule(store, FIELDS, [a])
    second = save_rule(store, FIELDS | {"title": "第二條"}, [b])
    limit = max(rule_context.rule_size(active_rules(store, pid)) for pid in (a, b))
    monkeypatch.setattr(rule_context, "MAX_RULE_CHARS", limit)
    expected = {first: 1, second: 1}
    before = all_rules(store)
    with pytest.raises(Problem):
        save_rule(store, FIELDS, [a, b], rule_id=first, expected_version=1)
    with pytest.raises(Problem):
        save_rule(store, FIELDS | {"title": "第三條"}, [a])
    with pytest.raises(Problem):
        apply_selection(store, b, [first, second], expected=expected)
    assert all_rules(store) == before
    assert len(history(store, first)) == len(history(store, second)) == 1
    # Only the final combination must fit, so swapping two rules in one save succeeds.
    apply_selection(store, b, [first], expected=expected)
    assert [r["id"] for r in active_rules(store, b)] == [first]


def test_add_batch_preserves_order_history_and_projects(projects):
    store, a, b = projects
    rules = [FIELDS | {"title": "  API "}, FIELDS | {"title": "API", "category": "輸出"}]
    ids = save_rules(store, iter(rules), iter([b, a, b]))
    reopened = Store(store.folder)
    rows = all_rules(reopened)
    assert len(ids) == 2 and ids == [r["id"] for r in rows]
    assert [r["category"] for r in rows] == [r["category"] for r in rules]
    assert active_rules(reopened, a) == active_rules(reopened, b)
    for row in rows:
        assert row["version"] == 1 and row["projects"] == [a, b] and row["title"] == "API"
        assert history(reopened, row["id"]) == [row | dict(archived=False)]


def test_preview_and_all_write_routes_agree_on_duplicate_names(projects):
    store, a, _ = projects
    same = FIELDS | {"category": "Form", "title": "檢查"}
    case_variant = same | {"category": "  FORM  ", "title": "檢查 "}
    assert name_key(same) == name_key(case_variant)
    with pytest.raises(Problem):
        save_rules(store, [same, case_variant], [a])
    assert not all_rules(store)
    key = save_rule(store, same, [a])
    with pytest.raises(Problem):
        save_rules(store, [FIELDS, case_variant], [])
    assert len(all_rules(store)) == 1 and len(history(store, key)) == 1
    retire_rule(store, key, 1)
    save_rules(store, [case_variant], [])
    with pytest.raises(Problem):
        save_rule(store, same, [a])


def test_batch_limits_and_invalid_later_items(projects):
    store, a, _ = projects
    rules = [FIELDS | {"title": str(i)} for i in range(101)]
    for invalid in (
        None,
        [],
        rules,
        [FIELDS, {"title": "incomplete"}],
        [FIELDS, rules[1] | {"version": 9}],
        [FIELDS, rules[2] | {"source": "password=secret123"}],
    ):
        with pytest.raises(Problem):
            save_rules(store, invalid, [a])
    with pytest.raises(Problem):
        save_rules(store, rules[:1], [a, 999])
    assert not all_rules(store)
    assert len(save_rules(store, rules[:100], [])) == 100
    assert not active_rules(store, a)


def test_batch_checks_total_size_against_existing_rules_and_rolls_back(projects, monkeypatch):
    from tracedesk import rule_context

    store, a, b = projects
    save_rule(store, FIELDS, [b])
    before = all_rules(store)
    rules = [FIELDS | {"title": "甲"}, FIELDS | {"title": "乙"}]
    limit = rule_context.rule_size([r | {"id": i, "version": 1} for i, r in enumerate(rules, 2)])
    monkeypatch.setattr(rule_context, "MAX_RULE_CHARS", limit)
    with pytest.raises(Problem):
        save_rules(store, rules, [a, b])
    assert all_rules(store) == before and not active_rules(store, a)
    assert store.one("SELECT COUNT(*) AS n FROM shared_rule_history")["n"] == 1
    assert len(save_rules(store, rules, [a])) == 2

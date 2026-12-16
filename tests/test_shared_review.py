"""Shared criteria are review inputs frozen per run. No external models or user data."""

import pytest
import test_engine as cases
import test_handoff as handoff
from test_rule_store import FIELDS

from tracedesk.disputes import FIX, RECHECK, ROLES
from tracedesk.engine import LEARN, LOCAL, RANGE, REVIEW_ONLY, Pipeline, accept
from tracedesk.files import Stopped, capture
from tracedesk.knowledge import MEMORY
from tracedesk.reports import report
from tracedesk.rule_store import retire_rule, save_rule
from tracedesk.store import Store

project = cases.ctx
receipt_project = handoff.project
FIRST = FIELDS["rule"]
SECOND = "新版條件只適用於選填欄位。"


def test_shared_rules_stay_with_selected_projects_and_both_roles(tmp_path):
    db = Store(tmp_path / "db")
    projects = {}
    for name in ("alpha", "bravo", "charlie"):
        root = tmp_path / name
        root.mkdir()
        path = root / f"{name}.py"
        path.write_bytes(b"before")
        pid = db.add(root, name, "初始快照", "", capture(root), {"rules": f"{name}_manual"})
        projects[name] = pid
        path.write_bytes(f"{name}_after".encode())
        (root / "pending.py").write_bytes(b"not_approved")
    original = {pid: db.project(pid)["settings"] for pid in projects.values()}
    selected = {projects["alpha"], projects["bravo"]}
    key = save_rule(db, FIELDS, selected)
    for name, pid in projects.items():
        fake = cases.Fake(cases.review(), cases.review())
        # An untrusted initial payload must not inject a draft or override the real selection.
        rid = db.new_run(pid, REVIEW_ONLY, "", {"shared_rules": [{"rule": "unconfirmed"}]})
        assert Pipeline(db, rid, client=fake).execute() == "待結案"
        result = db.run(rid)["result"]
        assert [c["role"] for c in result["rounds"][-1]["checks"]] == list(ROLES)
        expected = [FIELDS | dict(id=key, version=1)] if pid in selected else []
        assert result.get("shared_rules", []) == expected
        assert db.project(pid)["settings"] == original[pid]
        assert len(fake.calls) == 2
        for prompt, _ in fake.calls:
            assert (FIRST in prompt) == (pid in selected)
            assert "unconfirmed" not in prompt and "not_approved" not in prompt
            for other in projects:
                assert (other + "_manual" in prompt) == (name == other)
                assert (other + "_after" in prompt) == (name == other)
        assert (FIRST in report(db, rid)) == (pid in selected)


@pytest.mark.parametrize("action", [RECHECK, FIX])
def test_old_disputes_keep_original_rule_after_edit_and_archive(project, action):
    db, pid = project.db, project.pid
    key = save_rule(db, FIELDS, [pid])
    old = cases.rejected(project, cases.finding())
    save_rule(db, FIELDS | {"rule": SECOND}, [pid], rule_id=key, expected_version=1)
    newer = db.new_run(pid, REVIEW_ONLY, "")
    retire_rule(db, key, 2)
    project.db = db = Store(db.folder)
    client = cases.Fake(cases.review(), cases.review())
    assert Pipeline(db, newer, client=client).execute() == "待結案"
    assert len(client.calls) == 2
    assert all(SECOND in p and FIRST not in p for p, _ in client.calls)
    assert SECOND in report(db, newer) and f"#{key} v2" in report(db, newer)
    after = cases.task(project, REVIEW_ONLY, cases.Fake(cases.review(), cases.review()))
    assert after["state"] == "待結案" and "shared_rules" not in after["result"]
    assert FIRST not in report(db, after["id"]) and SECOND not in report(db, after["id"])
    if action == FIX:
        project.file.write_text("return price - 3")
        reply = cases.judgment("已修正") | {"quote": "return price - 3"}
    else:
        reply = cases.judgment()
    client = cases.Fake(reply)
    assert cases.respond(project, old, action, client) == (
        "單項複核完成" if action == FIX else "待結案"
    )
    ((prompt, _),) = client.calls
    assert FIRST in prompt and SECOND not in prompt
    text = report(db, old)
    assert f"#{key} v1" in text and SECOND not in text
    assert all(field in text for field in FIELDS.values())
    if action == RECHECK:
        accept(db, old)


def test_mcp_receipt_freezes_rules_and_deduplicates_only_identical_versions(receipt_project):
    root, db, pid = receipt_project
    key = save_rule(db, FIELDS, [pid])

    def send():
        receipt = handoff.enqueue(db, handoff.params(root), wake=lambda _: None)
        return int(receipt.split("#", 1)[1].split("。", 1)[0])

    first = send()
    assert first == send()
    save_rule(db, FIELDS | {"rule": SECOND}, [pid], rule_id=key, expected_version=1)
    second = send()
    assert first != second and second == send()
    assert len(db.runs(pid)) == 2
    retire_rule(db, key, 2)
    db = Store(db.folder)
    for rid, rule in ((first, FIRST), (second, SECOND)):
        assert db.next_handoff()["id"] == rid
        assert db.run(rid)["result"]["shared_rules"][0]["rule"] == rule
        client = handoff.Client()
        assert Pipeline(db, rid, client=client).execute() == "待結案"
        assert len(client.calls) == 2 and all(rule in p for p in client.calls)


@pytest.mark.parametrize("legacy", [True, False])
def test_retry_never_imports_new_rules_into_a_frozen_or_legacy_run(project, legacy):
    db, pid = project.db, project.pid
    project.file.write_text("return price - 2")
    if not legacy:
        key = save_rule(db, FIELDS, [pid])
    failed = cases.task(project, REVIEW_ONLY, cases.Fake(cases.review(), Stopped("停止")))
    assert failed["state"] == "已停止"
    if legacy:
        assert "shared_rules" not in failed["result"]
        save_rule(db, FIELDS | {"rule": SECOND}, [pid])
    else:
        save_rule(db, FIELDS | {"rule": SECOND}, [pid], rule_id=key, expected_version=1)
    retry = cases.Fake(cases.review())
    run = cases.task(project, REVIEW_ONLY, retry, rid=failed["id"])
    assert run["state"] == "待結案"
    ((prompt, _),) = retry.calls
    assert SECOND not in prompt and (FIRST in prompt) == (not legacy)
    assert SECOND not in report(db, run["id"])


def test_only_review_tasks_receive_shared_rules(project):
    db, pid = project.db, project.pid
    key = save_rule(db, FIELDS, [pid])
    rid = db.new_run(pid, RANGE, "")
    assert db.run(rid)["result"]["shared_rules"] == [FIELDS | dict(id=key, version=1)]
    project.file.write_text("return price - 2")
    fake = cases.Fake({"cards": []})
    local = cases.task(project, LOCAL, fake)
    assert local["state"] == "完成" and not fake.calls
    learn = cases.task(project, LEARN, fake)
    assert learn["state"] == "完成"
    assert [schema for _, schema in fake.calls] == [MEMORY]
    assert FIRST not in fake.calls[0][0]
    for task in (local, learn):
        assert "shared_rules" not in task["result"]
        assert FIRST not in report(db, task["id"])

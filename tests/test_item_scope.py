"""Disputes verify the evidence for that item. Approval always verifies the whole index."""

from pathlib import Path

import pytest
import test_branches as branches
import test_engine as cases

from tracedesk.changes import StaleReview
from tracedesk.disputes import DISMISS, FIX, RECHECK, REMEMBER, RISK, SKIP, unresolved
from tracedesk.engine import REVIEW_ONLY, Pipeline, accept, submit_dispute
from tracedesk.files import Problem, git
from tracedesk.waivers import remembered

project = cases.ctx
repo = branches.repo


def review_pair(c, note="第二個意見"):
    other = c.root / "delivery.py"
    other.write_bytes(b"fee = 5\n")
    c.db.decide_index(c.db.project(c.pid), {"delivery.py"}, set())
    rid = cases.rejected(
        c, cases.finding(), cases.finding() | dict(path="delivery.py", issue=note, line=1)
    )
    c.file.write_bytes(b"return price - 3\n")
    return rid, other


def fix_price(c, rid):
    fixed = dict(outcome="已修正", reason="優惠已更新", path="main.py", quote="return price - 3")
    assert cases.respond(c, rid, FIX, cases.Fake(fixed), "") == "需處理"


@pytest.mark.parametrize("action", [SKIP, DISMISS, RISK, RECHECK])
def test_unrelated_fix_does_not_invalidate_another_decision(project, action, monkeypatch):
    c = project
    rid, _ = review_pair(c)
    fix_price(c, rid)
    opened = set()
    real = Path.open

    def monitor(path, *args, **kwargs):
        if path.is_relative_to(c.root):
            opened.add(path.name)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor)
    client = cases.Fake(
        dict(outcome="確認誤判", reason="運費符合規定", path="delivery.py", quote="fee = 5")
    )
    assert cases.respond(c, rid, action, client, "運費固定五元") == "單項複核完成"
    assert not (opened & {"main.py"})
    assert len(client.calls) == int(action == RECHECK)
    if client.calls:
        prompt = client.calls[0][0]
        assert "fee = 5" in prompt and "return price -" not in prompt
    r = c.db.run(rid)["result"]
    assert [rule["action"] for rule in r["rulings"]] == [FIX, action]
    assert "passed" not in r and not unresolved(r["rounds"][-1])
    with pytest.raises(Problem):
        accept(c.db, rid)


@pytest.mark.parametrize("change", ["main", "guide", "reference", "note"])
def test_changed_item_or_related_evidence_is_still_stale(project, change):
    note = "請比對 main.py 中的金額" if change == "reference" else "運費應收五元"
    rid, other = review_pair(project, note)
    if change == "main":
        other.write_bytes(b"fee = 7")
    if change == "guide":
        (project.root / "AGENTS.md").write_bytes(b"different policy")
    with pytest.raises(StaleReview):
        cases.respond(
            project,
            rid,
            RECHECK,
            cases.Fake(),
            "確認 main.py" if change == "note" else "確認運費",
            idx=1,
        )
    assert "rulings" not in project.db.run(rid)["result"]


def test_independent_recheck_rejects_concurrent_edits_before_saving(project):
    rid, other = review_pair(project)

    def changed_during_recheck():
        other.write_bytes(b"fee = 8")
        return dict(outcome="確認誤判", reason="符合", path="delivery.py", quote="fee = 5")

    assert cases.respond(project, rid, RECHECK, cases.Fake(changed_during_recheck), idx=1) == "失敗"
    r = project.db.run(rid)["result"]
    assert "過期" in r["error"] and "rulings" not in r
    assert len(unresolved(r["rounds"][-1])) == 2


def test_all_manual_decisions_still_require_global_verification(project):
    other = project.root / "delivery.py"
    other.write_bytes(b"fee = 5\n")
    project.db.decide_index(project.db.project(project.pid), {"delivery.py"}, set())
    rid = cases.rejected(project, cases.finding())
    other.write_bytes(b"fee = 0\n")
    assert cases.respond(project, rid, SKIP, cases.Fake(), "") == "單項複核完成"
    result = project.db.run(rid)["result"]
    assert "passed" not in result and not result["rounds"][-1]["ok"]
    assert result["rulings"][0]["outcome"] == SKIP
    with pytest.raises(Problem):
        accept(project.db, rid)


def first_review_after_main_commit(repo, *paths):
    root, db, pid = repo
    tip = branches.head(root)[1]
    choice = dict(branch="main", base=tip, head="main", tip=tip, pinned=False)
    rid = db.new_run(
        pid, REVIEW_ONLY, "核對第一版", dict(first_review_if_clean=True, workspace_selection=choice)
    )
    findings = [cases.finding() | dict(path=path, line=1) for path in paths]
    client = cases.Fake(cases.review("BLOCK", findings), cases.review())
    assert Pipeline(db, rid, client=client).execute() == "需處理"
    result = db.run(rid)["result"]
    scope = result["scope"]
    assert scope["first_review"] and scope["base"] == scope["tip"] == tip
    keys = {finding["path"]: key for key, (_, finding) in unresolved(result["rounds"][-1]).items()}
    branches.put(root, "a.py", "a=4\n")
    new = branches.commit(root, "repair a on main")
    assert branches.sync(db, pid)["oid"] == new != tip
    assert db.project(pid)["current"] != scope["baseline_id"]
    return db, rid, keys, scope


@pytest.mark.parametrize("action", [RECHECK, SKIP])
def test_first_review_unchanged_item_survives_main_commit_without_approving_it(repo, action):
    db, rid, keys, scope = first_review_after_main_commit(repo, "b.py")
    submit_dispute(db, rid, keys["b.py"], action, "第二項原本就符合規定")
    client = cases.Fake(dict(outcome="確認誤判", reason="符合規定", path="b.py", quote="b=2"))
    assert Pipeline(db, rid, client=client).execute() == "單項複核完成"
    assert len(client.calls) == int(action == RECHECK)
    if client.calls:
        assert "b=2" in client.calls[0][0] and "a=4" not in client.calls[0][0]
    result = db.run(rid)["result"]
    assert result["scope"] == scope
    assert result["rulings"][0]["action"] == action
    assert not unresolved(result["rounds"][-1]) and "passed" not in result
    with pytest.raises(Problem):
        accept(db, rid)


def test_first_review_changed_item_requires_latest_recheck_after_main_commit(repo):
    db, rid, keys, scope = first_review_after_main_commit(repo, "a.py", "b.py")
    with pytest.raises(StaleReview):
        submit_dispute(db, rid, keys["a.py"], RECHECK, "已修改第一項")
    assert not db.run(rid)["result"].get("rulings")
    submit_dispute(db, rid, keys["a.py"], FIX, "")
    client = cases.Fake(dict(outcome="已修正", reason="核對完成", path="a.py", quote="a=4"))
    assert Pipeline(db, rid, client=client).execute() == "需處理"
    assert "a=1" in client.calls[0][0] and "a=4" in client.calls[0][0]
    submit_dispute(db, rid, keys["b.py"], DISMISS, "第二項已人工確認")
    assert Pipeline(db, rid, client=cases.Fake()).execute() == "單項複核完成"
    result = db.run(rid)["result"]
    assert result["scope"] == scope
    assert [r["action"] for r in result["rulings"]] == [FIX, DISMISS]
    assert "passed" not in result and not result["rounds"][-1]["ok"]
    with pytest.raises(Problem):
        accept(db, rid)


def test_manual_decision_uses_the_last_item_snapshot_after_commit(repo):
    from tracedesk.files import digest

    root, _, _ = repo
    db, rid, keys, scope = first_review_after_main_commit(repo, "a.py")
    key = keys["a.py"]
    submit_dispute(db, rid, key, FIX, "")
    client = cases.Fake(dict(outcome="仍有問題", reason="尚有疑慮", path="a.py", quote="a=4"))
    assert Pipeline(db, rid, client=client).execute() == "需處理"
    last = db.run(rid)["result"]["rulings"][-1]
    branches.put(root, "a.py", "a=5\n")
    with pytest.raises(StaleReview):
        submit_dispute(db, rid, key, SKIP, "")
    branches.put(root, "a.py", "a=4\n")
    submit_dispute(db, rid, key, SKIP, "")
    assert Pipeline(db, rid, client=cases.Fake()).execute() == "單項複核完成"
    result = db.run(rid)["result"]
    assert result["scope"] == scope and "passed" not in result
    manual = result["rulings"][-1]
    assert manual["decision_version"] == last["reviewed_version"]
    assert manual["hashes"]["a.py"] == digest("a=4\n")


@pytest.mark.parametrize("rewrite", [True, False])
def test_workspace_item_checks_same_branch_history_even_before_sync(repo, rewrite):
    root, db, pid = repo
    branches.put(root, "b.py", "b=3\n")
    rid = db.new_run(pid, REVIEW_ONLY, "")
    item = cases.finding() | dict(path="b.py", line=1)
    initial = cases.Fake(cases.review("BLOCK", [item]), cases.review())
    assert Pipeline(db, rid, client=initial).execute() == "需處理"
    key = next(iter(unresolved(db.run(rid)["result"]["rounds"][-1])))
    if rewrite:
        other = git(root, "commit-tree", "HEAD^{tree}", "-m", "new root").decode().strip()
        git(root, "update-ref", "refs/heads/main", other)
        with pytest.raises(Problem, match="主線"):
            submit_dispute(db, rid, key, SKIP, "")
        assert not db.run(rid)["result"].get("pending")
    else:
        branches.commit(root, "commit reviewed content")
        submit_dispute(db, rid, key, SKIP, "")
        assert Pipeline(db, rid, client=cases.Fake()).execute() == "單項複核完成"


@pytest.mark.parametrize("commit", [True, False])
def test_after_fix_can_remember_only_unchanged_local_file(repo, commit):
    root, db, pid = repo
    git(root, "switch", "-c", "topic")
    (root / "a.py").write_bytes(b"a=2\n")
    (root / "b.py").write_bytes(b"b=3\n")
    a, b = [cases.finding() | dict(path=path, line=1) for path in ("a.py", "b.py")]
    rid = db.new_run(pid, REVIEW_ONLY, "調整兩項")
    first = cases.Fake(cases.review("BLOCK", [a, b]), cases.review())
    assert Pipeline(db, rid, client=first).execute() == "需處理"
    left, right = list(unresolved(db.run(rid)["result"]["rounds"][-1]))
    (root / "a.py").write_bytes(b"a=4\n")
    if commit:
        git(root, "add", "a.py")
        git(root, "commit", "-m", "repair")
    submit_dispute(db, rid, left, FIX, "")
    fixed = cases.Fake(dict(outcome="已修正", reason="核對完成", path="a.py", quote="a=4"))
    assert Pipeline(db, rid, client=fixed).execute() == "需處理"
    submit_dispute(db, rid, right, REMEMBER, "")
    assert Pipeline(db, rid, client=cases.Fake()).execute() == "單項複核完成"
    assert remembered(db, pid) == [dict(branch="main", path="b.py", run=rid)]
    new, client = branches.task(db, pid)
    assert new["result"]["ignored_changes"] == ["b.py"]
    assert all("b=3" not in prompt and "a=4" in prompt for prompt, _ in client.calls)


@pytest.mark.parametrize("hidden", ["rule", "nested_repository"])
def test_hidden_parent_is_never_read_as_a_deleted_file(project, hidden):
    from tracedesk.rereview import prepare

    folder = project.root / "src" / "common" / "private_pkg"
    folder.mkdir(parents=True)
    name = "src/common/private_pkg/thing.py"
    (project.root / name).write_bytes(b"private_function = 123")
    project.db.decide_index(project.db.project(project.pid), {name}, set())
    rid = cases.rejected(project, cases.finding() | dict(path=name, line=1))
    if hidden == "rule":
        project.db.configure(project.pid, {}, patterns="src/*/private_pkg")
        assert not prepare(project.db.project(project.pid), project.db.run(rid))["prior_review"][
            "questions"
        ]
    else:
        (folder / ".git").mkdir()
    fake = cases.Fake(dict(outcome="已修正", reason="檔案已移除", path=name, quote=""))
    assert cases.respond(project, rid, FIX, fake, "") == "失敗"
    result = project.db.run(rid)["result"]
    assert "排除" in result["error"] and not fake.calls
    assert not result.get("rulings")
    assert (project.root / name).is_file()


def test_reference_specified_only_in_request_is_available_during_dispute(project):
    c = project
    rules = c.root / "rules.md"
    rules.write_bytes(b"discount policy: one more dollar")
    c.pid = c.db.add(c.root, "另一份基準", "v1", "", cases.capture(c.root))
    c.file.write_bytes(b"return price - 2")
    run = cases.task(
        c,
        REVIEW_ONLY,
        cases.Fake(cases.review("BLOCK", [cases.finding() | dict(line=1)]), cases.review()),
        "請依據 rules.md 調整",
    )
    client = cases.Fake(
        dict(outcome="確認誤判", reason="如規範", path="rules.md", quote="one more dollar")
    )
    assert cases.respond(c, run["id"], RECHECK, client, "規則有寫，請核對") == "待結案"
    assert "discount policy: one more dollar" in client.calls[0][0]


def test_resume_saved_decision_never_repeats_it_on_unrelated_edits(project):
    c = project
    other = c.root / "other.py"
    other.write_bytes(b"x = 1")
    c.db.decide_index(c.db.project(c.pid), {"other.py"}, set())
    rid = cases.rejected(c, cases.finding())
    other.write_bytes(b"x = 2")
    key = next(iter(unresolved(c.db.run(rid)["result"]["rounds"][0])))
    submit_dispute(c.db, rid, key, DISMISS, "核對過了")
    control = cases.Control()

    def stop_after_record(kind, payload):
        if kind == "checks":
            control.stop.set()

    assert (
        Pipeline(c.db, rid, control=control, emit=stop_after_record, client=cases.Fake()).execute()
        == "已停止"
    )
    assert c.db.run(rid)["result"]["pending"]["recorded"]
    assert Pipeline(c.db, rid, client=cases.Fake()).execute() == "單項複核完成"
    result = c.db.run(rid)["result"]
    assert not result.get("pending") and len(result["rulings"]) == 1
    assert "passed" not in result


def test_resuming_before_record_checks_again_after_the_pause(project):
    c = project
    rid = cases.rejected(c, cases.finding())
    key = next(iter(unresolved(c.db.run(rid)["result"]["rounds"][0])))
    submit_dispute(c.db, rid, key, RECHECK, "請再次核對")

    class Paused(cases.Control):
        def boundary(self):
            if self.pause.is_set():
                c.file.write_bytes(b"changed_during_pause")
                self.pause.clear()
            super().boundary()

    control = Paused()

    def after_answer():
        control.pause.set()
        return cases.judgment()

    fake = cases.Fake(after_answer)
    assert Pipeline(c.db, rid, control=control, client=fake).execute() == "失敗"
    result = c.db.run(rid)["result"]
    assert not result.get("rulings") and "過期" in result["error"]


def test_index_changed_during_fix_cannot_close_or_read_the_next_item(project):
    c = project
    rid, _ = review_pair(c)
    keys = list(unresolved(c.db.run(rid)["result"]["rounds"][0]))
    submit_dispute(c.db, rid, keys, FIX, {key: "" for key in keys})

    def extend_during_review():
        # Rule changes already have a separate guard while a job is running.
        with pytest.raises(Problem, match="執行中"):
            c.db.configure(c.pid, {}, patterns="/delivery.py")
        (c.root / "added.py").write_bytes(b"more_scope=1")
        c.db.decide_index(c.db.project(c.pid), {"added.py"}, set())
        return dict(outcome="已修正", reason="已改", path="main.py", quote="return price - 3")

    client = cases.Fake(extend_during_review)
    assert Pipeline(c.db, rid, client=client).execute() == "失敗"
    r = c.db.run(rid)["result"]
    assert not r.get("rulings") and "檔案索引" in r["error"]
    assert len(client.calls) == 1 and "fee = 5" not in client.calls[0][0]

"""Real Git fixtures. No network, user data, API calls, or subscription use."""

import pytest

from tracedesk.baseline import branches, current_base, default_branch, head, remote_status, sync
from tracedesk.engine import LEARN, LOCAL, RANGE, REVIEW_ONLY, Pipeline, accept
from tracedesk.files import Problem, capture, digest, git, resolve_ref
from tracedesk.knowledge import MEMORY, REVIEW, units
from tracedesk.reports import report
from tracedesk.store import Store, dump


def put(root, name, text):
    f = root / name
    f.parent.mkdir(exist_ok=True, parents=True)
    f.write_bytes(text.encode())
    return f


def make(root):
    root.mkdir()
    git(root, "init", "-b", "main")
    for k, v in {
        "user.name": "TraceDesk Tests",
        "user.email": "test@example.invalid",
        "commit.gpgsign": "false",
        "core.autocrlf": "false",
        "core.hooksPath": str(root.parent / "none"),
    }.items():
        git(root, "config", k, v)
    return root


def commit(root, title):
    git(root, "add", "-A")
    git(root, "commit", "-m", title)
    return resolve_ref(root, "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = make(tmp_path / "資料 夾")
    put(root, "a.py", "a=1\n")
    put(root, "b.py", "b=2\n")
    put(root, "gone.py", "print(3)\n")
    put(root, ".gitignore", "ignore/\n")
    commit(root, "首個版本")
    git(root, "tag", "v1.0")
    db = Store(tmp_path / "db")
    pid = db.add(
        root, root.name, "main", "", capture(root, "main"), {"auto_memory": False, "remote": False}
    )
    return root, db, pid


class Pass:
    def __init__(self):
        self.calls = []

    def ask(self, prompt, schema, *args):
        self.calls.append((prompt, schema))
        if schema == MEMORY:
            return {"cards": []}, {}
        assert schema == REVIEW
        return {
            "summary": "檢查完成",
            "verdict": "PASS",
            "findings": [],
            "reader": dict(goal="", change="", effects=[], clarification="", concern=""),
        }, {}


def task(db, pid, mode=REVIEW_ONLY, **kwargs):
    client = Pass()
    rid = db.new_run(pid, mode, "核對本次修改", kwargs)
    Pipeline(db, rid, client=client).execute()
    return db.run(rid), client


def disk(root):
    return {
        f: f.read_bytes()
        for f in root.rglob("*")
        if f.is_file()
        and (
            ".git" not in f.relative_to(root).parts
            or f.name in ("HEAD", "index", "main", "feature")
        )
    }


def test_workspace_tracks_all_layers_without_checkout(repo):
    root, db, pid = repo
    git(root, "switch", "-c", "feature")
    put(root, "a.py", "a=999\n")
    commit(root, "feature change")
    put(root, "b.py", "b=200\n")
    git(root, "add", "b.py")
    put(root, "b.py", "b=201\n")
    (root / "gone.py").unlink()
    put(root, "new.py", "pass\n")
    put(root, "ignore/omitted.py", "ignored\n")
    before = disk(root)
    assert default_branch(root, branches(root)) == "main"
    data = sync(db, pid)
    assert data["head"] == "feature" and data["ref"] == "main"
    assert "首個版本" in data["title"] and "v1.0" in data["title"]
    assert data["oid"] not in data["title"]
    run, client = task(db, pid)
    assert run["state"] == "待結案", run
    assert run["result"]["changes"] == ["a.py", "b.py", "gone.py", "new.py"]
    assert all("b=201" in p and "a=999" in p and "ignored" not in p for p, _ in client.calls)
    assert "工作分支  feature" in report(db, run["id"])
    accept(db, run["id"])
    assert db.project(pid)["current"] == run["parent"]
    local, _ = task(db, pid, LOCAL)
    assert local["result"]["changes"] == run["result"]["changes"]
    sync(db, pid, "feature")
    assert db.project(pid)["ref"] == "feature"
    assert task(db, pid, LOCAL)[0]["result"]["changes"] == ["b.py", "gone.py", "new.py"]
    assert "main" in report(db, run["id"])
    assert disk(root) == before
    assert head(root)[0] == "feature"


def test_update_uses_new_base_while_preserving_unreviewed_range(repo):
    root, db, pid = repo
    first = sync(db, pid)
    put(root, "a.py", "a=7\n")
    commit(root, "first update")
    second = sync(db, pid)
    assert second["pending"]["start"] == first["oid"]
    put(root, "b.py", "b=42\n")
    latest = commit(root, "second update")
    data = sync(db, pid)
    assert data["pending"]["start"] == first["oid"] and data["pending"]["end"] == latest
    current, client = task(db, pid)
    assert current["state"] == "無差異" and not client.calls
    put(root, "untracked.py", "never_in_range=True\n")
    partial, _ = task(db, pid, RANGE, interval=["v1.0", "main~1"])
    assert partial["state"] == "待結案" and partial["result"]["changes"] == ["a.py"]
    accept(db, partial["id"])
    assert sync(db, pid)["pending"] == data["pending"]
    full, client = task(db, pid, RANGE, interval=[data["pending"]["old"], data["pending"]["new"]])
    assert full["state"] == "待結案"
    assert full["result"]["changes"] == ["a.py", "b.py"]
    assert all("never_in_range" not in p for p, _ in client.calls)
    accept(db, full["id"])
    assert not sync(db, pid)["pending"] and db.project(pid)["current"] == data["vid"]
    assert "首個版本" in report(db, full["id"])
    assert "second update" in report(db, full["id"])


def test_legacy_workspace_does_not_replace_baseline_or_erase_history(repo):
    root, db, pid = repo
    base = db.project(pid)["base"]
    before = db.snapshot(base)
    old_cards = [
        dict(
            path=p, hash=digest(s), quote=s.strip(), line=1, title=p, detail="可用", category="測試"
        )
        for p, s in before.files.items()
    ]
    db.remember(base, old_cards, [u[-1] for u in units(before)])
    put(root, "a.py", "a=300\n")
    old = db.save(pid, capture(root))
    old_rid = db.new_run(pid, "審查變更", "舊任務")
    db.update(old_rid, state="已驗收", target=old)
    db.execute(
        "UPDATE projects SET current=?,settings=? WHERE id=?",
        old,
        dump({"rules": "保留", "pins": []}),
        pid,
    )
    assert db.project(pid)["settings"]["auto_memory"]
    assert sync(db, pid)["vid"] == base
    assert db.run(old_rid)["state"] == "已驗收"
    assert db.snapshot(old).files["a.py"] == "a=300\n"
    (root / "gone.py").unlink()
    commit(root, "只修改 a 並移除一檔")
    new = sync(db, pid)
    assert db.project(pid)["settings"]["rules"] == "保留"
    assert set(c["path"] for c in db.cards(new["vid"])) == {"b.py", ".gitignore"}
    assert len(db.cards(base)) == 4 and len(db.done(new["vid"])) == 2
    assert db.claim_memory(db.project(pid))
    assert not db.claim_memory(db.project(pid))
    run, client = task(db, pid, LEARN)
    assert run["state"] == "完成" and len(client.calls) == 1
    assert "a=300" in client.calls[0][0] and "b=2\n" not in client.calls[0][0]
    assert db.done(new["vid"]) != db.done(base)


def test_upstream_only_and_both_changes_are_not_attributed_to_developer(repo):
    root, db, pid = repo
    git(root, "branch", "feature")
    put(root, "b.py", "b=3\n")
    put(root, "a.py", "a=3\n")
    commit(root, "main update")
    git(root, "switch", "feature")
    put(root, "a.py", "a=11\n")
    put(root, "new.py", "n=44\n")
    run, client = task(db, pid)
    scope = run["result"]["scope"]
    assert scope["upstream"] == ["b.py"] and scope["both"] == ["a.py"]
    assert all("僅基準分支變更" in p and "兩邊都改過" in p for p, _ in client.calls)
    assert "僅基準分支變更" in report(db, run["id"])
    assert run["result"]["changes"] == ["a.py", "b.py", "new.py"]


def test_accept_rejects_new_tip_or_another_branch_even_if_same_tree(repo):
    root, db, pid = repo
    put(root, "x.py", "data")
    run, _ = task(db, pid)
    git(root, "switch", "-c", "feature")
    with pytest.raises(Problem, match="工作分支"):
        accept(db, run["id"])
    git(root, "switch", "main")
    git(root, "commit", "--allow-empty", "-m", "new label")
    with pytest.raises(Problem, match="基準分支"):
        accept(db, run["id"])


def test_deleted_baseline_never_falls_back_silently(repo):
    root, db, pid = repo
    sync(db, pid)
    git(root, "switch", "-c", "feature")
    git(root, "branch", "-d", "main")
    with pytest.raises(Problem, match="找不到"):
        sync(db, pid)
    with pytest.raises(Problem):
        current_base(db, db.project(pid))
    assert task(db, pid, LOCAL)[0]["state"] == "失敗"
    assert sync(db, pid, "feature")["ref"] == "feature"


def test_tag_with_same_name_and_detached_head(repo):
    root, db, pid = repo
    git(root, "tag", "main")
    put(root, "a.py", "hi")
    newest = commit(root, "branch only")
    git(root, "switch", "--detach", "v1.0")
    assert head(root)[0] == "分離 HEAD"
    assert sync(db, pid)["oid"] == newest
    assert task(db, pid, LOCAL)[0]["result"]["changes"] == ["a.py"]


def test_remote_probe_does_not_fetch_or_mislabel_ahead(repo, tmp_path):
    root, db, pid = repo
    local = resolve_ref(root, "main")
    origin = tmp_path / "mirror"
    git(tmp_path, "clone", "--bare", str(root), str(origin))
    git(root, "remote", "add", "origin", str(origin))
    assert remote_status(root, "main", local) == "與遠端一致"
    put(root, "a.py", "a=2\n")
    newer = commit(root, "local only")
    assert remote_status(root, "main", newer) == "本機領先"
    git(root, "push", "origin", "main")
    assert remote_status(root, "main", local) == "遠端較新"
    peer = tmp_path / "peer"
    git(tmp_path, "clone", str(origin), str(peer))
    put(peer, "c.py", "c=7\n")
    git(peer, "add", "c.py")
    git(
        peer,
        "-c",
        "user.name=tests",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "remote only",
    )
    git(peer, "push", "origin", "main")
    before = disk(root)
    assert remote_status(root, "main", newer) == "遠端有不同提交"
    assert resolve_ref(root, "refs/remotes/origin/main") == newer
    assert disk(root) == before
    git(root, "remote", "set-url", "origin", str(tmp_path / "missing"))
    assert "離線快取" in remote_status(root, "main", newer)
    git(root, "remote", "set-url", "origin", "ext::tracedesk-test")
    assert "略過" in remote_status(root, "main", newer)


def test_memory_updates_only_changed_text_even_with_old_coverage_gaps(repo):
    root, db, pid = repo
    before = sync(db, pid)
    assert db.claim_memory(db.project(pid)) == -1
    put(root, "b.py", "deliberate_new_value = 4007\n")
    commit(root, "單檔更新")
    sync(db, pid)
    previous = db.claim_memory(db.project(pid))
    assert previous == before["vid"]
    run, client = task(db, pid, LEARN, incremental=previous)
    assert run["state"] == "完成"
    assert len(client.calls) == 1 and "deliberate_new_value" in client.calls[0][0]
    assert "a=1\n" not in client.calls[0][0]
    assert run["result"]["remaining"] == 1


def test_empty_commit_range_needs_manual_acknowledgement(repo):
    root, db, pid = repo
    first = sync(db, pid)
    git(root, "commit", "--allow-empty", "-m", "release label")
    new = sync(db, pid)
    assert new["pending"]
    r, client = task(db, pid, LOCAL, interval=[first["vid"], new["vid"]])
    assert r["state"] == "無差異" and not client.calls
    assert sync(db, pid)["pending"]
    db.acknowledge(r["id"])
    assert db.run(r["id"])["state"] == "已核對"
    assert not sync(db, pid)["pending"]
    with pytest.raises(Problem):
        db.acknowledge(r["id"])


def test_git_branch_stays_attached_when_ui_selection_changes(repo):
    root, db, pid = repo
    sync(db, pid)
    git(root, "branch", "release/v1")
    original = head(root)
    for ref in ("release/v1", "main"):
        status = sync(db, pid, ref)
        assert head(root) == original
        assert status["ref"] == ref and db.project(pid)["ref"] == ref


def test_forget_removes_branch_and_queue_rows(repo):
    root, db, pid = repo
    sync(db, pid)
    db.forget(pid)
    assert not db.projects()
    assert not db.all("SELECT * FROM branches")

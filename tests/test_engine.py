import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tracedesk.bridge import Codex, Control, clean_env, run_process
from tracedesk.disputes import DISMISS, RECHECK, RISK, VERDICT, recalled, unresolved
from tracedesk.engine import (
    LEARN,
    LOCAL,
    RANGE,
    RESOLVE,
    REVIEW_ONLY,
    Pipeline,
    Problem,
    accept,
    relevant_settings,
    stages,
    submit_dispute,
)
from tracedesk.files import Stopped, capture
from tracedesk.knowledge import REVIEW
from tracedesk.reports import report
from tracedesk.single_review import FIX_RESULT
from tracedesk.store import Store


@pytest.fixture
def ctx(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "AGENTS.md").write_text("沿用既有方法", encoding="utf8")
    (root / "main.py").write_text("def discount(price):\n    return price - 1\n", encoding="utf8")
    db = Store(tmp_path / "storage")
    pid = db.add(root, "優惠", "v1", "", capture(root))
    return SimpleNamespace(
        db=db, root=root, pid=pid, file=root / "main.py", base=db.project(pid)["base"]
    )


def card(q="return price - 2"):
    return dict(
        category="業務邏輯", title="優惠邏輯", detail="折抵固定金額", path="main.py", quote=q
    )


def review(verdict="PASS", findings=None):
    return dict(
        summary="本關私有說明",
        verdict=verdict,
        reader=dict(goal="", change="", effects=[], clarification="", concern=""),
        findings=findings or [],
    )


def finding():
    return dict(
        level="阻擋",
        before="",
        after="",
        question="",
        path="main.py",
        line=2,
        issue="不符",
        action="確認折扣金額",
        evidence="折扣錯誤",
        fix="改成 3",
    )


def ruling_reply(*, outcome, reason, path, quote, counterexample=None):
    if outcome in ("原判成立", "仍有問題"):
        basis = "原條件重現"
        if counterexample is None and quote:
            counterexample = f"{path} 執行「{quote}」時，{reason}。"
    elif outcome in ("確認誤判", "已修正", "已釐清"):
        basis = "原問題已排除"
    else:
        basis = "尚未釐清"
    return dict(
        outcome=outcome,
        reason=reason,
        path=path,
        quote=quote,
        basis=basis,
        counterexample=counterexample or "",
        requirement="",
        observations=[],
    )


class Fake:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def ask(self, prompt, schema, opts, control, log):
        self.calls.append((prompt, schema))
        if not self.responses:
            raise AssertionError("unexpected prompt")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        if callable(value):
            value = value()
        # Expand only legacy rulings. Explicit model responses must reach validation unchanged.
        if (
            schema in (VERDICT, FIX_RESULT)
            and isinstance(value, dict)
            and value.keys() == {"outcome", "reason", "path", "quote"}
        ):
            value = ruling_reply(**value)
        return value, {"input_tokens": 400, "output_tokens": 100}


def task(c, mode, fake, request="調整折扣至 2 元", rid=None, control=None):
    rid = rid or c.db.new_run(c.pid, mode, request)
    pipe = Pipeline(c.db, rid, client=fake, control=control)
    state = pipe.execute()
    run = c.db.run(rid)
    assert run["state"] == state
    return run


def test_no_ai_for_local(ctx):
    ctx.file.write_text("a = 2")
    f = Fake()
    run = task(ctx, LOCAL, f)
    assert run["state"] == "完成" and not f.calls
    assert run["result"]["changes"] == ["main.py"]
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_no_charge_when_no_changes(ctx):
    f = Fake()
    assert task(ctx, REVIEW_ONLY, f)["state"] == "無差異"
    assert not f.calls


def test_independent_order_and_no_self_approval(ctx):
    c = ctx
    c.db.configure(c.pid, {"rules": "只調折扣"})
    ctx.file.write_bytes(b"def discount(price):\r\n    return price - 2\r\n")
    content = ctx.file.read_bytes()
    f = Fake(review(), review())
    run = task(c, REVIEW_ONLY, f)
    assert run["state"] == "待結案"
    assert [schema for _, schema in f.calls] == [REVIEW, REVIEW]
    assert "只審查業務邏輯" in f.calls[0][0]
    assert "只審查既有寫法" in f.calls[1][0]
    assert "本關私有說明" not in f.calls[1][0]
    assert all("沿用既有方法" in p and "只調折扣" in p for p, _ in f.calls)
    assert c.db.project(c.pid)["current"] == c.base
    assert "候選修改" not in report(c.db, run["id"])
    accept(c.db, run["id"])
    assert c.db.run(run["id"])["state"] == "已結案"
    assert c.file.read_bytes() == content and not (c.db.folder / "backups").exists()
    assert c.db.project(c.pid)["current"] == c.base
    assert not c.db.cards(c.base) and not c.db.cards(run["target"])
    assert c.db.snapshot(c.base).files["main.py"].endswith("price - 1\n")
    with pytest.raises(Problem):
        accept(c.db, run["id"])


def test_reviewer_blocks_approval_even_if_other_passed(ctx):
    ctx.file.write_text("new")
    f = Fake(review("BLOCK"), review())
    run = task(ctx, REVIEW_ONLY, f)
    assert run["state"] == "需處理"
    assert len(f.calls) == 2
    with pytest.raises(Problem):
        accept(ctx.db, run["id"])


@pytest.mark.parametrize(
    "review_data,state",
    [
        (review("PASS", [finding()]), "需處理"),
        (review("UNCERTAIN"), "待確認"),
        (review("PASS", [finding() | {"level": "建議", "path": "fake"}]), "待確認"),
    ],
)
def test_contradictory_findings_cannot_pass(ctx, review_data, state):
    ctx.file.write_text("new")
    run = task(ctx, REVIEW_ONLY, Fake(review_data, review()))
    assert run["state"] == state
    with pytest.raises(Problem):
        accept(ctx.db, run["id"])


def test_reviews_ignore_saved_commands(ctx):
    cfg = ctx.db.project(ctx.pid)["settings"]
    assert "tests" not in cfg and "handoff_tests" not in cfg
    for mode in (REVIEW_ONLY, RANGE, RESOLVE):
        assert "執行測試" not in stages(mode)
    ctx.db.configure(ctx.pid, {"tests": "nonexistent-command", "handoff_tests": True})
    assert relevant_settings(cfg) == relevant_settings(ctx.db.project(ctx.pid)["settings"])
    ctx.file.write_text("new")
    run = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    assert run["state"] == "待結案"
    rd = run["result"]["rounds"][0]
    assert rd["review_complete"] and "test" not in rd
    assert "執行測試" not in report(ctx.db, run["id"])
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


@pytest.mark.parametrize("old_mode", ["實作需求", "修正問題", "提交審查"])
def test_legacy_write_and_watch_modes_are_disabled(ctx, old_mode):
    before = ctx.file.read_bytes()
    f = Fake()
    assert task(ctx, old_mode, f)["state"] == "失敗"
    assert not f.calls and ctx.file.read_bytes() == before


def test_reviewer_cannot_propose_edits(ctx):
    ctx.file.write_text("untrusted")
    evasion = review() | {"edits": [{"action": "create", "path": "extra.py"}]}
    run = task(ctx, REVIEW_ONLY, Fake(evasion))
    assert run["state"] == "失敗"
    assert not (ctx.root / "extra.py").exists()


def test_stale_working_tree_before_conclusion(ctx):
    ctx.file.write_text("first edit")
    r = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    ctx.file.write_text("someone edited")
    with pytest.raises(Problem, match="工作目錄"):
        accept(ctx.db, r["id"])
    assert ctx.file.read_text() == "someone edited"
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_rule_change_forces_new_review(ctx):
    ctx.file.write_text("new")
    r = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    assert r["state"] == "待結案"
    ctx.db.configure(ctx.pid, {"rules": "新規定"})
    with pytest.raises(Problem, match="規範"):
        accept(ctx.db, r["id"])


def test_legacy_auto_accept_option_cannot_advance_baseline(ctx):
    ctx.db.configure(ctx.pid, {"tests": 'python -c "print(123)"', "autoaccept": True})
    ctx.file.write_text("new")
    r = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    assert r["state"] == "待結案" and ctx.db.project(ctx.pid)["current"] == ctx.base
    ctx.file.write_text("next")
    assert task(ctx, REVIEW_ONLY, Fake(review(), review()), "")["state"] == "待結案"


def test_incomplete_memory_retries_only_missing_work(ctx):
    c = ctx
    c.file.write_text("a" * 50000)
    c.pid = c.db.add(c.root, "larger", "new", "", capture(c.root), {"batch": 1})
    run = task(c, LEARN, Fake({"cards": []}))
    assert run["state"] == "完成" and run["result"]["remaining"] > 0
    assert run["result"]["remaining_files"] > 0
    f = Fake(*[{"cards": []} for _ in range(4)])
    c.db.configure(c.pid, {"batch": 6})
    r = task(c, LEARN, f)
    assert r["result"]["remaining"] == 0
    assert len(f.calls) == run["result"]["remaining"]
    assert task(c, LEARN, Fake())["state"] == "完成"


def test_stale_memory_dropped_and_current_rules_preserved(ctx):
    c = ctx
    c.db.configure(c.pid, {"rules": "禁止例外"})
    task(c, LEARN, Fake({"cards": [card("return price - 1")]}))
    assert len(c.db.cards(c.base)) == 1
    c.file.write_text("x=8\n")
    client = Fake(review(), review())
    run = task(c, REVIEW_ONLY, client)
    assert len(client.calls) == 2 and all(
        "引文 return price - 1" in prompt for prompt, *_ in client.calls
    )
    accept(c.db, run["id"])
    assert c.db.cards(run["target"]) == []
    assert c.db.cards(c.base)[0]["quote"] == "return price - 1"
    assert c.db.project(c.pid)["settings"]["rules"] == "禁止例外"
    assert c.db.history(c.pid)[0]["reason"] == run["request"]


def test_retry_uses_successful_stages(ctx):
    ctx.file.write_text("changed")
    run = task(ctx, REVIEW_ONLY, Fake(review(), Problem("網路錯誤")))
    assert run["state"] == "失敗"
    f = Fake(review(), {"cards": []})
    r = task(ctx, REVIEW_ONLY, f, rid=run["id"])
    assert r["state"] == "待結案" and len(f.calls) == 1
    assert r["result"]["calls"] == 2


def test_cancel_is_not_pass(ctx):
    control = Control()
    control.stop.set()
    run = task(ctx, REVIEW_ONLY, Fake(), control=control)
    assert run["state"] == "已停止"


def test_size_limit_does_not_claim_pass(ctx):
    ctx.db.configure(ctx.pid, {"batch": 1})
    ctx.file.write_text("a\n" * 25000)
    r = task(ctx, REVIEW_ONLY, Fake())
    assert r["state"] == "失敗" and "超過" in r["result"]["error"]


def test_shared_blob_is_retained_when_forgetting(ctx):
    c = ctx
    second = c.db.add(c.root, "two", "start", "", capture(c.root))
    c.db.forget(c.pid)
    with pytest.raises(Problem):
        c.db.project(c.pid)
    assert c.db.snapshot(c.db.project(second)["base"]).files == capture(c.root).files
    c.db.forget(second)
    assert not c.db.all("SELECT * FROM blobs")


def test_secret_environment_scrubbed(monkeypatch):
    for key in [
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "OPENAI_BASE_URL",
        "CODEX_THREAD_ID",
        "MY_ACCESS_TOKEN",
        "GIT_DIR",
    ]:
        monkeypatch.setenv(key, "sensitive")
    assert "sensitive" not in clean_env().values()


@pytest.mark.parametrize(
    "result",
    [
        b"Not logged in",
        b"Logged in using an API key",
        b"Logged in using ChatGPT\nAPI key",
        b"Unknown status",
    ],
)
def test_fail_closed_login(monkeypatch, result):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=result, stderr=b"", returncode=0)
    )
    with pytest.raises(Problem, match="ChatGPT"):
        Codex("fake").status()


def test_flags_and_structured_response(monkeypatch):
    import tracedesk.bridge as b
    from tracedesk.store import DEFAULTS

    monkeypatch.setattr(Codex, "status", lambda self: "ok")

    def fake(args, cwd, data, control, timeout, on_line):
        assert "--ephemeral" in args and "--ignore-user-config" in args and "resume" not in args
        assert "read-only" in args and 'forced_login_method="chatgpt"' in args
        assert "memories" in args and "shell_tool" in args
        assert data.decode() == "test"
        Path(args[args.index("-o") + 1]).write_text(json.dumps(review()))
        on_line(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2}}))
        return 0, ""

    monkeypatch.setattr(b, "run_process", fake)
    ans, usage = Codex("fake").ask("test", REVIEW, DEFAULTS, Control(), print)
    assert ans["verdict"] == "PASS" and usage["input_tokens"] == 2


def test_cancel_and_timeout_child_process(tmp_path):
    ctl = Control()
    timer = threading.Timer(0.25, ctl.stop.set)
    timer.start()
    with pytest.raises(Stopped):
        run_process(
            [sys.executable, "-c", "import time;time.sleep(30)"], tmp_path, b"", ctl, 6, print
        )
    timer.join()
    with pytest.raises(Problem, match="逾時"):
        run_process(
            [sys.executable, "-c", "import time;time.sleep(30)"],
            tmp_path,
            b"",
            Control(),
            0.3,
            print,
        )


def test_modified_guide_is_visible_and_never_autoaccepted(ctx):
    ctx.db.configure(ctx.pid, {"tests": 'python -c "print(123)"', "autoaccept": True})
    (ctx.root / "AGENTS.md").write_text("新版規則", encoding="utf8")
    f = Fake(review(), review())
    r = task(ctx, REVIEW_ONLY, f)
    assert r["state"] == "待結案"
    assert r["result"]["rule_changes"] == ["AGENTS.md"]
    for prompt, _ in f.calls[:2]:
        assert "沿用既有方法" in prompt and "新版規則" in prompt and "本次待審查版本" in prompt


def test_nested_local_guide_supplied_to_all_roles(ctx):
    folder = ctx.root / "nested"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("請沿用 nested 模組", encoding="utf8")
    (folder / "file.py").write_text("x=1", encoding="utf8")
    ctx.db.decide_index(ctx.db.project(ctx.pid), {"nested/AGENTS.md", "nested/file.py"}, set())
    f = Fake(review(), review())
    r = task(ctx, REVIEW_ONLY, f)
    assert r["state"] == "待結案"
    assert all("請沿用 nested 模組" in prompt for prompt, _ in f.calls[:3])


def test_large_rules_stop_without_truncation(ctx):
    (ctx.root / "AGENTS.md").write_text("重要規範" * 10000, encoding="utf8")
    f = Fake()
    r = task(ctx, REVIEW_ONLY, f)
    assert r["state"] == "失敗" and "規範超過" in r["result"]["error"]
    assert not f.calls


def test_retry_does_not_replay_invalid_review(ctx):
    ctx.file.write_text("new")
    bad = task(ctx, REVIEW_ONLY, Fake(review() | dict(summary="")))
    assert bad["state"] == "失敗"
    second = Fake(review(), review())
    assert task(ctx, REVIEW_ONLY, second, rid=bad["id"])["state"] == "待結案"
    assert len(second.calls) == 2


def test_reject_invalid_review_schema(ctx):
    ctx.file.write_text("new")
    run = task(ctx, REVIEW_ONLY, Fake({"verdict": "PASS", "summary": "Missing list"}))
    assert run["state"] == "失敗"
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def rejected(c, *findings):
    c.file.write_text("def discount(price):\n    return price - 2\n", encoding="utf8")
    fake = Fake(review(), review("BLOCK", list(findings)))
    r = task(c, REVIEW_ONLY, fake)
    assert r["state"] == "需處理"
    return r["id"]


def respond(c, rid, action, fake, note="折扣優惠有調整", idx=0):
    rd = c.db.run(rid)["result"]["rounds"][-1]
    key = list(unresolved(rd))[idx]
    submit_dispute(c.db, rid, key, action, note)
    return Pipeline(c.db, rid, client=fake).execute()


def judgment(outcome="確認誤判"):
    if outcome == "原判成立":
        return ruling_reply(
            outcome=outcome,
            reason="實際只折抵兩元，未達三元。",
            path="main.py",
            quote="return price - 2",
            counterexample="原價 100 元時收取 98 元，應收 97 元。",
        )
    return dict(outcome=outcome, reason="確認候選折扣", path="main.py", quote="return price - 2")


def test_single_review_preserves_twelve_other_findings(ctx, monkeypatch):
    from tracedesk.disputes import FIX

    (ctx.root / "other.py").write_text("unrelated_private_code")
    ctx.db.decide_index(ctx.db.project(ctx.pid), {"other.py"}, set())
    rid = rejected(ctx, *(finding() | {"issue": f"problem_{i:02d}"} for i in range(13)))
    old = ctx.db.run(rid)
    original = old["result"]["rounds"][-1]
    keys = list(unresolved(original))
    opened = set()
    real_open = Path.open

    def monitor(path, *args, **kwargs):
        if path.is_relative_to(ctx.root):
            opened.add(path.name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor)

    def fail_review(*args, **kwargs):
        pytest.fail("unexpected full review")

    monkeypatch.setattr("tracedesk.engine.diff_chunks", fail_review)
    for idx, version in [(5, 3), (8, 4)]:
        ctx.file.write_text(f"return price - {version}")
        fake = Fake(
            dict(
                outcome="已修正", reason="已核對", path="main.py", quote=f"return price - {version}"
            )
        )
        assert respond(ctx, rid, FIX, fake, "", idx) == "需處理"
        assert len(fake.calls) == 1
        prompt, schema = fake.calls[0]
        assert schema == FIX_RESULT
        key = keys.pop(idx)
        assert unresolved(original)[key][1]["issue"] in prompt
        assert "problem_00" not in prompt and "unrelated_private_code" not in prompt
        assert f"return price - {version}" in prompt
        assert "return price - 2" in prompt
        current = ctx.db.run(rid)
        assert current["target"] == old["target"]
        rd = current["result"]["rounds"][-1]
        assert list(unresolved(rd)) == keys
        assert rd["checks"][-1]["findings"] == original["checks"][-1]["findings"]
        assert "other.py" not in opened
        assert len(ctx.db.runs(ctx.pid)) == 1
    assert len(keys) == 11
    assert "單項複核" in report(ctx.db, rid)


def test_single_review_checks_evidence_and_never_grants_full_pass(ctx):
    from tracedesk.disputes import FIX

    rid = rejected(ctx, finding())
    ctx.file.write_text("return price - 3")
    answer = dict(outcome="已修正", reason="有修正", path="main.py", quote="no such text")
    assert respond(ctx, rid, FIX, Fake(answer), "") == "待確認"
    assert ctx.db.run(rid)["result"]["rulings"][-1]["outcome"] == "證據不足"
    assert (
        respond(ctx, rid, FIX, Fake(answer | {"quote": "return price - 3"}), "") == "單項複核完成"
    )
    with pytest.raises(Problem):
        accept(ctx.db, rid)


def test_single_review_rejects_edits_during_call_and_can_retry(ctx):
    from tracedesk.disputes import FIX

    rid = rejected(ctx, finding())
    ctx.file.write_text("return price - 3")

    class Late:
        def ask(self, *args):
            ctx.file.write_text("return price - 4")
            return ruling_reply(
                outcome="已修正", reason="有修正", path="main.py", quote="return price - 3"
            ), {}

    assert respond(ctx, rid, FIX, Late(), "") == "失敗"
    assert "複核期間" in ctx.db.run(rid)["result"]["error"]
    assert len(unresolved(ctx.db.run(rid)["result"]["rounds"][-1])) == 1
    fake = Fake(
        ruling_reply(
            outcome="仍有問題",
            reason="未按原需求",
            path="main.py",
            quote="return price - 4",
            counterexample="原價 100 元時收取 96 元，應收 97 元。",
        )
    )
    assert Pipeline(ctx.db, rid, client=fake).execute() == "需處理"
    assert len(fake.calls) == 1 and "return price - 4" in fake.calls[0][0]


@pytest.mark.parametrize("legacy", [True, False])
def test_batch_review_uses_java_implementations_not_mime_type(ctx, legacy):
    from tracedesk.disputes import FIX

    root = ctx.root
    (root / "application.yml").write_bytes(b"do_not_select: 1")
    (root / "unrelated.java").write_bytes(b"class Unrelated {}")
    (root / "Controller.java").write_bytes(b"class Controller {}")
    (root / "Service.java").write_bytes(b"class Service {}")
    helper = 'public String encodeFormParameters() { return "used helper"; }'
    (root / "Utils.java").write_text("class Utils {\n" + "// padding\n" * 3200 + helper + "\n}")
    ctx.pid = ctx.db.add(root, "test", "main", "", capture(root))
    (root / "Controller.java").write_text("class Controller { String input; }")
    (root / "Service.java").write_text(
        "class Service {\npublic String buildSingleOrderData() { return encodeFormParameters(); }\n"
        "public void loadMemberData() { doLookup(); }\n}"
    )
    (root / "Unapproved.java").write_bytes(b"class Unapproved { public void loadMemberData() {} }")
    summary = "請核對buildSingleOrderData及encodeFormParameters的實作"
    first = task(ctx, REVIEW_ONLY, Fake(review(), review("UNCERTAIN") | {"summary": summary}))
    rid = first["id"]
    r = first["result"]
    rd = r["rounds"][-1]
    key = next(iter(unresolved(rd)))
    assert set(rd["checks"][-1]["paths"]) == {"Controller.java", "Service.java"}
    if legacy:
        for check in rd["checks"]:
            del check["paths"]
        ctx.db.update(rid, result=r)
    bad = dict(outcome="證據不足", reason="舊裁決只看到 application.yml", path="", quote="")
    assert respond(ctx, rid, FIX, Fake(bad), "編碼為 application/x-www-form-urlencoded") == "待確認"
    fake = Fake(dict(outcome="已釐清", reason="已沿用", path="Utils.java", quote=helper))
    assert respond(ctx, rid, FIX, fake, "") == "單項複核完成"
    assert len(fake.calls) == 1 and fake.calls[0][1] == FIX_RESULT
    live = fake.calls[0][0].split("最新工作區原文\n")[-1]
    assert helper in live and "doLookup();" in live and "Controller.java" in live
    assert "do_not_select" not in live and "Unapproved" not in live
    rule = ctx.db.run(rid)["result"]["rulings"][-1]
    assert rule["key"] == key
    assert set(ctx.db.manifest(rule["reviewed_version"])["files"]) == {
        "Controller.java",
        "Service.java",
        "Utils.java",
        "AGENTS.md",
    }


def test_rereview_uses_current_code_and_carries_counterevidence(ctx):
    from tracedesk.brief import business_report
    from tracedesk.rereview import prepare

    rid = rejected(ctx, finding())
    assert respond(ctx, rid, RECHECK, Fake(judgment("原判成立")), "原反證") == "需處理"
    old = ctx.db.run(rid)
    key = next(iter(unresolved(old["result"]["rounds"][-1])))
    ctx.file.write_text("def discount(price):\n    return price - 3\n")
    with pytest.raises(Problem, match="過期"):
        submit_dispute(ctx.db, rid, key, RECHECK, "最新反證")
    initial = prepare(ctx.db.project(ctx.pid), old, (key, RECHECK, "最新反證"))
    new = ctx.db.new_run(ctx.pid, REVIEW_ONLY, old["request"], initial)
    fake = Fake(review(), review() | {"summary": "原本的折扣問題已修正。"})
    assert Pipeline(ctx.db, new, client=fake).execute() == "待結案"
    assert len(fake.calls) == 2 and all(schema == REVIEW for _, schema in fake.calls)
    prompt = fake.calls[-1][0]
    assert all(
        s in prompt for s in ("原反證", "最新反證", "不符", "return price - 3", old["request"])
    )
    assert "return price - 2" not in prompt
    assert "原本的折扣問題已修正" in business_report(ctx.db, new).text()
    assert "最新反證" in report(ctx.db, new)
    assert ctx.db.run(new)["parent"] == old["parent"]
    assert ctx.db.run(new)["target"] != old["target"]
    assert "rulings" not in ctx.db.run(new)["result"]
    assert ctx.db.run(rid) == old
    ctx.db.delete_run(ctx.pid, rid)
    accept(ctx.db, new)


def test_rereview_obeys_new_exclusion_and_original_branch(ctx):
    from tracedesk.rereview import prepare

    rid = rejected(ctx, finding())
    old = ctx.db.run(rid)
    ctx.db.configure(ctx.pid, {}, patterns="/main.py")
    p = ctx.db.project(ctx.pid)
    assert not prepare(p, old)["prior_review"]["questions"]
    with pytest.raises(Problem, match=f"同步設定.*原追蹤分支「{p['ref']}」"):
        prepare(p | {"ref": "other"}, old)


def test_recheck_preserves_original_then_accepts_and_recalls(ctx):
    extra = ctx.root / "pathKey.ts"
    ctx.db.decide_index(ctx.db.project(ctx.pid), {"pathKey.ts"}, set())
    extra.write_text(r"replace(/\//g, '\\')", encoding="utf8")
    rid = rejected(ctx, finding())
    fake = Fake(judgment())
    note = "請核對 pathKey.ts 的正規化"
    assert respond(ctx, rid, RECHECK, fake, note) == "待結案"
    assert [s for _, s in fake.calls] == [VERDICT]
    assert note in fake.calls[0][0] and extra.read_text() in fake.calls[0][0]
    assert "折扣錯誤" in fake.calls[0][0]
    assert "確認誤判" in report(ctx.db, rid)
    assert not ctx.db.rulings(ctx.pid)
    r = ctx.db.run(rid)["result"]
    assert r["rounds"][-1]["checks"][1]["verdict"] == "BLOCK"
    assert not unresolved(r["rounds"][-1])
    accept(ctx.db, rid)
    rules = ctx.db.rulings(ctx.pid)
    assert note in recalled(rules, capture(ctx.root))
    (ctx.root / "different.py").write_text("x=1")
    follow = Fake(review(), review())
    assert task(ctx, REVIEW_ONLY, follow)["state"] == "待結案"
    assert note in follow.calls[1][0]
    extra.write_text("changed")
    assert not recalled(rules, capture(ctx.root))


def test_skip_only_selected_finding_without_recheck(ctx):
    from tracedesk.disputes import SKIP
    from tracedesk.waivers import remembered

    rid = rejected(ctx, finding(), finding() | dict(issue="其他意見"))
    client = Fake()
    assert respond(ctx, rid, SKIP, client, "") == "需處理"
    assert not client.calls and not remembered(ctx.db, ctx.pid)
    assert len(unresolved(ctx.db.run(rid)["result"]["rounds"][-1])) == 1
    assert respond(ctx, rid, SKIP, client, "") == "待結案"
    assert not client.calls


def test_manual_override_one_issue_only(ctx):
    rid = rejected(ctx, finding(), finding() | dict(issue="另一項"))
    assert respond(ctx, rid, DISMISS, Fake()) == "需處理"
    rd = ctx.db.run(rid)["result"]["rounds"][-1]
    assert len(unresolved(rd)) == 1
    assert [f for _, f in unresolved(rd).values()] == [finding() | dict(issue="另一項")]
    assert respond(ctx, rid, RISK, Fake({"cards": []}), "可容忍的誤差") == "待結案"
    accept(ctx.db, rid)
    assert "可容忍的誤差" not in recalled(ctx.db.rulings(ctx.pid), capture(ctx.root))
    with pytest.raises(Problem):
        submit_dispute(ctx.db, rid, "1.1.0", RISK, "再次")


@pytest.mark.parametrize(
    "answer", [judgment("原判成立"), judgment("證據不足"), judgment() | dict(quote="missing")]
)
def test_recheck_keeps_unresolved(ctx, answer):
    rid = rejected(ctx, finding())
    expected = "需處理" if answer["outcome"] == "原判成立" else "待確認"
    assert respond(ctx, rid, RECHECK, Fake(answer)) == expected
    assert len(unresolved(ctx.db.run(rid)["result"]["rounds"][-1])) == 1
    assert respond(ctx, rid, DISMISS, Fake({"cards": []})) == "待結案"


def test_recheck_stale_source_and_policy(ctx):
    rid = rejected(ctx, finding())
    with pytest.raises(Problem):
        respond(ctx, rid, RISK, Fake(), "  ")
    ctx.db.configure(ctx.pid, dict(rules="不同"))
    with pytest.raises(Problem):
        respond(ctx, rid, RISK, Fake())
    ctx.db.configure(ctx.pid, dict(rules=""))
    ctx.file.write_text("changed")
    with pytest.raises(Problem, match="過期"):
        respond(ctx, rid, RISK, Fake())
    assert not ctx.db.run(rid)["result"].get("rulings")


def test_recheck_cannot_waive_pins(ctx):
    ctx.db.configure(ctx.pid, dict(pins=[dict(path="main.py", quote="price - 1")]))
    rid = rejected(ctx, finding())
    assert respond(ctx, rid, RISK, Fake()) == "需處理"
    assert not unresolved(ctx.db.run(rid)["result"]["rounds"][-1])
    with pytest.raises(Problem):
        accept(ctx.db, rid)


@pytest.mark.parametrize("code", [None, 0, 1])
def test_dispute_preserves_legacy_results_without_rerunning(ctx, code):
    from tracedesk.files import digest
    from tracedesk.store import dump

    ctx.db.configure(ctx.pid, dict(tests="nonexistent-command", handoff_tests=True))
    rid = rejected(ctx)
    result = ctx.db.run(rid)["result"]
    cfg = ctx.db.project(ctx.pid)["settings"]
    keys = ("rules", "tests", "pins", "handoff_tests", "file_index")
    result["policy"] = digest(dump({k: cfg[k] for k in keys}))
    rd = result["rounds"][-1]
    rd.pop("review_complete")
    rd["test"] = None if code is None else dict(code=code, output="old result")
    ctx.db.update(rid, result=result)
    assert respond(ctx, rid, DISMISS, Fake()) == ("需處理" if code else "待結案")
    assert ctx.db.run(rid)["result"]["rounds"][-1]["test"] == rd["test"]
    if not code:
        accept(ctx.db, rid)
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_recheck_resumes_after_stop(ctx):
    rid = rejected(ctx, finding())
    assert respond(ctx, rid, RECHECK, Fake(Stopped("停止"))) == "已停止"
    f = Fake(judgment())
    assert Pipeline(ctx.db, rid, client=f).execute() == "待結案"
    assert [schema for _, schema in f.calls] == [VERDICT]
    before = ctx.file.read_bytes()
    accept(ctx.db, rid)
    assert ctx.file.read_bytes() == before
    assert len(ctx.db.rulings(ctx.pid)) == 1


def test_legacy_review_can_be_disputed_only_if_still_exact(ctx):
    from tracedesk.files import digest
    from tracedesk.store import dump

    rid = rejected(ctx, finding())
    r = ctx.db.run(rid)["result"]
    r.pop("scope")
    cfg = ctx.db.project(ctx.pid)["settings"] | {"tests": ""}
    r["policy"] = digest(dump({k: cfg[k] for k in ("rules", "tests", "pins")}))
    ctx.db.update(rid, result=r)
    ctx.db.configure(ctx.pid, {"rules": "new"})
    with pytest.raises(Problem):
        respond(ctx, rid, DISMISS, Fake())
    ctx.db.configure(ctx.pid, {"rules": ""})
    assert respond(ctx, rid, RECHECK, Fake(judgment())) == "待結案"
    accept(ctx.db, rid)
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_both_reviewers_see_actual_unchanged_path_normalizer(ctx):
    normalizer = r"export function pathKey(s) {return s.replace(/\//g, '\\').replace(/\\+/g, '\\').replace(/\\$/, '');}"
    util = ctx.root / "pathKey.ts"
    util.write_text(normalizer)
    ctx.file.write_text("import { pathKey } from './pathKey';\nlet key=pathKey(input);\n")
    ctx.pid = ctx.db.add(ctx.root, "掃描", "初始快照", "", capture(ctx.root))
    ctx.file.write_text(ctx.file.read_text() + r"const start=key.indexOf('\\');")
    client = Fake(review(), review())
    assert task(ctx, REVIEW_ONLY, client)["state"] == "待結案"
    assert all(normalizer in p and r"key.indexOf('\\')" in p for p, _ in client.calls)


def test_previous_imported_requests_never_leak_into_later_reviews(ctx):
    ctx.file.write_text("x=2")
    rid = ctx.db.new_run(
        ctx.pid,
        REVIEW_ONLY,
        "earlier imported input",
        {"imported": {"ids": ["u"], "thread": "abc"}},
    )
    assert Pipeline(ctx.db, rid, client=Fake(review(), review())).execute() == "待結案"
    accept(ctx.db, rid)
    ctx.file.write_text("x=3")
    client = Fake(review(), review())
    assert task(ctx, REVIEW_ONLY, client)["state"] == "待結案"
    assert all("earlier imported input" not in p for p, _ in client.calls)


@pytest.mark.parametrize(
    "change",
    ["none", "content", "new_file", "index", "rules", "pin", "tests", "handoff_tests", "exclusion"],
)
def test_preindex_pending_acceptance(ctx, change):
    from tracedesk.files import digest
    from tracedesk.store import dump

    ctx.file.write_text("return price - 2")
    db = ctx.db
    run = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    assert run["state"] == "待結案"
    # Re-create the persisted v2.3.0 settings and fingerprint, then open with the new Store.
    opts = db.project(ctx.pid)["settings"]
    opts.pop("file_index")
    opts.update(tests="", handoff_tests=False)
    db.execute("UPDATE projects SET settings=? WHERE id=?", dump(opts), ctx.pid)
    result = run["result"]
    result["policy"] = digest(
        dump({k: opts[k] for k in ("rules", "tests", "pins", "handoff_tests")})
    )
    db.update(run["id"], result=result)
    db = Store(db.folder)
    if change == "none":
        accept(db, run["id"])
        assert db.run(run["id"])["state"] == "已結案"
        return
    if change == "content":
        ctx.file.write_text("return price - 3")
    elif change == "new_file":
        (ctx.root / "extra.py").write_text("a=1")
    elif change == "index":
        db.decide_index(db.project(ctx.pid), {"extra.py"}, set())
    elif change == "pin":
        db.configure(ctx.pid, {"pins": [dict(path="main.py", quote="return")]})
    elif change == "exclusion":
        db.configure(ctx.pid, {}, patterns="*.csv")
    else:
        db.configure(ctx.pid, {change: True if change == "handoff_tests" else "changed"})
    with pytest.raises(Problem):
        accept(db, run["id"])
    assert db.run(run["id"])["state"] == "待結案"

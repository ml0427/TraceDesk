import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tracedesk.bridge import Codex, Control, clean_env, run_process
from tracedesk.engine import BUILD, FIX, LEARN, LOCAL, REVIEW_ONLY, Pipeline, Problem, accept
from tracedesk.files import Stopped, capture
from tracedesk.knowledge import MEMORY, PATCH, REVIEW
from tracedesk.reports import report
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


def proposal(old="1", new="2"):
    return dict(
        summary="實作私有說明",
        edits=[
            dict(action="replace", path="main.py", before="price - " + old, after="price - " + new)
        ],
    )


def review(verdict="PASS", findings=None):
    return dict(summary="本關私有說明", verdict=verdict, findings=findings or [])


def finding():
    return dict(
        level="阻擋", path="main.py", line=2, issue="不符", evidence="折扣錯誤", fix="改成 3"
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
    f = Fake(proposal(), review(), review(), {"cards": [card(), card("編造的引文")]})
    run = task(c, BUILD, f)
    assert run["state"] == "待套用"
    assert [schema for _, schema in f.calls] == [PATCH, REVIEW, REVIEW, MEMORY]
    assert "只審查業務邏輯" in f.calls[1][0]
    assert "只審查既有寫法" in f.calls[2][0]
    assert "本關私有說明" not in f.calls[2][0] and "實作私有說明" not in f.calls[1][0]
    assert all("沿用既有方法" in p and "只調折扣" in p for p, _ in f.calls[:3])
    assert "price - 1" in c.file.read_text()
    assert c.db.project(c.pid)["current"] == c.base
    assert len(run["result"]["new_cards"]) == 1
    assert "候選修改" in report(c.db, run["id"])
    accept(c.db, run["id"])
    assert "price - 2" in c.file.read_text()
    assert c.db.run(run["id"])["state"] == "已套用"
    assert c.db.project(c.pid)["current"] != c.base
    assert not c.db.cards(c.base)
    assert c.db.cards(run["target"])[0]["line"] == 2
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
    "review_data",
    [
        review("PASS", [finding()]),
        review("UNCERTAIN"),
        review("PASS", [finding() | {"level": "建議", "path": "fake"}]),
    ],
)
def test_contradictory_findings_cannot_pass(ctx, review_data):
    ctx.file.write_text("new")
    run = task(ctx, REVIEW_ONLY, Fake(review_data, review()))
    assert run["state"] == "需處理"


def test_failed_test_does_not_advance(ctx):
    ctx.db.configure(ctx.pid, {"tests": 'python -c "raise SystemExit(2)"', "autoaccept": True})
    ctx.file.write_text("new")
    run = task(ctx, REVIEW_ONLY, Fake(review(), review()))
    assert run["state"] == "需處理"
    assert run["result"]["rounds"][0]["test"]["code"] == 2
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_fix_round_rechecks_both_roles(ctx):
    f = Fake(
        proposal(),
        review("BLOCK", [finding()]),
        review(),
        proposal("2", "3"),
        review(),
        review(),
        {"cards": []},
    )
    run = task(ctx, BUILD, f)
    assert run["state"] == "待套用"
    assert len(run["result"]["rounds"]) == 2 and len(f.calls) == 7
    assert "折扣錯誤" in f.calls[3][0]
    assert "折扣錯誤" not in f.calls[4][0] and "折扣錯誤" not in f.calls[5][0]
    assert ctx.db.snapshot(run["target"]).files["main.py"].endswith("price - 3\n")


def test_exhausted_fixes_stay_blocked(ctx):
    ctx.db.configure(ctx.pid, {"fixes": 0})
    r = task(ctx, BUILD, Fake(proposal(), review("BLOCK"), review()))
    assert r["state"] == "需處理" and "price - 1" in ctx.file.read_text()


def test_dirty_source_shows_full_requirement_and_correction(ctx):
    ctx.file.write_text("def discount(price):\n    return price - 9\n")
    f = Fake(proposal("9", "2"), review(), review(), {"cards": []})
    run = task(ctx, FIX, f)
    assert run["state"] == "待套用"
    for prompt, schema in f.calls[1:3]:
        assert all("price - " + s in prompt for s in ["1", "9", "2"])
        assert "補充比較" in prompt


def test_stale_working_tree_before_apply(ctx):
    r = task(ctx, BUILD, Fake(proposal(), review(), review(), {"cards": []}))
    ctx.file.write_text("someone edited")
    with pytest.raises(Problem, match="工作目錄"):
        accept(ctx.db, r["id"])
    assert ctx.file.read_text() == "someone edited"
    assert ctx.db.project(ctx.pid)["current"] == ctx.base


def test_rule_change_forces_new_review(ctx):
    ctx.file.write_text("new")
    r = task(ctx, REVIEW_ONLY, Fake(review(), review(), {"cards": []}))
    assert r["state"] == "待驗收"
    ctx.db.configure(ctx.pid, {"rules": "新規定"})
    with pytest.raises(Problem, match="規範"):
        accept(ctx.db, r["id"])


def test_auto_accept_only_manual_review_with_tests(ctx):
    ctx.db.configure(ctx.pid, {"tests": 'python -c "print(123)"', "autoaccept": True})
    ctx.file.write_text("new")
    r = task(ctx, REVIEW_ONLY, Fake(review(), review(), {"cards": []}))
    assert r["state"] == "已驗收" and ctx.db.project(ctx.pid)["current"] == r["target"]
    ctx.file.write_text("next")
    assert task(ctx, REVIEW_ONLY, Fake(review(), review(), {"cards": []}), "")["state"] == "待驗收"


def test_incomplete_memory_retries_only_missing_work(ctx):
    c = ctx
    c.file.write_text("a" * 50000)
    c.pid = c.db.add(c.root, "larger", "new", "", capture(c.root), {"batch": 1})
    run = task(c, LEARN, Fake({"cards": []}))
    assert run["state"] == "完成" and run["result"]["remaining"] > 0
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
    run = task(c, REVIEW_ONLY, Fake(review(), review(), {"cards": []}))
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
    assert r["state"] == "待驗收" and len(f.calls) == 2
    assert r["result"]["calls"] == 3


def test_cancel_is_not_pass(ctx):
    control = Control()
    control.stop.set()
    run = task(ctx, BUILD, Fake(), control=control)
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
    f = Fake(review(), review(), {"cards": []})
    r = task(ctx, REVIEW_ONLY, f)
    assert r["state"] == "待驗收"
    assert r["result"]["rule_changes"] == ["AGENTS.md"]
    for prompt, _ in f.calls[:2]:
        assert "沿用既有方法" in prompt and "新版規則" in prompt and "工作目錄，尚未驗收" in prompt


def test_nested_local_guide_supplied_to_all_roles(ctx):
    folder = ctx.root / "nested"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("請沿用 nested 模組", encoding="utf8")
    (folder / "file.py").write_text("x=1", encoding="utf8")
    f = Fake(proposal(), review(), review(), {"cards": []})
    r = task(ctx, BUILD, f)
    assert r["state"] == "待套用"
    assert all("請沿用 nested 模組" in prompt for prompt, _ in f.calls[:3])


def test_large_rules_stop_without_truncation(ctx):
    (ctx.root / "AGENTS.md").write_text("重要規範" * 10000, encoding="utf8")
    f = Fake()
    r = task(ctx, BUILD, f)
    assert r["state"] == "失敗" and "規範超過" in r["result"]["error"]
    assert not f.calls


def test_retry_does_not_replay_invalid_edits(ctx):
    bad = task(ctx, BUILD, Fake(proposal("never found", "2")))
    assert bad["state"] == "失敗"
    second = Fake(proposal(), review(), review(), {"cards": []})
    run = task(ctx, BUILD, second, rid=bad["id"])
    assert run["state"] == "待套用"
    assert len(second.calls) == 4


def test_reject_invalid_review_schema(ctx):
    run = task(ctx, BUILD, Fake(proposal(), {"verdict": "PASS", "summary": "Missing list"}))
    assert run["state"] == "失敗"
    assert ctx.db.project(ctx.pid)["current"] == ctx.base

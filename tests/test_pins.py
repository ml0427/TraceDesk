from types import SimpleNamespace

import pytest

from tracedesk.engine import LOCAL, REVIEW_ONLY, Pipeline, accept
from tracedesk.files import Problem, capture
from tracedesk.reports import report
from tracedesk.store import Store


class ClearsBoth:
    def ask(self, prompt, schema, opts, control, log):
        if "cards" in schema["properties"]:
            return {"cards": []}, {}
        return {
            "verdict": "PASS",
            "summary": "未發現問題",
            "findings": [],
            "reader": dict(goal="", change="", effects=[], clarification="", concern=""),
        }, {}


@pytest.fixture
def ctx(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    f = root / "app.py"
    f.write_text("total=valid(n)\n")
    db = Store(tmp_path / "db")
    pid = db.add(root, "app", "start", "", capture(root))
    pin = dict(path="app.py", quote="valid(n)")
    db.configure(pid, {"pins": [pin]})
    return SimpleNamespace(db=db, pid=pid, f=f, pin=pin)


def test_lock_beats_unanimous_review(ctx):
    db = ctx.db
    ctx.f.write_text("total=n\n")
    rid = db.new_run(ctx.pid, REVIEW_ONLY, "修改")
    assert Pipeline(db, rid, client=ClearsBoth()).execute() == "需處理"
    checks = db.run(rid)["result"]["rounds"][0]["checks"]
    assert [c["verdict"] for c in checks] == ["PASS", "PASS", "BLOCK"]
    assert "valid(n)" in report(db, rid)
    with pytest.raises(Problem):
        accept(db, rid)
    assert "鎖定原文" in db.history(ctx.pid)[0]["reason"]
    db.configure(ctx.pid, {"pins": []})
    rid = db.new_run(ctx.pid, REVIEW_ONLY, "修改")
    assert Pipeline(db, rid, client=ClearsBoth()).execute() == "待結案"
    accept(db, rid)
    assert db.run(rid)["state"] == "已結案"


def test_no_ai_local_pin_check(ctx):
    ctx.f.write_text("bad change\n")
    rid = ctx.db.new_run(ctx.pid, LOCAL, "")
    assert Pipeline(ctx.db, rid).execute() == "完成"
    assert "valid(n)" in report(ctx.db, rid)
    assert ctx.db.run(rid)["result"]["calls"] == 0


def test_new_pin_invalidates_pending_approval(ctx):
    ctx.f.write_text("total=valid(n)+1\n")
    rid = ctx.db.new_run(ctx.pid, REVIEW_ONLY, "add one")
    assert Pipeline(ctx.db, rid, client=ClearsBoth()).execute() == "待結案"
    ctx.db.configure(ctx.pid, {"pins": [ctx.pin, dict(path="app.py", quote="other")]})
    with pytest.raises(Problem, match="規範"):
        accept(ctx.db, rid)


@pytest.mark.parametrize("mode", [LOCAL, REVIEW_ONLY])
def test_no_delta_still_reports_a_missing_pin(ctx, mode):
    ctx.db.configure(ctx.pid, {"pins": [dict(path="app.py", quote="missing")]})
    rid = ctx.db.new_run(ctx.pid, mode, "")
    assert Pipeline(ctx.db, rid).execute() == "需處理"
    result = ctx.db.run(rid)["result"]
    assert result["missing_pins"] and result["calls"] == 0
    with pytest.raises(Problem):
        accept(ctx.db, rid)

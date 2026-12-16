"""Keep decisions and technical data separate from the reader-facing explanation."""

from copy import deepcopy

import pytest

from tracedesk.brief import business_report, summarize_legacy
from tracedesk.disputes import RISK, ROLES
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import capture
from tracedesk.knowledge import READER
from tracedesk.panels import ResultDialog
from tracedesk.reports import report
from tracedesk.store import Store

READER_TEXT = dict(
    goal="在不變更折扣規則的前提下優化結帳。",
    change="調整折扣計算方式。",
    effects=[dict(feature="會員優惠", effect="結帳時仍可享九折。")],
    clarification="同一張優惠券只會使用一次。",
    concern="",
)


@pytest.fixture
def saved(tmp_path):
    db = Store(tmp_path / "state")
    root = tmp_path / "shop"
    root.mkdir()
    (root / "shop.py").write_text("x=2")
    pid = db.add(root, "商店", "main", "", capture(root), {"auto_memory": False})
    checks = [
        dict(
            role=role,
            verdict="PASS",
            origin="main",
            part=1,
            findings=[],
            summary="內部說明 shop.py",
            reader=deepcopy(READER_TEXT),
        )
        for role in ROLES
    ]
    r = dict(
        scope=dict(
            kind="workspace",
            base="a" * 40,
            title="v1.2.3  ·  2026-12-13  ·  feat: example",
            head="main",
        ),
        imported=dict(ids=["id"], thread="hidden"),
        handoff=dict(stamp="now"),
        usage=dict(input_tokens=20123),
        calls=2,
        rounds=[dict(number=1, ok=True, checks=checks, review_complete=True)],
    )
    rid = db.new_run(pid, REVIEW_ONLY, "原始聊天內容 tracedesk_handoff", r)
    db.update(rid, state="已結案")
    return db, rid, r


def test_business_and_technical_views_have_different_audiences(saved):
    db, rid, r = saved
    r["rounds"][0]["checks"].append(deepcopy(r["rounds"][0]["checks"][0]))
    db.update(rid, result=r)
    text = business_report(db, rid).text()
    assert "審查通過" in text and "v1.2.3" in text
    assert "功能邏輯　通過" in text and "未另行量測" in text
    assert text.count("會員優惠") == 1 and text.count("優惠券") == 1
    assert "需要處理的問題" not in text
    details = report(db, rid)
    assert "測試" not in text + details
    for item in (
        "起點提交",
        "a" * 40,
        "tokens",
        "codex://",
        "tracedesk_handoff",
        "shop.py",
        "原始聊天內容",
        "第 1 批",
    ):
        assert item not in text and item in details


@pytest.mark.parametrize(
    "state,expected",
    [("失敗", "沒有完成"), ("已過期", "重新審查"), ("無差異", "沒有差異"), ("已停止", "沒有完成")],
)
def test_unfinished_reports_do_not_claim_approval(saved, state, expected):
    db, rid, r = saved
    r["rounds"][0].pop("review_complete")
    db.update(rid, state=state, result=r)
    brief = business_report(db, rid)
    assert expected in brief.conclusion and "審查通過" not in brief.text()
    assert "尚未完成全部檢查" in brief.text() and "測試" not in brief.text()


def test_resolved_risk_is_not_reported_as_a_clean_pass(saved):
    db, rid, r = saved
    rd = r["rounds"][0]
    rd.pop("review_complete")
    c = rd["checks"][0]
    f = dict(
        level="阻擋",
        path="shop.py",
        line=2,
        issue="會員會被多收款。",
        action="請確認折扣金額。",
        evidence="x",
        fix="y",
    )
    c.update(verdict="BLOCK", findings=[f])
    rd.update(ok=False, test=dict(code=1, output="raw traceback"))
    db.update(rid, result=r, state="需處理")
    text = business_report(db, rid).text()
    assert "會員會被多收款。 請確認折扣金額。" in text
    assert text.index("需要處理的問題") < text.index("功能影響")
    assert "測試未通過" in text and "raw traceback" not in text
    c.update(cleared=True, resolved=["1.0.0"])
    r["rulings"] = [
        dict(
            outcome=RISK,
            action=RISK,
            issue=f["issue"],
            file=f["path"],
            line=f["line"],
            role=c["role"],
            reason="接受此風險",
        )
    ]
    rd.update(ok=True, initial_test=rd["test"], test=dict(code=0, output="ok"))
    db.update(rid, result=r, state="待結案")
    text = business_report(db, rid).text()
    assert "已接受風險" in text and "需要處理的問題" not in text
    assert "指定的測試通過" in text and "審查通過" not in text
    details = report(db, rid)
    assert "裁決前測試    結束碼 1\nraw traceback" in details
    assert "原審查指定測試    結束碼 0\nok" in details


def test_legacy_summary_is_optional_cached_and_read_only(saved):
    db, rid, r = saved
    for check in r["rounds"][0]["checks"]:
        check.pop("reader")
    r["rounds"][0].pop("review_complete")
    r["rounds"][0].update(test=None, test_skipped="未允許交接時執行測試")
    db.update(rid, result=r)
    old = db.run(rid)
    assert business_report(db, rid).can_summarize
    calls = []

    class Writer:
        def ask(self, prompt, schema, *args):
            assert schema == READER and "原始聊天內容" in prompt
            assert "codex://" not in prompt and "a" * 40 not in prompt
            calls.append(1)
            return READER_TEXT, {}

    summarize_legacy(db, rid, Writer())
    summarize_legacy(db, rid, Writer())
    result = business_report(db, rid)
    assert "會員優惠" in result.text() and "功能邏輯　通過" in result.text()
    assert "測試" not in result.text() + report(db, rid)
    assert not result.can_summarize and calls == [1] and db.run(rid) == old


def test_tabs_copy_export_and_markup_safety(saved, qtbot, monkeypatch):
    db, rid, r = saved
    r["rounds"][0]["checks"][0]["reader"]["change"] = "<b>一般文字</b>"
    db.update(rid, result=r)
    db.event(rid, "執行細節")
    saved_files = []
    monkeypatch.setattr(
        "tracedesk.panels.save_text", lambda _, path, text: saved_files.append((path, text))
    )
    dlg = ResultDialog(None, db, rid)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.tabs.tabText(0) == "報告" and dlg.tabs.tabText(1) == "技術詳情"
    assert "<b>一般文字</b>" in dlg.reader.toPlainText()
    assert "起點提交" not in dlg.report_text()
    dlg.export_report()
    assert saved_files[0][1] == dlg.report_text() and "執行細節" not in saved_files[0][1]
    dlg.tabs.setCurrentIndex(1)
    assert "起點提交" in dlg.report_text()
    dlg.export_report()
    assert "執行細節" in saved_files[1][1] and "起點提交" in saved_files[1][1]

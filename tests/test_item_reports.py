from types import SimpleNamespace

from tracedesk.brief import business_report
from tracedesk.disputes import FIX, ROLES
from tracedesk.reports import report


def store_for_review(remaining, test_code=0):
    findings = [
        dict(level="阻擋", issue=issue, path="cart.py", line=i, evidence="原行為", fix="修正")
        for i, issue in enumerate(["折扣重複。", "運費有誤。"], 1)
    ]
    check = dict(
        role=ROLES[0],
        origin="main",
        verdict="BLOCK",
        part=1,
        summary="原審查結果",
        findings=findings,
        resolved=["1.0.0"] if remaining else ["1.0.0", "1.0.1"],
        cleared=not remaining,
        reader=dict(
            goal="修改購物車。", change="修正金額。", effects=[], clarification="", concern=""
        ),
    )
    rd = dict(number=1, checks=[check], test=dict(code=test_code, output="原始測試輸出"))

    def ruling(idx, version, outcome, reason):
        f = findings[idx]
        return dict(
            key=f"1.0.{idx}",
            role=ROLES[0],
            action=FIX,
            outcome=outcome,
            reason=reason,
            issue=f["issue"],
            file=f["path"],
            line=f["line"],
            note="",
            reviewed_version=version,
        )

    rules = [
        ruling(0, 11, "仍有問題", "舊複核理由"),
        ruling(0, 12, "已修正", "折扣只扣一次。"),
        ruling(1, 13, "證據不足" if remaining else "已修正", "運費的核對依據。"),
    ]
    run = dict(
        mode="審查變更",
        updated="2026-12-14T10:00:00",
        request="",
        project=1,
        target=10,
        state="需處理" if remaining or test_code else "單項複核完成",
        result=dict(scope=dict(kind="workspace"), rounds=[rd], rulings=rules),
    )
    return SimpleNamespace(
        run=lambda rid: run,
        project=lambda pid: dict(label="購物車"),
        manifest=lambda vid: dict(sig="abcdef", files={}, skipped={}),
    )


def test_latest_item_outcome_and_remaining_count():
    store = store_for_review(True)
    brief = business_report(store, 1)
    text = brief.text()
    assert "剩餘 1 項意見待處理" in text
    assert "舊複核理由" not in text and "折扣只扣一次" in text and "尚未確認原判" in text
    assert "請先補充" not in text
    assert "原始測試輸出" not in text and "原審查的驗證狀況" in text
    assert "舊版測試紀錄" in text and "指定的測試通過" in text
    assert "折扣重複" not in str(dict(brief.sections)["待確認的問題"])
    assert "需要修正" not in text
    details = report(store, 1)
    assert "原始測試輸出" in details
    assert "整份審查使用快照 #10" in details and "舊複核理由" in details
    assert all(details.count(f"工作區快照 #{vid}") == 1 for vid in (11, 12, 13))


def test_new_item_review_only_reports_review_status():
    store = store_for_review(False)
    rd = store.run(1)["result"]["rounds"][0]
    rd.pop("test")
    rd["review_complete"] = True
    text = business_report(store, 1).text()
    details = report(store, 1)
    assert "測試" not in text + details
    assert "原審查的驗證狀況" in text and "整份審查使用快照 #10" in details


def test_item_completion_does_not_imply_full_approval():
    text = business_report(store_for_review(False), 1).text()
    assert "原審查意見已處理完畢" in text and "未重新審查整份工作區" in text
    assert "審查通過" not in text and "剩餘 0 項意見待處理" in text
    failed = business_report(store_for_review(False, 1), 1).text()
    assert "原審查指定的測試沒有通過" in failed and "需處理" in failed

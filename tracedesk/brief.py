"""Plain-language view. Only the recorded review can decide the outcome."""

import re
from dataclasses import dataclass, field

from .bridge import Codex, Control, validate
from .display_order import path_key
from .disputes import DISMISS, FIX, REMEMBER, RISK, ROLES, SKIP, unresolved
from .files import SECRET, Problem, digest
from .knowledge import HEADER, READER, READER_GUIDE
from .store import dump


@dataclass
class Brief:
    title: str
    meta: str
    conclusion: str
    sections: list = field(default_factory=list)
    can_summarize: bool = False

    def add(self, heading, rows):
        entries = list(dict.fromkeys(row for row in rows if row))
        if entries:
            self.sections.append((heading, entries))

    def text(self):
        lines = [self.title, self.meta, "", self.conclusion]
        for heading, entries in self.sections:
            lines.extend(["", heading])
            for row in entries:
                if isinstance(row, tuple):
                    lines.append("・" + "　".join(row))
                else:
                    lines.append(("・" if len(entries) > 1 else "") + row)
        return "\n".join(lines)


def version(title):
    parts = [v.strip() for v in title.split("·")[:2]]
    for pattern in (r"[vV]?\d+\.\d+(?:\.\d+)*(?:[-+][\w.-]+)?", r"\d{4}-\d{2}-\d{2}"):
        for item in parts:
            if re.fullmatch(pattern, item):
                return item
    return ""


def plain(value):
    text = " ".join(value.split())
    if SECRET.search(text) or re.search(r"://|[0-9a-fA-F]{24,}|[\\/][\w.-]+\.\w{1,8}\b|\x60", text):
        return ""
    return text


def legacy_key(run):
    return "reader-v1-" + digest(dump([run["request"], run["result"].get("rounds")]))


def summarize_legacy(store, rid, client=None):
    """Optional one-time formatting, independent from the immutable review."""
    run = store.run(rid)
    key = legacy_key(run)
    if store.cached(rid, key):
        return
    checks = run["result"]["rounds"][-1]["checks"]
    source = dump({"需求": run["request"], "審查說明": [c["summary"] for c in checks]})
    if len(source) > 45000 or SECRET.search(source):
        raise Problem("原報告過長或含疑似敏感資訊，請直接查看技術詳情。")
    prompt = (
        HEADER
        + READER_GUIDE
        + """
只改寫以下舊報告，不重新審查。保留原本的不確定性，不能自行推論、變更判斷或增加測試結果。
"""
        + source
    )
    opts = store.project(run["project"])["settings"]
    body, usage = (client or Codex()).ask(prompt, READER, opts, Control(), lambda _: None)
    validate(body, READER)
    if SECRET.search(dump(body)):
        raise Problem("摘要含疑似敏感資訊，未保存。")
    store.cache(rid, key, body)
    total = sum(usage.get(k, 0) for k in ("input_tokens", "output_tokens"))
    store.event(rid, f"已整理舊報告的白話摘要，未重新審查。用量 {total:,} tokens。")


def verification(rd):
    rows = []
    for role, name in zip(ROLES, ("功能邏輯", "專案開發規範")):
        checks = [c for c in rd["checks"] if c["role"] == role]
        if not checks:
            continue
        open_checks = [c for c in checks if not c.get("cleared") and c["verdict"] != "PASS"]
        if open_checks:
            result = (
                "需要修正" if any(c["verdict"] == "BLOCK" for c in open_checks) else "還需要確認"
            )
        elif any(c.get("cleared") for c in checks):
            result = "原有疑慮已處理"
        elif "test" not in rd:
            result = "尚未完成全部檢查"
        else:
            result = "通過"
        rows.append((name, result))
    test = rd.get("test")
    if rd.get("test_skipped"):
        result = "這次交接未允許執行測試"
    elif "test" not in rd:
        result = "尚無測試結果"
    elif test is None:
        result = "未設定，本次沒有執行測試"
    else:
        result = "指定的測試通過" if test["code"] == 0 else "測試未通過"
    rows.append(("自動化測試", result))
    return rows


def headline(run, rd):
    state, mode, r = run["state"], run["mode"], run["result"]
    if state == "失敗" and r.get("handoff_problem"):
        return r["handoff_problem"]
    if state == "已略過":
        return "所有變更都符合已記住的略過條件，本次未進行 AI 審查。"
    if state == "無差異":
        return "這次比較的內容沒有差異，沒有進行功能審查。"
    if state == "已過期":
        return "審查後內容已經改變。請重新審查目前版本。"
    if state in ("中斷", "已停止", "失敗", "已捨棄"):
        return (
            "這次結果已捨棄。"
            if state == "已捨棄"
            else "工作沒有完成，無法判斷功能是否正常。請查看技術詳情。"
        )
    if state in ("排隊中", "執行中"):
        return "工作尚未完成，請稍後再查看結果。"
    if mode == "建立記憶":
        return f"目前已整理 {r.get('card_count', 0)} 筆專案記憶。"
    if mode == "盤點差異":
        return f"共有 {len(r.get('changes', []))} 個檔案不同。本次只比較內容，尚未檢查功能。"
    if state == "單項複核完成":
        return "原審查意見已處理完畢。各項結果只適用於複核當時的版本，未重新審查整份工作區。"
    if state == "需處理":
        return "審查尚未通過，請先處理下列事項。"
    if state not in ("待結案", "已結案", "已驗收", "已套用") or not rd.get("ok"):
        return "這是先前的紀錄，詳細內容請見技術詳情。"
    if any(rule["outcome"] == RISK for rule in r.get("rulings", [])):
        return "已同意保留部分風險，這些問題仍可能發生。"
    if r.get("rule_changes"):
        return "檢查已完成，專案規範的調整需要人工確認。"
    if any(rule["outcome"] in (SKIP, REMEMBER) for rule in r.get("rulings", [])):
        return "已依你的決定略過部分意見，詳見「特別確認」。"
    if r.get("ignored_changes"):
        return "已審查其餘變更，下列略過的檔案未經 AI 審查。"
    if r.get("rulings"):
        return "先前的疑慮已處理，目前沒有待修正的問題。"
    if rd.get("test") is None:
        return "審查通過，未發現需要修正的問題。本次未執行自動化測試。"
    return "審查通過，未發現需要修正的問題。"


def business_report(store, rid):
    run = store.run(rid)
    r, mode = run["result"], run["mode"]
    scope = r.get("scope", {})
    project = store.project(run["project"])["label"]
    meta = [run["state"], run["updated"][:16].replace("T", " ").replace("-", "/")]
    if prior := r.get("prior_review"):
        meta.append(f"重新審查 #{prior['id']}")
    if scope.get("kind") == "range":
        start, end = version(scope["left"]), version(scope["right"])
        if start and end and start != end:
            meta.append(f"比較版本 {start} 與 {end}")
    elif base := version(scope.get("title", "")):
        meta.append("比較版本 " + base)
    headings = {"建立記憶": "專案記憶", "盤點差異": "變更概況"}
    rd = (r.get("rounds") or [{}])[-1]
    brief = Brief(
        project + "｜" + headings.get(mode, "審查報告"), "  ·  ".join(meta), headline(run, rd)
    )
    outstanding = unresolved(rd)
    latest = {rule["key"]: rule for rule in r.get("rulings", []) if rule.get("action") == FIX}
    if latest:
        rows = []
        for i, rule in enumerate(latest.values(), 1):
            issue = plain(rule["issue"]) or "原問題請見技術詳情。"
            reason = plain(rule["reason"]) or "複核依據請見技術詳情。"
            rows.append((f"{i}　{rule['outcome']}", f"{issue}　{reason}"))
        brief.add(f"單項複核結果　·　剩餘 {len(outstanding)} 項意見待處理", rows)
    brief.add("已略過 AI 審查的檔案", sorted(r.get("ignored_changes", []), key=path_key))
    attention = []
    if r.get("rule_changes"):
        attention.append("專案規範也有修改，請確認這是預期的調整。")
    if r.get("missing_pins"):
        attention.append("原先指定要保留的內容已有變動，請先確認是否要還原。")
    if scope.get("unrelated"):
        attention.append("無法確認兩個版本的先後關係，只能比較最後的結果。")
    if scope.get("upstream"):
        attention.append("部分差異來自比較版本的更新，不能全部視為本次修改。")
    if r.get("remaining"):
        attention.append("仍有內容尚未整理，可到「專案記憶」繼續補齊。")
    brief.add("需要確認", attention)
    checks = rd.get("checks", [])
    brief.add("上次問題的核對結果", (plain(c["summary"]) for c in checks if c.get("revisited")))
    if not checks or mode in headings:
        return brief

    readers = [c["reader"] for c in checks if c["role"] == ROLES[0] and c.get("reader")]
    if not readers and run["state"] in ("已結案", "待結案", "需處理", "已驗收"):
        cached = store.cached(rid, legacy_key(run))
        if cached:
            readers = [cached]
        else:
            brief.can_summarize = True

    issues, suggestions = [], []
    for c, f in outstanding.values():
        issue = plain(f["issue"]) if f["path"] else plain(c.get("reader", {}).get("concern", ""))
        if not issue:
            issue = (
                "功能是否符合需求還需要確認。" if c["role"] == ROLES[0] else "專案規範仍有疑慮。"
            )
        action = plain(f.get("action", "")) or "請查看技術詳情。"
        issues.append(issue + " " + action)
    if rd.get("test") and rd["test"]["code"] != 0:
        issues.append(
            ("原審查" if latest else "") + "指定的測試沒有通過，請先確認失敗原因，再重新檢查。"
        )
    for c in checks:
        for f in c["findings"]:
            if f["level"] == "建議":
                suggestions.append(plain(f["issue"]) or "有一項改善建議，請見技術詳情。")
    brief.add("需要處理的問題", issues)
    goals = [plain(b["goal"]) for b in readers if b.get("goal")]
    if not goals and not r.get("imported") and len(run["request"]) <= 100:
        goals = [plain(run["request"])]
    brief.add("本次需求", [next(filter(None, goals), "")])
    brief.add("這次調整", [plain(b["change"]) for b in readers])
    effects = []
    for b in readers:
        for entry in b["effects"]:
            name, effect = plain(entry["feature"]), plain(entry["effect"])
            if name and effect:
                effects.append((name, effect))
    brief.add("功能影響", effects)
    clarifications = [plain(b["clarification"]) for b in readers]
    for rule in r.get("rulings", []):
        outcome = rule["outcome"]
        if outcome in (SKIP, REMEMBER):
            clarifications.append(
                outcome + "　" + (plain(rule.get("issue", "")) or "請見技術詳情。")
            )
        elif outcome in (DISMISS, RISK, "確認誤判"):
            label = {RISK: "已接受風險", DISMISS: "人工判定為誤判", "確認誤判": "複核確認為誤判"}[
                outcome
            ]
            clarifications.append(label + "　" + (plain(rule.get("issue", "")) or "請見技術詳情。"))
    brief.add("特別確認", clarifications)
    brief.add("其他建議", suggestions)
    rows = verification(rd)
    if any(
        re.search(r"優化|最佳化|效能|加快|提速", t)
        for t in goals + [b["change"] for b in readers] + [run["request"]]
    ):
        rows.append(("效能改善幅度", "本次審查未另行量測"))
    brief.add("原審查的驗證狀況（單項複核未重跑測試）" if latest else "驗證狀況", rows)
    return brief

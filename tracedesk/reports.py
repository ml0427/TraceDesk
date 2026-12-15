"""Human-readable reports are generated from stored facts, never model HTML."""

from .display_order import path_key
from .disputes import FIX, describe
from .knowledge import delta_text


def usage_text(result):
    usage = result.get("usage", {})
    total = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
    calls = result.get("calls", 0)
    return f"{calls} 次對話  ·  {total:,} tokens" if calls else "尚無用量紀錄"


def report(store, rid):
    run = store.run(rid)
    p = store.project(run["project"])
    r = run["result"]
    scope = r.get("scope", {})
    left = scope.get("left", "舊版快照")
    right = scope.get("right", "待審查版本")
    out = [
        f"# {p['label']}  /  {run['mode']}  #{rid}",
        "",
        f"狀態：{run['state']}    {run['updated'][:19].replace('T', ' ')}",
        f"比對方向  {left}  →  {right}",
        usage_text(r),
        "",
    ]
    if scope.get("title"):
        out += ["基準  " + scope["title"]]
    if prior := r.get("prior_review"):
        out += [f"重新審查  #{prior['id']}  ·  重新讀取工作區，未沿用原裁決"]
        for q in prior["questions"]:
            out.append(f"上次問題  {q['path']}  {q['issue']}")
            out.extend("反證  " + note for note in q["notes"])
    if scope.get("head"):
        out += ["工作分支  " + scope["head"]]
    if scope.get("base"):
        out += ["起點提交  " + scope["base"]]
    if scope.get("end"):
        out += ["終點提交  " + scope["end"]]
    if scope.get("upstream"):
        out += [
            "僅基準分支變更（非工作區改動）  " + "、".join(sorted(scope["upstream"], key=path_key))
        ]
    if scope.get("both"):
        out += ["雙方都曾修改  " + "、".join(sorted(scope["both"], key=path_key))]
    if scope.get("unrelated"):
        out += ["無法確認共同祖先，僅能判讀兩端淨差異。"]
    if r.get("handoff"):
        out += ["MCP 交接  " + r["handoff"]["stamp"]]
    if r.get("delivery"):
        out += ["舊版回報紀錄  " + r["delivery"]]
    if r.get("imported"):
        meta = r["imported"]
        out += [
            "來源  codex://threads/" + meta["thread"],
            f"取用 {len(meta['ids'])} 則使用者訊息"
            + ("（節選）" if meta.get("partial") else "")
            + ("，已手動編輯" if meta.get("edited") else ""),
            "",
        ]
    if run["request"]:
        out += ["## 本次需求", run["request"], ""]
    if r.get("error"):
        out += ["## 工作中止", r["error"], ""]
    if r.get("reason"):
        out += [r["reason"], ""]
    if run["target"]:
        manifest = store.manifest(run["target"])
        if any(rule.get("action") == FIX for rule in r.get("rulings", [])):
            out += [
                f"整份審查使用快照 #{run['target']}。下方測試紀錄屬於原審查。",
                "單項複核只核對選取的問題，未重跑整份審查或測試。各次快照見爭議處理紀錄。",
                "",
            ]
        out += [
            "## 範圍",
            f"快照 {manifest['sig'][:12]}   ·   {len(manifest['files']):,} 個文字檔，排除 {len(manifest['skipped']):,} 個項目。",
        ]
        if "changes" in r:
            out += ["兩端淨差異  " + str(len(r["changes"])) + " 個檔案。"]
        if r.get("proposed"):
            out += ["候選修改：" + "、".join(sorted(r["proposed"], key=path_key))]
        out += [""]
    if r.get("ignored_changes"):
        out += [
            "## 符合已記住的條件，略過 AI 審查",
            *sorted(r["ignored_changes"], key=path_key),
            "",
        ]
    if "guides" in r:
        out += [
            "專案規範（依目錄套用）  "
            + (
                "、".join(sorted(r["guides"], key=path_key))
                or "未找到 AGENTS.md，請核對 Git 忽略設定或補充手動規範。"
            ),
            "",
        ]
    if r.get("rule_changes"):
        out += [
            "規範本身有變更，請人工核對。  " + "、".join(sorted(r["rule_changes"], key=path_key)),
            "",
        ]
    if r.get("missing_pins"):
        out += ["## 待審查版本缺失的鎖定原文"]
        for pin in sorted(r["missing_pins"], key=lambda item: path_key(item["path"])):
            out += [pin["path"], pin["quote"], ""]
    labels = {"PASS": "通過", "BLOCK": "需修正", "UNCERTAIN": "待確認"}
    for rd in r.get("rounds", []):
        out += [f"## 第 {rd['number']} 輪"]
        if rd.get("summary"):
            out += ["實作摘要", rd["summary"], ""]
        for c in rd["checks"]:
            out += [
                f"### {c['role']}    {labels[c['verdict']]}  ·  {c['origin']}  ·  第 {c['part']} 批",
                c["summary"],
                "",
            ]
            if c.get("resolved"):
                out.append("裁決後已解除此批阻擋。" if c.get("cleared") else "此批仍有未解決項目。")
            for f in c["findings"]:
                out += [
                    f"【{f['level']}】 {f['path']}:{f['line']}",
                    f["issue"],
                    "依據：" + f["evidence"],
                    "建議：" + f["fix"],
                    "",
                ]
        if "initial_test" in rd:
            initial = rd["initial_test"]
            out += [f"### 裁決前測試    結束碼 {initial['code']}", initial["output"], ""]
        if "test" in rd:
            test = rd["test"]
            if test is None:
                out += [rd.get("test_skipped", "測試未設定，只完成靜態審查。"), ""]
            else:
                out += [f"### 指定測試    結束碼 {test['code']}", test["output"], ""]
    if r.get("rulings"):
        out.append("## 爭議處理紀錄（保留上方原判）")
        for rule in r["rulings"]:
            out.extend([describe(rule), ""])
    if "card_count" in r:
        out += [f"已儲存 {r['card_count']} 筆附引文的記憶。"]
    if r.get("remaining"):
        out += [f"本次還有 {r['remaining']} 批未分析，請至「專案記憶」補齊。"]
    if r.get("new_cards"):
        out += ["## 舊版變更記憶（歷史紀錄）"]
        for c in r["new_cards"]:
            out += [f"- {c['title']}  ·  {c['path']}:{c['line']}", c["detail"], c["quote"], ""]
    if run["state"] in ("待套用", "待驗收") or (not scope and r.get("rounds")):
        if run["mode"] == "審查變更" and run["state"] == "需處理" and r.get("policy"):
            out += ["舊版唯讀審查。基準、檔案與規範相符時可繼續複核。"]
        else:
            out += ["舊版審查紀錄僅供查閱。可用目前工作區重新審查。"]
    if run["state"] == "待結案":
        out += ["結案只會記錄審查結果，不會移動基準或寫入專案。"]
    return "\n".join(out).strip()


def full_diff(store, rid, proposal=False):
    run = store.run(rid)
    first = run["source"] if proposal else run["parent"]
    if not first or not run["target"]:
        return ""
    old = store.snapshot(first)
    new = store.snapshot(run["target"])
    return "".join(delta_text(old, new, n) for n in sorted(old.delta(new), key=path_key))

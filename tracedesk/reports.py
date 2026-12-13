"""Human-readable reports are generated from stored facts, never model HTML."""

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
    base = store.manifest(p["base"])
    out = [
        f"# {p['label']}  /  {run['mode']}  #{rid}",
        "",
        f"狀態：{run['state']}    {run['updated'][:19].replace('T', ' ')}",
        f"基準：{p['ref']}   {(base['rev'] or base['sig'])[:12]}",
        usage_text(r),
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
        out += [
            "## 範圍",
            f"快照 {manifest['sig'][:12]}   ·   {len(manifest['files']):,} 個文字檔，排除 {len(manifest['skipped']):,} 個項目。",
        ]
        if "changes" in r:
            out += ["相對上次驗收的差異：" + str(len(r["changes"])) + " 個檔案。"]
        if r.get("proposed"):
            out += ["候選修改：" + "、".join(r["proposed"])]
        out += [""]
    if "guides" in r:
        out += [
            "專案規範（依目錄套用）  "
            + ("、".join(r["guides"]) or "未找到 AGENTS.md，請核對 Git 忽略設定或補充手動規範。"),
            "",
        ]
    if r.get("rule_changes"):
        out += ["規範本身有變更，須手動驗收。  " + "、".join(r["rule_changes"]), ""]
    if r.get("missing_pins"):
        out += ["## 執行前工作目錄缺失的鎖定原文"]
        for pin in r["missing_pins"]:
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
            for f in c["findings"]:
                out += [
                    f"【{f['level']}】 {f['path']}:{f['line']}",
                    f["issue"],
                    "依據：" + f["evidence"],
                    "建議：" + f["fix"],
                    "",
                ]
        if "test" in rd:
            test = rd["test"]
            if test is None:
                out += ["測試未設定，只完成靜態審查。", ""]
            else:
                out += [f"### 指定測試    結束碼 {test['code']}", test["output"], ""]
    if "card_count" in r:
        out += [f"已儲存 {r['card_count']} 筆附引文的記憶。"]
    if r.get("remaining"):
        out += [f"本次還有 {r['remaining']} 批未分析，請至「專案記憶」補齊。"]
    if r.get("new_cards"):
        out += ["## 變更記憶（驗收後生效）"]
        for c in r["new_cards"]:
            out += [f"- {c['title']}  ·  {c['path']}:{c['line']}", c["detail"], c["quote"], ""]
    if run["state"] == "待套用":
        out += ["尚未寫入專案。請確認「候選修改」的內容，再按「套用並驗收」。"]
    if run["state"] == "待驗收":
        out += ["只會更新本機專案記憶，不會修改工作目錄。"]
    return "\n".join(out).strip()


def full_diff(store, rid, proposal=False):
    run = store.run(rid)
    first = run["source"] if proposal else run["parent"]
    if not first or not run["target"]:
        return ""
    old = store.snapshot(first)
    new = store.snapshot(run["target"])
    return "".join(delta_text(old, new, n) for n in old.delta(new))

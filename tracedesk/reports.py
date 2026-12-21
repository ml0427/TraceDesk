"""Human-readable reports are generated from stored facts, never model HTML."""

from textwrap import indent

from .display_order import path_key
from .disputes import ACTION_STATES, FIX, ITEMS_DONE, describe, display_state, latest_rulings
from .knowledge import delta_text
from .scope_report import counts_text, recorded_scope

OBSERVATION_HEADING = "額外觀察（不阻擋）"


def observation_groups(current_rules):
    """Combine identical observations from current rulings, preserving distinct sources."""
    groups = {}
    for rule in current_rules:
        for item in rule.get("observations", []):
            condition = " ".join(item["condition"].split())
            impact = " ".join(item["impact"].split())
            if not condition or not impact:
                continue
            sources = groups.setdefault((condition, impact), [])
            source = f"出處　{item['path']}\n引文　{item['quote']}"
            if source not in sources:
                sources.append(source)
    return groups


def observation_text(condition, impact):
    return f"觸發條件　{condition}\n影響　{impact}"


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
        f"狀態：{display_state(run['state'])}    {run['updated'][:19].replace('T', ' ')}",
        f"比對方向  {left}  →  {right}",
        usage_text(r),
        "",
    ]
    if scope.get("title"):
        caption = (
            "工作區 HEAD"
            if scope.get("uncommitted")
            else "固定基準"
            if scope.get("pinned")
            else "基準"
        )
        out += [caption + "  " + scope["title"]]
    if prior := r.get("prior_review"):
        out += [f"重新審查  #{prior['id']}  ·  重新讀取工作區，未沿用原裁決"]
        for q in prior["questions"]:
            out.append(f"上次問題  {q['path']}  {q['issue']}")
            out.extend("反證  " + note for note in q["notes"])
    if scope.get("head"):
        out += ["工作分支  " + scope["head"]]
    if scope.get("kind") == "range":
        source = scope.get("branch") or r.get("interval_branch")
        target = scope.get("target_branch")
        if source:
            pair = f"{source}  →  {target}" if target and target != source else source
            out += ["比較分支  " + pair]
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
        if summary := meta.get("summary"):
            origin = "匯入對話摘要共" if meta.get("manual_summary") else "開發 AI 整理"
            out += [
                f"{origin} {summary['total']} 項需求，{len(summary['missing'])} 項缺少引文，{len(summary['short'])} 項僅有短答。"
            ]
            if meta.get("manual_summary") and meta.get("quotes"):
                out += ["使用者原文節錄（依編輯前的摘要順序）", *meta["quotes"], ""]
    elif r.get("handoff", {}).get("summary"):
        out += ["已收到開發 AI 的需求摘要，尚未核對使用者原文。"]
    if run["request"]:
        out += ["## 本次需求", run["request"], ""]
    rules = r.get("shared_rules", [])
    if rules:
        out += [f"本次帶入 {len(rules)} 條共用規範，版本與內容列於文末。", ""]
    if r.get("error"):
        out += ["## 工作中止", r["error"], ""]
    if run["state"] == "已結案" and r.get("closure") == "items":
        out += ["已依逐項複核結果結案。各項裁決只適用於各自複核的版本，未重新審查整份變更。", ""]
    elif run["state"] == ITEMS_DONE:
        out += [
            "逐項複核完成，可確認結案。結案只記錄本次處理結果，不更新專案記憶與待核對提交。",
            "",
        ]
    elif r.get("reason"):
        out += [r["reason"], ""]
    if run["target"]:
        manifest = store.manifest(run["target"])
        if any(rule.get("action") == FIX for rule in r.get("rulings", [])):
            out += [
                f"整份審查使用快照 #{run['target']}。",
                "單項複核只核對選取的問題，未重新審查完整提交範圍。各次快照見爭議處理紀錄。"
                if run["mode"] == "審查提交"
                else "單項複核只核對選取的問題，未重新審查整份工作區。各次快照見爭議處理紀錄。",
                "",
            ]
        out += [
            "## 範圍",
            f"快照 {manifest['sig'][:12]}   ·   {len(manifest['files']):,} 個文字檔，排除 {len(manifest['skipped']):,} 個項目。",
        ]
        if coverage := recorded_scope(store, run):
            out += [counts_text(coverage)]
        elif "changes" in r:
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
    latest = latest_rulings(r.get("rulings", []))
    if latest:
        out.append("## 每項意見目前的處理結果")
        for rule in latest.values():
            place = f"{rule['file']}:{rule['line']}" if rule.get("file") else "批次摘要"
            out.append(f"【{rule['outcome']}】 {place}　{rule['issue']}")
        out.append("")
    if observations := observation_groups(latest.values()):
        out += ["## " + OBSERVATION_HEADING, ""]
        for subject, sources in observations.items():
            # Keep quoted code literal in the exported Markdown as well as the plain-text view.
            out += [indent("\n".join([observation_text(*subject), *sources]), "    "), ""]
    labels = {"PASS": "通過", "BLOCK": "需修正", "UNCERTAIN": "待確認"}
    for rd in r.get("rounds", []):
        out += [f"## 第 {rd['number']} 輪" + ("（原審查）" if latest else "")]
        if rd.get("summary"):
            out += ["實作摘要", rd["summary"], ""]
        for c in rd["checks"]:
            out += [
                f"### {c['role']}    {labels[c['verdict']]}  ·  {c['origin']}  ·  第 {c['part']} 批",
                c["summary"],
                "",
            ]
            for limitation in c.get("limitations", []):
                out += ["查證範圍　" + limitation, ""]
            if c.get("resolved"):
                out.append("本批原有意見已處理。" if c.get("cleared") else "此批仍有未解決項目。")
            for f in c["findings"]:
                out += [
                    f"【{f['level']}】 {f['path']}:{f['line']}",
                    f["issue"],
                    *(
                        title + "　" + f[key]
                        for title, key in (
                            ("原本", "before"),
                            ("現在", "after"),
                            ("需要確認", "question"),
                            ("處理方式", "action"),
                            ("初審查證目標", "reference_request"),
                        )
                        if f.get(key)
                    ),
                    "依據：" + f["evidence"],
                    "建議：" + f["fix"],
                    "",
                ]
        if initial := rd.get("initial_test"):
            out += [f"### 裁決前測試    結束碼 {initial['code']}", initial["output"], ""]
        if test := rd.get("test"):
            out += [f"### 原審查指定測試    結束碼 {test['code']}", test["output"], ""]
    if r.get("rulings"):
        out.append("## 爭議處理紀錄（保留上方原判）")
        for i, rule in enumerate(r["rulings"], 1):
            out.extend([f"第 {i} 筆紀錄", describe(rule), ""])
            if example := rule.get("counterexample"):
                out.append(indent("維持原判的反例　" + example, "    "))
                if requirement := rule.get("requirement"):
                    out.append(indent("原需求或規範　" + requirement, "    "))
                out.append("")
    if "card_count" in r:
        out += [f"已儲存 {r['card_count']} 筆附引文的記憶。"]
    if r.get("remaining"):
        out += [f"本次還有 {r['remaining']} 批未分析，請至「專案記憶」補齊。"]
    if r.get("new_cards"):
        out += ["## 舊版變更記憶（歷史紀錄）"]
        for c in r["new_cards"]:
            out += [f"- {c['title']}  ·  {c['path']}:{c['line']}", c["detail"], c["quote"], ""]
    if run["state"] in ("待套用", "待驗收") or (not scope and r.get("rounds")):
        if run["mode"] == "審查變更" and run["state"] in ACTION_STATES and r.get("policy"):
            out += ["舊版唯讀審查。基準、檔案與規範相符時可繼續複核。"]
        else:
            out += ["舊版審查紀錄僅供查閱。可用目前工作區重新審查。"]
    if run["state"] == "待結案":
        out += ["結案只會記錄審查結果，不會移動基準或寫入專案。"]
    if rules:
        out += ["", "## 共用規範（建立任務時的版本）", ""]
        for rule in rules:
            out += [
                f"#{rule['id']} v{rule['version']}　{rule['category']}  ·  {rule['title']}　【{rule['severity']}】",
                "適用條件  " + rule["condition"],
                "規範內容  " + rule["rule"],
                "建議寫法  " + rule["suggestion"],
                "來源依據  " + rule["source"],
                "",
            ]
    return "\n".join(out).strip()


def full_diff(store, rid, proposal=False):
    run = store.run(rid)
    first = run["source"] if proposal else run["parent"]
    if not first or not run["target"]:
        return ""
    old = store.snapshot(first)
    new = store.snapshot(run["target"])
    return "".join(delta_text(old, new, n) for n in sorted(old.delta(new), key=path_key))

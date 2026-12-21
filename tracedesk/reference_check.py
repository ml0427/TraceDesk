"""Resolve a code-search question before publishing the initial review."""

import re

from .activity import Activity, concern, lookup_focus, path_list, question
from .knowledge import HEADER, STR, enum, obj
from .method_context import method_names
from .references import CALL, COMMAND, DECLARATION, DISPATCHERS, METHOD_REFERENCE, finding_names
from .review_evidence import (
    defining_paths,
    finding_diff,
    linked_implementation,
    referenced,
    source_context,
)
from .store import dump

REFERENCE_DECISION = obj(
    outcome=enum("疑慮排除", "確認問題", "待確認"),
    reason=STR,
    path=STR,
    quote=STR,
    issue=STR,
    action=STR,
    question=STR,
)

IMPLEMENTATION_DECISION = obj(
    outcome=enum("疑慮排除", "確認問題", "業務選擇", "查證受限"),
    reason=STR,
    path=STR,
    quote=STR,
    issue=STR,
    action=STR,
    question=STR,
)

_CODE = re.compile(
    r"原始碼|程式碼|實作|收件|綁定|DTO\b|呼叫鏈|驗證規則|方法內容|欄位定義|資料流|程式節錄|程式片段|使用清單|編譯結果|測試結果|補查|循跡查",
    re.I,
)

# A free-form decision may mention source code or callers. Only an entire
# technical request can override the question field's business meaning.
_LOOKUP = re.compile(
    r"(?:請)?(?:提供|列出|查詢|補查|搜尋|核對|查看|檢視|盤點)"
    r"(?:完整|相關|所有|其他|目前|原有|現有|該|這個|的|\s)*"
    r"(?:呼叫端|呼叫點|引用|使用|方法|函式|原始碼|程式碼|實作|欄位定義|資料流|測試結果)"
    r"(?:位置|處|清單|列表|程式碼|實作|內容)?"
    r"|(?:請)?(?:核對|檢視|補查|查看)(?:目前|現有|既有)?"
    r"(?:實作|程式碼|方法內容|欄位定義|驗證規則|資料流)(?:是否|有無)"
    r"(?:已|仍|包含|處理|檢查|驗證|呼叫|傳遞|回傳|使用|寫入|讀取)[^，,。！？?!；;\n]{1,80}"
    r"|(?:還有|仍有|有)?哪些(?:其他)?(?:呼叫端|呼叫點|引用處|使用處)"
    r"|(?:其他|哪些|別的)?(?:功能|模組|檔案|程式)是否(?:仍|還)?(?:在)?(?:使用|呼叫|引用)"
    r"(?:原本的|原有|舊|這個|該)?(?:方法|函式|命令|介面)"
    r"|(?:please\s+)?(?:list|find|show|check)\s+(?:all\s+)?(?:callers|call sites|references|usages)",
    re.I,
)


def _lookup_request(text):
    return bool(_LOOKUP.fullmatch(text.strip().rstrip("。？.?")))


def _decision(finding, answer, evidence):
    """Keep the human question even if the model left the supporting details incomplete."""
    action = answer["action"].strip()
    if not action or _lookup_request(action):
        action = "請確認預期行為。"
    return finding | dict(
        level="待確認",
        question=answer["question"].strip(),
        issue=answer["issue"].strip() or finding["issue"],
        action=action,
        fix=action,
        evidence=evidence,
        reference_only=False,
    )


def implementation_question(finding):
    """Recognise old source lookups too, but keep product decisions actionable."""
    if finding.get("level") == "待查實作":
        return True
    if finding.get("level") != "待確認":
        return False
    question = finding.get("question", "").strip()
    if question:
        return _lookup_request(question) and bool(_CODE.search(question))
    return any(_CODE.search(finding.get(k, "")) for k in ("action", "fix", "evidence"))


def _implementation(pipe, finding, lookup, guides, role, part, index, activity):
    old, new = lookup.snapshots
    path = finding["path"]
    query = "\n".join(
        finding.get(k, "") for k in ("evidence", "issue", "question", "action", "fix")
    )
    paths = [
        path,
        *sorted(
            (set(referenced(new.files, query)) | defining_paths(new, method_names(query))) - {path}
        ),
    ]
    # Bind statements to the exact frozen scope, never the live workspace.
    _, linked = linked_implementation(new, finding, paths, query)
    ordered = list(dict.fromkeys([*paths, *linked]))
    activity.scope = "候選檔案（不代表已逐檔查閱）　" + path_list(ordered)
    pipe.log(f"補查實作  ·  {role}  ·  第 {part} 批第 {index} 項")
    before = source_context(old, ordered, query, 12000, compare=new, finding=finding)
    prompt = "\n".join(
        [
            HEADER,
            """只核對這一項，不審其他功能。沿著輸入、型別宣告、方法呼叫與實際取值確認行為。
只在已確認哪項操作會產生具體錯誤時回確認問題，issue 和 action 用白話指出影響與處理方式。已從程式確認疑慮不成立則回疑慮排除。
若已核實行為不同，只有使用者能決定哪種行為才正確，回業務選擇，question 只寫一個明確業務問題。
以上三種結果須附待審查版本的 path 和逐字 quote。不能確認且未發現具體錯誤時回查證受限，只在 reason 紀錄檢查範圍。不要要求使用者補程式碼、測試或反證。""",
            "修改方向",
            pipe.request or "未提供",
            guides,
            role,
            dump(finding),
            finding_diff(old, new, finding),
            "改動前",
            before,
            "待審查版本的相關實作",
        ]
    )
    room = min(50000, 114000 - len(prompt))
    if room < 6000:
        return None, "", "本項相關實作超出可查證範圍。"
    body = source_context(new, ordered, query, room, finding=finding)
    activity.scope += (
        f"。只核對提供的節錄，改動前 {len(before):,} 字、待審查版本 {len(body):,} 字（含標題）。"
    )
    ans = pipe.ask(
        prompt + "\n" + body, IMPLEMENTATION_DECISION, f"implementation:{part}:{role}:{index}"
    )
    outcome = ans["outcome"]
    reason = ans["reason"].strip()
    target, quote = ans["path"], ans["quote"].strip()
    if outcome == "查證受限":
        return None, "", reason or "索引內無法核實完整流程。"
    business = outcome == "業務選擇"
    if business and (not ans["question"].strip() or _lookup_request(ans["question"])):
        return None, "", reason or "補查未提供需要確認的業務問題。"
    if not (
        reason
        and target in ordered
        and quote
        and quote in body
        and quote in new.files.get(target, "")
    ):
        # Never silently dismiss a reported regression on malformed output.
        if outcome == "確認問題":
            return _insufficient(finding, "補查指出具體問題，但無法對應到相關原文。"), "", ""
        if business:
            return _decision(finding, ans, "證據不足，補查引文或理由無法核對。"), "", ""
        return None, "", "補查結論無法在本次原文核對，未判為已驗證。"
    fact = f"{reason}（{target}，{quote}）"
    source = new.files[target]
    if source.count(quote) == 1:
        at = source.count("\n", 0, source.index(quote)) + 1
        activity.scope += f"\n引文位置　{target} 第 {at} 行。"
    if outcome == "疑慮排除":
        return None, fact, ""
    if business:
        return _decision(finding, ans, fact), "", ""
    action = ans["action"].strip()
    if not ans["issue"].strip() or not action:
        return _insufficient(finding, reason), "", ""
    return (
        finding
        | dict(
            level="阻擋",
            issue=ans["issue"],
            action=action,
            question="",
            fix=action,
            evidence=fact,
        ),
        "",
        "",
    )


# The dedicated level is the primary signal. Also catch a request for a list of
# callers which a reviewer mistakenly put in a user-facing question.
_CALLERS = re.compile(
    r"引用(?:處|點|位置|清單|關係)|使用(?:處|清單|位置)|"
    r"(?:其他|別的|哪些|還有).{0,22}(?:呼叫|引用)|"
    r"(?:搜尋|盤點|列出|提供|核對|查詢|確認是否|仍有|是否仍).{0,18}(?:引用|呼叫)|"
    r"\b(?:callers?|call sites?|usages?|references?)\b",
    re.I,
)


def _asks_for_callers(finding):
    fields = [finding.get(k, "").strip() for k in ("question", "action")]
    return all(not text or _lookup_request(text) for text in fields) and any(
        _CALLERS.search(text) for text in fields
    )


def references_requested(text):
    return bool(
        _CALLERS.search(text)
        or re.search(
            r"引用|呼叫|匯入|函式參照|方法參照|可見範圍|使用位置|使用處|使用點|識別字|跨檔|命令字串|"
            r"索引統計|零命中|call sites?|usages?|references?",
            text,
            re.I,
        )
    )


def missing_references(answer):
    return answer["outcome"] in ("證據不足", "查證受限") and references_requested(answer["reason"])


def _reference_question(finding):
    if finding["level"] == "待查引用":
        return True
    if finding["level"] != "待確認":
        return False
    if not _asks_for_callers(finding):
        # Older reports may put the missing call-site evidence only in the diagnosis.
        return bool(
            not finding.get("question")
            and references_requested(finding["evidence"])
            and re.search(r"未列出|未提供|無法確認|缺少|尚未確認|證據不足", finding["evidence"])
        )
    # A business question about a usage list is not necessarily about source code.
    technical = finding["evidence"] + "\n" + finding["fix"]
    return bool(re.search(r"呼叫端|呼叫點|函式|方法|識別字|原始碼|[\w$]+\s*\(", technical))


_NO_TARGET = "無法在問題位置辨識要查的識別字。"
_NO_FIX = "索引內的靜態證據不足以確定影響，未據此要求修改。"
_NO_ACTION = "目前尚未確認實際影響，未要求修改程式。"


def source_lookup(finding):
    """Only a source-coverage question may close as limited, never a verified defect."""
    if (
        not finding.get("path")
        or finding.get("level") == "阻擋"
        or finding.get("question", "").strip()
    ):
        return False
    if "reference_only" in finding:
        return finding["level"] == "待確認" and finding["reference_only"] is True
    # Older tasks discarded the original lookup type. Recognize only the exact
    # diagnostic emitted before a reference scan could start, not free-form prose.
    legacy = (
        finding.get("level") == "待確認"
        and not finding.get("question")
        and finding.get("evidence") == _NO_TARGET
        and finding.get("fix") == _NO_FIX
        and finding.get("action") == _NO_ACTION
    )
    return legacy or implementation_question(finding)


def _insufficient(finding, reason, *, reference_only=False):
    """Do not throw away a concern, or bounce the same source search back to the user."""
    return finding | dict(
        level="待確認",
        evidence=reason,
        fix=_NO_FIX,
        question="",
        action=_NO_ACTION,
        reference_only=reference_only,
    )


def _proof(search, excerpts, target, quote, outcome):
    """A name alone proves neither a call nor a matching signature."""
    before, after = search.results
    if not quote or re.fullmatch(r"[\w$]+", quote):
        return None
    for line, text, name, kind in excerpts.get((1, target), ()):
        if quote not in text or (name not in re.findall(r"[\w$]+", quote) and kind != COMMAND):
            continue
        if kind == COMMAND and not search.command_quote(target, name, quote):
            continue
        if (
            kind == CALL
            and name in DISPATCHERS
            and len(after) > 1
            and not before[name].counts[DECLARATION]
            and not after[name].counts[DECLARATION]
        ):
            # The transport itself may have been extracted from invoke('name').
            # It cannot independently establish which service is dispatched.
            continue
        if kind == DECLARATION:
            if outcome == "確認問題" or any(
                v.counts[CALL] or v.counts[METHOD_REFERENCE] or v.counts[COMMAND]
                for v in after.values()
            ):
                continue
        return f"{target}:{line}"
    if outcome == "疑慮排除":
        # A fully deleted symbol may have no candidate line to quote.
        for line, text, name, kind in excerpts.get((0, target), ()):
            if (
                kind == DECLARATION
                and quote in text
                and name in re.findall(r"[\w$]+", quote)
                and after[name].counts.total() == after[name].extended_names
                and before[name].counts[DECLARATION]
            ):
                status = (
                    "待審查版本只在不同命令的固定前綴出現"
                    if after[name].extended_names
                    else "待審查版本無此名稱"
                )
                return f"改動前 {target}:{line}，{status}"
    return None


def _one(pipe, finding, lookup, guides, role, part, index, activity):
    old, new = lookup.snapshots
    path = finding["path"]
    names = finding_names(old, new, finding)
    if not names:
        return _insufficient(finding, _NO_TARGET, reference_only=True), ""
    pipe.log(f"補查引用  ·  {role}  ·  第 {part} 批第 {index} 項")
    search = lookup.select(names, pipe.control.check)
    excerpts = {}
    report = search.render(24000, main=path, excerpts=excerpts)
    activity.scope = "\n".join(
        [
            activity.scope,
            *(
                f"{name}　改動前 {before.summary()}\n待審查版本 {search.results[1][name].summary()}"
                for name, before in list(search.results[0].items())[:8]
            ),
        ]
    )
    if len(names) > 8:
        activity.scope += f"\n另有 {len(names) - 8} 個名稱未列出統計。"
    prompt = "\n".join(
        [
            HEADER,
            """只查證這一項引用疑問，勿重做整批審查。先核對新舊宣告、接收者、參數、呼叫端及方法參照。
若原呼叫端已同步調整、無殘留用法，不因臆測的索引外使用者或未編譯而保留疑問。不得把同名、註解或字串直接當成實際使用。
跨語言命令或事件可能透過字串呼叫。核對實際派送位置、註冊與封裝，區分測試、說明文字及正式程式。
疑慮排除或確認問題都要提供待審查版本查證節錄中的 path 及逐字 quote。引述具體呼叫或方法參照，不能只列名稱。確認問題時在 reason 指出哪一處實際用法會受影響及原因。
新版無呼叫時可引述新版宣告。若方法整個刪除且新版名稱零命中，或僅命中確定不同的命令前綴，可引述改動前的宣告。
不能只憑派送函式名稱或命令的一部分判定仍有呼叫。含變數的拼接若無法確認完整命令，請說明查證限制。
證據不足時回待確認並在 reason 指出具體限制。不得要求使用者找呼叫端、列清單或執行測試。不得假稱已編譯。
issue 和 action 分別用一句白話交代影響和必要行動。question 僅用來詢問無法由程式判斷的業務意圖。無須填寫的欄位留空。""",
            "原始需求",
            pipe.request or "未提供",
            guides,
            role,
            "本項待查意見",
            dump(finding),
            finding_diff(old, new, finding),
            report,
        ]
    )
    if len(prompt) > 115000:
        return _insufficient(finding, "本項所需的規範與查證內容過長，無法安全完整核對。"), ""
    answer = pipe.ask(prompt, REFERENCE_DECISION, f"references:{part}:{role}:{index}")
    reason = answer["reason"].strip()
    outcome = answer["outcome"]
    if (
        outcome == "待確認"
        and answer["question"].strip()
        and not _lookup_request(answer["question"])
    ):
        return _decision(finding, answer, reason or "證據不足，引用補查未提供可核對的理由。"), ""
    if not reason:
        return _insufficient(finding, "引用補查未提供可核對的理由。"), ""
    target, quote = answer["path"], answer["quote"].strip()
    coverage_only = outcome == "待確認" and (
        _asks_for_callers(answer)
        or (not answer["question"].strip() and not answer["action"].strip())
    )
    if outcome == "疑慮排除" or coverage_only:
        # A use survived while all declarations vanished. Do not silently accept
        # an unrelated quote about the replacement in lieu of resolving that use.
        before, after = search.results
        for name in names:
            previous, current = before[name], after[name]
            counts = current.counts
            if (
                previous.counts[DECLARATION]
                and not counts[DECLARATION]
                and (counts[CALL] or counts[METHOD_REFERENCE] or counts[COMMAND])
            ):
                return _insufficient(
                    finding, f"{name} 的宣告已移除，仍有呼叫形式、命令字串或方法參照待釐清。"
                ), ""
            if (
                previous.counts[DECLARATION] == counts[DECLARATION] == 1
                and current.arities.get(DECLARATION)
                and (previous.arities.get(DECLARATION, set()) & current.arities.get(CALL, set()))
                - current.arities[DECLARATION]
            ):
                return _insufficient(
                    finding,
                    f"{name} 的參數數量已改變，仍有同名呼叫沿用原參數數量，無法確認相容性。",
                ), ""
    if outcome == "待確認":
        if _asks_for_callers(answer):
            return _insufficient(finding, reason, reference_only=True), ""
        return finding | dict(
            level="待確認",
            issue=answer["issue"].strip() or finding["issue"],
            evidence=reason,
            question=answer["question"],
            action=answer["action"],
            fix=answer["action"].strip() or "靜態查證仍有限制，尚未確認錯誤。",
            reference_only=coverage_only,
        ), ""
    location = _proof(search, excerpts, target, quote, outcome)
    if not location:
        return _insufficient(finding, "引用補查的引文無法在提供的相關原文中核對。"), ""
    fact = f"{reason}（{location}，{quote}）"
    if outcome == "疑慮排除":
        return None, fact
    if not answer["issue"].strip() or not answer["action"].strip():
        return _insufficient(finding, reason), ""
    return finding | dict(
        level="阻擋",
        issue=answer["issue"],
        evidence=fact,
        action=answer["action"],
        fix=answer["action"],
        question="",
    ), ""


def _finish(activity, updated, proof, limitation, key):
    if limitation:
        activity.finish("查證受限", limitation)
    elif updated:
        outcome = "需修正" if updated["level"] == "阻擋" else "待確認"
        activity.finish(outcome, updated["evidence"], key=key)
    else:
        activity.finish("已排除", proof)


def check_references(pipe, check, paths, lookup, guides, role, part, total):
    """Bound follow-ups to one lookup of each kind, preserving the cached first pass."""
    kept, resolved, limitations = [], [], []
    touched = False
    for index, finding in enumerate(check["findings"], 1):
        code_lookup = implementation_question(finding)
        if not code_lookup and not _reference_question(finding):
            kept.append(finding)
            continue
        was_reference = not code_lookup
        touched = True
        path = finding["path"]
        if (
            path not in paths
            or not 1
            <= finding["line"]
            <= max(len(snap.files.get(path, "").splitlines()) for snap in lookup.snapshots)
            or not finding["issue"].strip()
            or not finding["evidence"].strip()
        ):
            # Let the standard location and evidence checks handle invalid replies.
            kept.append(finding | {"level": "待確認"})
            continue
        # Only retained findings get positional dispute keys. The source index
        # may differ from that position when a previous concern was ruled out.
        rd = pipe.r["rounds"][-1]
        key = f"{rd['number']}.{len(rd['checks'])}.{len(kept)}"
        target = dict(
            title=question(finding),
            path=path,
            line=finding["line"],
            role=role,
            part=part,
            total=total,
            detail=concern(finding),
        )
        updated, limitation = finding, ""
        if not code_lookup:
            pipe.control.boundary()
            old, new = lookup.snapshots
            activity = Activity(
                pipe,
                "補查引用",
                focus=lookup_focus(finding),
                scope=f"可查範圍含未改動檔案，改動前 {len(old.files)} 檔、待審查版本 {len(new.files)} 檔。原文僅節錄部分位置。",
                **target,
            )
            updated, proof = _one(pipe, finding, lookup, guides, role, part, index, activity)
            code_lookup = (
                updated
                and implementation_question(updated)
                and updated["action"]
                and _CODE.search(updated["action"])
            )
            _finish(activity, updated, proof, "", "" if code_lookup else key)
            target.update(goal=activity.goal)
        if code_lookup:
            pipe.control.boundary()
            activity = Activity(
                pipe,
                "補查實作",
                focus=lookup_focus(updated, implementation=True),
                **target,
            )
            updated, proof, limitation = _implementation(
                pipe, updated, lookup, guides, role, part, index, activity
            )
            _finish(activity, updated, proof, limitation, key)
        if limitation:
            limitations.append(f"{path}:{finding['line']}　{limitation}")
            continue
        if updated:
            if was_reference:
                # Keep the original targets separate from the follow-up's diagnosis.
                updated["reference_request"] = "\n".join(
                    dict.fromkeys(
                        finding[k]
                        for k in ("evidence", "fix", "issue", "question", "action")
                        if finding.get(k)
                    )
                )
            kept.append(updated)
        else:
            resolved.append(proof)
    if not touched:
        return check
    levels = {f["level"] for f in kept}
    verdict = "BLOCK" if "阻擋" in levels else "UNCERTAIN" if "待確認" in levels else "PASS"
    summary = [f"補查已排除疑慮　{fact}" for fact in resolved]
    if limitations:
        summary.append("部分實作無法完整核實，已記錄查證範圍，未據此判定錯誤。")
    summary.extend(f["issue"] for f in kept)
    return check | dict(
        verdict=verdict,
        findings=kept,
        limitations=limitations,
        summary="\n".join(summary) or check["summary"],
        reader=check["reader"] | {"concern": ""},
    )

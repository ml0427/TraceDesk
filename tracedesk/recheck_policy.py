"""Shared checks for one original finding. Separate observations never change its state."""

from .knowledge import STR, applicable_guides, array, enum, obj

RECHECK_GUIDE = """先以原審查意見中的觸發條件、預期行為及實際影響界定這一項，核對原情境能否重現。
從原始需求、使用者原話與同項補充釐清對象和必要前提，再用當時原文核對其含義，用本次指定版本查證實際行為。
先核對原情境的完整執行路徑，包括在使用者操作前已完成的處理。缺少原本必要前提的情境不能作為反例，也不能單憑它判為證據不足。
若仍有不同解讀，指出哪個未解的差異會改變原情境的結果。使用者聲稱完成或要求通過不能取代原文查證。
先前裁決只供追查，不能把後來提出的假設、新的驗收條件或建議寫法當作原需求。
reason 先用白話交代原情境的判斷和原因，只談本項。維持原判須符合以下其中一種情況。
「原條件重現」須在原輸入與使用規模下仍可達到相同錯誤，實作細節可以不同。
「違反同一明文要求」適用於觸發條件有變，但同一項原始要求明確涵蓋此情境且仍受違反。
這時 requirement 必須逐字引用原始需求、手動規範或適用的必要規範中涵蓋該條件的完整語句。
請核對規範的適用條件。一般性的功能要求不能自行擴張為無上限的規模或永久保證。
不得用初審意見、反證、先前裁決或自己的推論當成明文要求。其他情況 requirement 留空。
以上兩種 basis 都須填 counterexample，交代具體輸入或操作、可達路徑及實際影響，
並用 path 和 quote 提供本次核對版本的檔名及逐字原文。反例須能支持原風險的嚴重程度。
若原問題已排除，basis 填「原問題已排除」，依本次任務回覆對應的解除結果。無法核實則填「尚未釐清」。
這兩種情況 counterexample 留空。不能只因未找到反例就宣稱已修正。
另有不同觸發條件、機制或負載才出現的風險時，先考慮正常使用規模、可達性和實際影響。
超出原情境且無同一明文要求涵蓋的風險，只列在 observations，不能繼續阻擋原問題。
原情境成立時，即使罕見仍要據實判斷。不得只因錯誤表象相同就視為同一反例。
每筆額外觀察以白話填寫 condition 觸發條件、impact 實際影響，附本次版本 path 和 quote 原文。
不另找其他問題，沒有額外觀察就回空陣列。"""


def decision_schema(*outcomes):
    return obj(
        outcome=enum(*outcomes),
        reason=STR,
        path=STR,
        quote=STR,
        basis=enum("原條件重現", "違反同一明文要求", "原問題已排除", "尚未釐清"),
        counterexample=STR,
        requirement=STR,
        observations=array(obj(condition=STR, impact=STR, path=STR, quote=STR)),
    )


def original_requirements(pipe, snap, paths):
    """Only the request and rules can justify a broader trigger, never model history."""
    yield pipe.request
    yield pipe.opts["rules"]
    for rule in pipe.r.get("shared_rules", []):
        if rule["severity"] == "阻擋":
            yield rule["rule"]
    for _, text in applicable_guides(snap, paths):
        yield text


def checked_decision(answer, *, cited, requirements, removed=False):
    """Require evidence for both keeping and closing a finding, never infer a pass."""
    observations = [
        item
        for item in answer["observations"]
        if item["condition"].strip()
        and item["impact"].strip()
        and cited(item["path"], item["quote"])
    ]

    def uncertain(reason):
        return dict(outcome="證據不足", reason=reason, path="", quote="", observations=observations)

    outcome = answer["outcome"]
    basis = answer["basis"]
    if not answer["reason"].strip():
        return uncertain("複核未說明原問題的判斷依據，尚待確認。")
    if outcome in ("仍有問題", "原判成立"):
        if basis not in ("原條件重現", "違反同一明文要求") or not answer["counterexample"].strip():
            return uncertain("未提出能重現原問題或違反同一要求的具體反例。")
        if basis == "違反同一明文要求":
            quote = answer["requirement"].strip()
            if not quote or not any(quote in source for source in requirements if source):
                return uncertain("無法在原需求或適用規範中核對新情境的要求，原問題尚待確認。")
        else:
            answer = answer | {"requirement": ""}
        if not cited(answer["path"], answer["quote"]):
            return uncertain("無法從本次程式原文核對反例，尚未確認原判。")
        return answer | {"observations": observations}
    if outcome in ("確認誤判", "已修正", "已釐清"):
        if basis != "原問題已排除" or answer["counterexample"].strip():
            return uncertain("複核結論與原問題的判斷依據不一致，尚待確認。")
        if not (removed or cited(answer["path"], answer["quote"])):
            return uncertain("找不到可核對的程式原文，這項問題仍保留。")
    elif not cited(answer["path"], answer["quote"]):
        answer = answer | {"path": "", "quote": ""}
    return answer | {"observations": observations, "counterexample": "", "requirement": ""}

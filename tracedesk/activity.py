"""User-facing milestones from a run. Never reconstruct a past goal from a later answer."""

import re
from pathlib import PurePosixPath

from .method_context import method_names
from .store import now


def compact(text, limit=160):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def check_question(finding):
    """Old reviews sometimes asked the person to do the source lookup."""
    ask = " ".join(finding.get("question", "").split())
    if not 6 <= len(ask) <= 100 or re.search(r"請提供|請列出|能否提供|可否提供", ask):
        return ""
    return ask


def question(finding):
    issue = " ".join(finding["issue"].split())
    if not issue:
        return "原本的疑慮成立嗎？"
    if len(issue) > 90:
        if ask := check_question(finding):
            return ask
        # Keep the complete wording in the detail view. Clipping an assertion
        # and appending a question mark can reverse the intended meaning.
        return f"待核對　{issue}"
    if issue.endswith(("？", "?")):
        return issue
    issue = issue.rstrip("。！!")
    if "是否" in issue or issue.endswith(("嗎", "呢")):
        return issue + "？"
    return issue + "嗎？"


def lookup_focus(finding, *, implementation=False):
    methods = "、".join(method_names(finding["evidence"])[:3])
    subject = f" {methods} 的" if methods else ""
    action = (
        f"核對{subject}輸入條件與後續處理。"
        if implementation
        else f"比對{subject}新舊宣告與呼叫端。"
    )
    ask = check_question(finding)
    if ask and ask != question(finding):
        return f"{ask}　{action}"
    return action


def concern(finding):
    # When a short question stands in for a long issue, retain the original
    # impact and evidence even if the lookup later clears that finding.
    issue, evidence = finding["issue"], finding["evidence"]
    if len(issue) > 90 and check_question(finding):
        return issue + "\n" + evidence
    return evidence


def path_list(paths, limit=8):
    shown = "、".join(paths[:limit])
    return shown if len(paths) <= limit else f"{shown} 等 {len(paths)} 個檔案"


class Activity:
    """Start and finish are independent facts, saved at normal pipeline checkpoints."""

    def __init__(
        self,
        pipe,
        stage,
        title,
        *,
        detail="",
        focus="",
        path="",
        line=0,
        role="",
        part=0,
        total=0,
        key="",
        goal="",
        scope="",
    ):
        self.pipe = pipe
        self.scope = scope
        self.goal = goal or str(len(pipe.r.get("activity", [])) + 1)
        self.start = dict(
            stamp=now(),
            attempt=pipe.attempt,
            goal=self.goal,
            stage=stage,
            title=title,
            detail=detail,
            focus=focus,
            path=path,
            line=line,
            role=role,
            part=part,
            total=total,
            key=key,
            scope=scope,
            outcome="",
            result="",
        )
        self._publish(self.start)

    def _publish(self, event):
        self.pipe.r.setdefault("activity", []).append(event)
        self.pipe.emit("activity", event.copy())

    def finish(self, outcome, result, *, key=None):
        self._publish(
            self.start
            | dict(
                stamp=now(),
                outcome=outcome,
                result=result,
                key=self.start["key"] if key is None else key,
                scope=self.scope,
            )
        )


def review_batch(pipe, role, part, total, paths):
    logic = role == "邏輯審查"
    name = PurePosixPath(paths[0]).name
    if len(paths) > 1:
        name += f" 等 {len(paths)} 個檔案"
    aim = "是否影響原有行為" if logic else "是否符合專案慣例"
    request = pipe.request.strip()
    if not pipe.r.get("imported") and "\n" not in request and 1 <= len(request) <= 45:
        focus = f"對照需求「{request}」核對本批差異與相關節錄。"
    else:
        focus = "檢查本批差異與相關節錄　" + path_list(paths, 3)
    return Activity(
        pipe,
        "初審",
        f"{name} 的變更{aim}？",
        detail="核對操作條件、邊界與錯誤處理。" if logic else "核對同類實作、共用方法與專案規範。",
        focus=focus,
        path=paths[0] if len(paths) == 1 else "",
        role=role,
        part=part,
        total=total,
        scope="本批差異　" + path_list(paths),
    )


def batch_result(check):
    # The review summary can begin with an unrelated, already dismissed concern.
    # Keep the first visible reason consistent with the batch's actual verdict.
    verdict = check["verdict"]
    if verdict != "PASS":
        blocked = [f["issue"] for f in check["findings"] if f["level"] == "阻擋"]
        waiting = [f["issue"] for f in check["findings"] if f["level"] == "待確認"]
        issues = blocked if verdict == "BLOCK" else waiting
        if issues:
            counts = []
            if blocked:
                counts.append(f"{len(blocked)} 則需修正")
            if waiting:
                counts.append(f"{len(waiting)} 則待確認")
            return compact("，".join(counts) + " · " + "　".join(issues), 450)
    elif limits := check.get("limitations"):
        return compact(
            f"本批有 {len(limits)} 項查證受限，未據此判定錯誤。　" + "　".join(limits), 450
        )
    return compact(check["summary"], 450)


def review_item(pipe, stage, key, check, finding, focus):
    # Follow-up decisions are separate actions on the same numbered concern.
    title = next(
        (
            event["title"]
            for event in pipe.r.get("activity", [])
            if event["attempt"] == pipe.attempt and event["key"] == key
        ),
        "",
    )
    return Activity(
        pipe,
        stage,
        title or finding.get("question") or finding["issue"],
        detail=concern(finding),
        focus=focus,
        path=finding["path"],
        line=finding["line"],
        role=check["role"],
        key=key,
    )

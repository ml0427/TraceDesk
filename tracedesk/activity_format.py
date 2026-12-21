"""Plain-text locations and progress details shared by the desktop and saved history."""

from .brief import selected_comparison, version


def comparison(scope, *, branch=True):
    if not scope:
        return ""
    if scope.get("first_review"):
        return selected_comparison(scope) if branch else "空白起點 → 第一版工作區"
    if branch and (pair := selected_comparison(scope)):
        return pair
    if scope.get("kind") == "range":
        left, right = version(scope.get("left", "")), version(scope.get("right", ""))
        if scope.get("target_branch") or not left or not right or left == right:
            left, right = scope.get("base", "")[:9], scope.get("end", "")[:9]
        prefix = f"{scope.get('branch', '')}    " if branch else ""
        return f"{prefix}{left} → {right}".strip()
    base = (scope.get("base") or "")[:9]
    left = scope.get("left") or scope.get("branch", "")
    if scope.get("uncommitted"):
        left = "HEAD"
    elif scope.get("pinned"):
        left = "固定基準"
    return " → ".join(filter(None, (f"{left} {base}".strip(), scope.get("right"))))


def position(record):
    if not record.get("path"):
        return ""
    suffix = f"  ·  第 {record['line']} 行" if record.get("line") else ""
    return record["path"] + suffix


def event_text(event):
    stamp = event["stamp"][:19].replace("T", " ")
    batch = f"第 {event['part']} 批" if event.get("part") else ""
    if batch and event.get("total"):
        batch += f"，共 {event['total']} 批"
    heading = "  ·  ".join(
        filter(
            None, [stamp, event.get("role"), batch, event["stage"], event.get("outcome") or "開始"]
        )
    )
    rows = [heading, event.get("title") or "未記錄目標"]
    for caption, value in (
        ("核對位置", position(event)),
        ("查證說明", event.get("detail")),
        ("查證重點", event.get("focus")),
        ("實際範圍", event.get("scope")),
        ("結果", event.get("result")),
    ):
        if value:
            rows.append(f"{caption}　{value}")
    return "\n".join(rows)

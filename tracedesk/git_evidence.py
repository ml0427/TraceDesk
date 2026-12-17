"""Read-only Git evidence for one review. Never return file contents or Git errors."""

import re

from .baseline import project_ref, verify_branch
from .changes import project_root
from .files import SECRET, Problem, git, safe_name


def _facts(p, scope, paths):
    if not scope or scope.get("kind") != "workspace" or scope.get("unrelated"):
        return {}
    if not scope.get("head") or not scope.get("branch") or project_ref(scope) != p.get("ref"):
        return {}
    base, tip = scope.get("base"), scope.get("tip")
    if not all(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid or "") for oid in (base, tip)):
        return {}
    names = dict.fromkeys(n for n in paths if safe_name(n) and not SECRET.search(n))
    if not names:
        return {}
    try:
        root = project_root(p)
        specs = [":(top,literal)" + name for name in names]
        # --no-renames keeps each NUL-delimited record to exactly one path.
        committed = set()
        if base != tip:
            changed = git(
                root,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--name-only",
                "-z",
                base,
                tip,
                "--",
                *specs,
            )
            committed = set(changed.decode().split("\0"))
        raw = git(
            root,
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignore-submodules=all",
            "--",
            *specs,
        )
        states = {}
        for row in raw.decode().split("\0"):
            if not row:
                continue
            if len(row) < 4 or row[2] != " " or "R" in row[:2] or "C" in row[:2]:
                return {}
            states[row[3:]] = row[:2]
        verify_branch(p, scope)
    except (OSError, Problem, ValueError, RuntimeError, KeyError):
        return {}
    return {n: (states.get(n, "  "), n in committed) for n in names}


def local_only(p, scope, paths) -> set[str]:
    """Only an ordinary tracked edit with both index and HEAD equal to base."""
    return {n for n, state in _facts(p, scope, paths).items() if state == (" M", False)}


def evidence(p, scope, paths) -> str:
    if scope and scope.get("kind") == "range":
        return "Git 證據：本次比較兩個提交，不適用目前工作區的暫存狀態。"
    facts = _facts(p, scope, paths)
    if not facts:
        return "Git 證據：無法核對此任務的工作分支與基準，暫存及提交狀態未知。"
    lines = ["Git 證據（複核當下）：未暫存不代表日後不會交付。"]
    for name, (xy, committed) in facts.items():
        if xy == "??":
            status = "未追蹤，未暫存"
        elif "U" in xy or xy in ("AA", "DD"):
            status = "合併衝突未解決"
        elif xy == " M":
            status = "已追蹤，僅工作區修改，未暫存"
        elif xy == "  ":
            status = "Git 未列出工作區或暫存區變更"
        else:
            status = ("已暫存" if xy[0] != " " else "未暫存") + (
                "，另有工作區變更" if xy[1] != " " else ""
            )
        delta = "有差異" if committed else "無差異"
        lines.append(f"{name}：{status}；基準提交與 HEAD {delta}。")
    return "\n".join(lines)

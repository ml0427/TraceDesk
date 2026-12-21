"""Read-only review checks."""

from pathlib import Path

from .files import Problem, root_of


def project_root(p):
    root = root_of(p["root"])
    if root != Path(p["root"]):
        raise Problem("專案路徑已改變，請重新選擇專案。")
    return root


class StaleReview(Problem):
    """The user may start a new review without changing the old result."""


class StaleItem(StaleReview):
    """Only this item's evidence changed. It can be checked against the workspace."""


def hidden_paths(paths, skipped):
    """Include parent directories when a path is obscured by a link or another repo."""
    if not skipped:
        return
    blocked = {name.rstrip("/") for name in skipped}
    for name in paths:
        part = name
        while part:
            if part in blocked:
                yield name
                break
            part = part.rpartition("/")[0]


def skips_changed(before, after, allowed):
    if before == after:
        return False
    if allowed is None:
        return True
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    return any(hidden_paths(allowed, changed))


def verify(snap, other, allowed=None):
    if snap.signature() != other.signature() or skips_changed(snap.skipped, other.skipped, allowed):
        raise StaleReview("工作目錄已變動，這份結果已過期。沒有覆蓋檔案，請重新審查。")

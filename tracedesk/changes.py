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


def verify(snap, other):
    if snap.signature() != other.signature() or snap.skipped != other.skipped:
        raise StaleReview("工作目錄已變動，這份結果已過期。沒有覆蓋檔案，請重新審查。")

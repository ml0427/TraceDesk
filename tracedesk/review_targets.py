"""Read-only discovery and validation of the versions available for a single recheck."""

import re

from .baseline import branch_ref, check_mainline, effective_index, head, index_paths
from .changes import hidden_paths, project_root
from .files import Problem, capture, commit_page, digest, git, resolve_ref

PAGE_SIZE = 50
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _endpoint(scope):
    if scope.get("kind") == "range" or "end" in scope:
        branch = scope.get("target_branch") or scope.get("branch")
        start = scope.get("end")
        if not branch or not start:
            raise Problem("原紀錄缺少審查目標分支或終點提交。")
    else:
        # A workspace can have been compared against an unrelated baseline branch.
        branch, start = scope.get("head"), scope.get("tip")
        if branch is None or start is None or (not branch and start):
            raise Problem("原紀錄缺少工作分支或提交資訊。")
        if branch == "尚無提交" and not start:
            branch = scope.get("unborn_branch") or branch
    if not isinstance(start, str) or (start and not _SHA.fullmatch(start)):
        raise Problem("原審查終點的提交代號不完整。")
    return branch, start


def _has_branch(branch, start):
    return bool(branch) and branch != "分離 HEAD" and (branch != "尚無提交" or bool(start))


def _branch_tip(root, branch, start):
    if not _has_branch(branch, start):
        raise Problem("原審查沒有可供核對的工作分支。")
    # Resolve exactly the recorded ref, never a similarly named local/remote branch.
    try:
        return resolve_ref(root, branch_ref(branch))
    except Problem as exc:
        raise Problem(f"找不到原審查分支「{branch}」的本機紀錄。") from exc


def _worktree(root, scope, branch, start):
    active, oid = head(root)
    if active == "尚無提交" and not oid:
        symbolic = git(root, "symbolic-ref", "HEAD").decode().strip().removeprefix("refs/heads/")
        if branch != "尚無提交":
            active = symbolic
    if not start and branch == "尚無提交" and oid:
        raise Problem("原審查尚無提交且未記錄工作分支，無法確認後續版本。")
    if active != branch or (branch == "分離 HEAD" and oid != start):
        if scope.get("kind") == "range" or "end" in scope:
            raise Problem("請切回原審查分支再複核工作區。")
        raise Problem("工作分支不同，請切回原工作分支再複核。")
    return active, oid


def _verify_history(root, start, oid):
    if start and start != oid:
        if not oid:
            raise Problem("找不到原審查提交。")
        try:
            check_mainline(root, start, oid)
        except Problem as exc:
            raise Problem("無法確認原審查終點仍在同一分支主線上。") from exc


def verify_target(root, scope, commit=""):
    """Verify the selected target again before reading it and when recording a decision."""
    branch, start = _endpoint(scope)
    if commit == "":
        branch, oid = _worktree(root, scope, branch, start)
    else:
        if not isinstance(commit, str) or not _SHA.fullmatch(commit):
            raise Problem("請選擇完整的提交版本。")
        if commit == start:
            raise Problem("這是原審查終點，請選擇「原審查版本」。")
        check_mainline(root, commit, _branch_tip(root, branch, start))
        oid = commit
    _verify_history(root, start, oid)
    return branch, oid


def _page(root, branch, start, tip):
    if not tip or tip == start:
        return [], ""
    commits, cursor = commit_page(root, tip, limit=PAGE_SIZE)
    rows = []
    for caption, oid in commits:
        if oid == start:
            return rows, ""
        rows.append((f"{branch}  ·  {caption}", oid))
    return rows, "" if cursor == start else cursor


def _comparison(root, project, run, original, latest):
    allowed = effective_index(project).difference(run["result"].get("ignored_changes", []))
    known = index_paths(project).union(project["settings"].get("index_dismissed", []))

    def read(ref):
        pending = set()
        snap = capture(root, ref, project["patterns"], allowed=allowed, pending=pending)
        if any(hidden_paths(allowed, snap.skipped)):
            raise Problem("部分索引檔案無法讀取，請先確認檔案狀態。")
        return {path: digest(text) for path, text in snap.files.items()}, pending - known

    work, pending = read("")
    if latest:
        before, previous = read(latest)
    else:
        before = {path: value for path, value in original["files"].items() if path in allowed}
        previous = set()
    changed = work != before or pending != previous
    if latest and pending and not changed:
        # Identical unapproved filenames do not establish identical contents. Ask Git
        # only for paths with staged changes or mismatching worktree/index metadata.
        try:
            raw = git(
                root,
                "diff-index",
                "--name-only",
                "-z",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                latest,
                "--",
            )
            changed = not pending.isdisjoint(raw.decode("utf8").split("\0"))
        except (Problem, OSError, UnicodeError):
            changed = None
    return changed, len(pending | previous)


def _caption(label, branch, version):
    return "  ·  ".join(filter(None, (label, branch, version)))


def load_targets(db, run, cursor=""):
    """List original, workspace and later first-parent commits without moving any ref."""
    rows = [] if cursor else [("原審查版本", "original")]
    try:
        scope = run["result"].get("scope", {})
        branch, start = _endpoint(scope)
        if not cursor:
            version = start[:10] if scope.get("end") or not start else "基於 " + start[:10]
            rows[0] = (_caption("原審查版本", branch, version), "original")
        project = db.project(run["project"])
        root = project_root(project)
        if cursor:
            _, oid = verify_target(root, scope, cursor)
            rows, next_cursor = _page(root, branch, start, oid)
            return rows, None, next_cursor, ""

        original = db.manifest(run["target"])
        if original["project"] != run["project"] or (scope.get("end") and original["rev"] != start):
            raise Problem("原審查終點與快照不符。")
        warning = ""
        try:
            _, tip = _worktree(root, scope, branch, start)
        except Problem as exc:
            warning = str(exc)
            if not _has_branch(branch, start):
                return rows, None, "", warning
            tip = _branch_tip(root, branch, start)
        _verify_history(root, start, tip)
        commits, next_cursor = _page(root, branch, start, tip)
        latest = tip if commits else ""
        if warning:
            return rows + commits, latest or None, next_cursor, warning
        try:
            changed, pending = _comparison(root, project, run, original, latest)
        except (OSError, Problem) as exc:
            return rows + commits, None, next_cursor, f"無法比對工作區。{exc}"
        base = "基於 HEAD " + tip[:10] if tip else ""
        rows.append((_caption("工作區（含未提交修改）", branch, base), "workspace"))
        if changed is None:
            default = None
            message = "無法確認新增檔案是否另有修改，請選擇要複核的版本。"
        elif changed and latest:
            default = None
            message = "有新提交及未提交修改，請選擇要複核的版本。"
        elif changed:
            default = "workspace"
            message = "工作區與原審查版本不同。"
        elif latest:
            default = latest
            message = "工作區與最新提交相同，已選擇最新提交。"
        else:
            default = "original"
            message = "工作區與原審查版本相同。"
        if pending:
            message += f"有 {pending} 個新增檔案尚未確認是否納入。"
        return rows + commits, default, next_cursor, message
    except (OSError, Problem, UnicodeError) as exc:
        return rows, None, "", f"無法確認後續版本。{exc}"

"""Branch tracking, immutable comparison endpoints and non-mutating remote status."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from .changes import StaleReview, hidden_paths, project_root
from .display_order import natural_key
from .files import SECRET, Problem, Snapshot, capture, digest, git, git_root, reason, resolve_ref
from .knowledge import units
from .memory_state import matching_cards

FIXED = "初始快照"
# Spaces are invalid in Git refs, so even a local branch called origin/main
# cannot collide with the remote-tracking entry stored in the project.
REMOTE = "遠端 · "


def branch_sort_key(name):
    return name.startswith(REMOTE), natural_key(name.removeprefix(REMOTE))


def branch_ref(name):
    if name.startswith(REMOTE):
        return "refs/remotes/" + name.removeprefix(REMOTE)
    return "refs/heads/" + name


def _on_mainline(root, oid, tip):
    """Match commit_page's first-parent history, including across merge commits."""
    if not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
        raise Problem("請選擇完整的提交版本。")
    # Excluding only first-parent history keeps merged side branches out of the picker.
    return oid == tip or not git(
        root,
        "rev-list",
        "--first-parent",
        "--exclude-first-parent-only",
        "--max-count=1",
        oid,
        "^" + tip,
        "--",
    )


def verify_commit(root, branch, oid):
    if branch == "分離 HEAD":
        current, tip = head(root)
        if current != branch:
            raise Problem("工作分支已變更，請重新選擇提交。")
    else:
        tip = resolve_ref(root, branch_ref(branch))
    if not _on_mainline(root, oid, tip):
        raise Problem("所選提交不在分支主線上，請重新選擇。")


def verify_interval(root, branch, target_branch, interval):
    start, end = interval
    if start == end:
        raise Problem("比較基準與審查目標是同一筆提交，請選擇不同版本。")
    verify_commit(root, target_branch, end)
    if branch != target_branch:
        verify_commit(root, branch, start)
    elif not _on_mainline(root, start, end):
        raise Problem("同分支的比較基準必須是目標主線上較早的提交。")


def branches(root):
    if not git_root(root):
        return []
    rows = git(
        root, "for-each-ref", "--format=%(refname)%00%(symref)", "refs/heads", "refs/remotes"
    )
    names = []
    for row in rows.decode().splitlines():
        ref, _, symbolic = row.partition("\0")
        if ref.startswith("refs/heads/"):
            names.append(ref.removeprefix("refs/heads/"))
        elif not symbolic:
            names.append(REMOTE + ref.removeprefix("refs/remotes/"))
    return names


def fix_tip(root, scope):
    branch = scope.get("target_branch") or scope["branch"]
    return resolve_ref(root, "HEAD" if branch == "分離 HEAD" else branch_ref(branch))


def check_mainline(root, original, tip):
    """Reject other branches, earlier commits and second parents of merges."""
    if original == tip:
        return
    if resolve_ref(root, original) != original:
        raise Problem("找不到原審查提交。")
    steps = int(git(root, "rev-list", "--first-parent", "--count", original + ".." + tip))
    if not steps or resolve_ref(root, f"{tip}~{steps}") != original:
        raise Problem("請選擇同一分支主線上、原審查終點之後的提交。")


def head(root):
    if not git_root(root):
        return "", ""
    try:
        oid = resolve_ref(root, "HEAD")
    except Problem:
        return "尚無提交", ""
    return _head_name(root), oid


def _head_name(root):
    try:
        return git(root, "symbolic-ref", "HEAD").decode().strip().removeprefix("refs/heads/")
    except Problem:
        return "分離 HEAD"


def default_branch(root, names):
    for name in ("main", "master", _head_name(root) if names else ""):
        if name in names:
            return name
    return names[0] if names else ""


def selection(db, p, names):
    prior = p["ref"].removeprefix("refs/heads/")
    if prior in names:
        return prior
    # Older projects saved Git's symbolic HEAD before a concrete tracking branch
    # existed. Resolve it once, never fall back to a different named branch.
    if p["ref"] == "HEAD" and names and not db.branch(p["id"], "HEAD"):
        root = project_root(p)
        current, tip = head(root)
        base = db.manifest(p["base"])["rev"]
        if current in names and (not base or can_inherit(root, base, tip)):
            return current
        raise Problem("無法確認 HEAD 對應的原分支，請到「設定 → 同步設定」選擇追蹤分支。")
    if prior.startswith(REMOTE) or db.branch(p["id"], p["ref"]) or db.manifest(p["base"])["rev"]:
        raise Problem(
            "找不到原本的基準分支「" + p["ref"] + "」，請到「設定 → 同步設定」選擇其他追蹤分支。"
        )
    return default_branch(project_root(p), names)


def describe(root, oid):
    if not oid:
        return FIXED
    line = git(root, "log", "-1", "--format=%cs%x00%s", oid).decode("utf8", "replace").strip()
    date, _, title = line.partition("\0")
    if SECRET.search(title):
        title = "已隱藏提交說明"
    tags = git(root, "tag", "--points-at", oid).decode("utf8", "replace").splitlines()
    tag = next((t for t in tags if not SECRET.search(t)), "")
    return "  ·  ".join(v for v in (tag, date, title[:120]) if v)


def can_inherit(root, source, target):
    """Only carry Git knowledge forward along the target's first-parent history."""
    if source == target:
        return True
    if not source or not target:
        return False
    try:
        return _on_mainline(root, source, target)
    except Problem:
        # The previous tip may no longer be present after a history rewrite.
        return False


def inherited(db, vid, target):
    """Invalidate a changed file's claims even if its quoted fragment survived."""
    hashes = {n: digest(s) for n, s in target.files.items()}
    old = db.manifest(vid)["files"]
    cards = matching_cards(db, vid, hashes, previous=old)
    keep = [n for n, h in hashes.items() if old.get(n) == h]
    done = set(db.done(vid)) & {key for _, _, _, key in units(target, keep)}
    return cards, done


def excluded_parent(path, patterns):
    """Match folder capture, which prunes a directory before visiting its children."""
    parts = path.split("/")
    for i in range(1, len(parts)):
        name = "/".join(parts[:i])
        if reason(name, patterns, directory=True) == "自訂排除":
            return name + "/"
    return ""


def scoped_snapshot(db, p, vid, patterns, allowed):
    """Apply new exclusions to the same immutable version, never to today's worktree."""
    snap = db.snapshot(vid)
    skipped = dict(snap.skipped)
    for path, why in snap.skipped.items():
        if why not in ("自訂排除", "略過目錄"):
            continue
        name = path.rstrip("/")
        if (why == "自訂排除" or reason(name, p["patterns"]) == "自訂排除") and not reason(
            name, patterns
        ):
            if snap.rev:
                # The excluded bytes were not saved; only this exact commit can restore them.
                return capture(project_root(p), snap.rev, patterns, allowed=allowed)
            # An initially excluded folder file has no original bytes. Once included
            # it is a new workspace file, not a fabricated part of the baseline.
            del skipped[path]
    files = {}
    for path, text in snap.files.items():
        if path not in allowed:
            continue
        # Folder capture prunes matching directories before inspecting children.
        # A glob such as src/*/generated need not match the child path directly.
        parent = excluded_parent(path, patterns) if not snap.rev else ""
        if parent:
            skipped[parent] = "略過目錄"
        elif reason(path, patterns) == "自訂排除":
            skipped[path] = "自訂排除"
        else:
            files[path] = text
    return Snapshot(files, skipped, snap.rev)


def folder_version(p):
    # Older folder projects persisted accepted worktrees in current; retain their
    # original baseline until the user explicitly changes its projection.
    return p["settings"].get("folder_version", p["base"])


def index_paths(p):
    return set(p["settings"]["file_index"])


def effective_index(p):
    """The project retains indexed names even while a custom rule hides them."""
    paths = index_paths(p)
    patterns = p["patterns"]
    if not patterns:
        return paths
    folder = not git_root(Path(p["root"]))
    return {
        name
        for name in paths
        if not reason(name, patterns) and not (folder and excluded_parent(name, patterns))
    }


def first_version(db, p, oid, tip):
    """A new folder or an actual root commit, never a truncated Git history."""
    if oid != tip or db.has_review(p["id"]):
        return False
    initial = db.manifest(p["base"])
    if initial["rev"] and initial["rev"] != oid:
        return False
    root = project_root(p)
    if not oid:
        return not git_root(root) or not head(root)[1]
    headers = git(root, "cat-file", "commit", oid).partition(b"\n\n")[0].splitlines()
    return bool(headers and headers[0].startswith(b"tree ")) and not any(
        line.startswith(b"parent ") for line in headers
    )


def first_review_size(db, pid, data):
    """Preview only approved paths. The pipeline checks again at start."""
    p = db.project(pid)
    if data["pending"] or not first_version(db, p, data["oid"], data["tip"]):
        return 0
    work = capture(project_root(p), patterns=p["patterns"], allowed=index_paths(p))
    before = db.manifest(p["current"])["files"]
    return len(before) if before == {n: digest(t) for n, t in work.files.items()} else 0


def candidates(db, p, interval=None, check=lambda: None, *, memory=False):
    """Enumerate eligible paths without requesting file bytes or Git blobs."""
    root = project_root(p)
    if interval:
        refs = []
        for item in interval:
            if type(item) is int:
                m = db.manifest(item)
                if m["project"] != p["id"] or not m["rev"]:
                    raise Problem("提交快照不屬於此專案。")
                item = m["rev"]
            refs.append(item)
    else:
        refs = [] if memory else [""]
        ref = selection(db, p, branches(root))
        if ref:
            refs.append(branch_ref(ref))
    found = set()
    for ref in set(refs):
        capture(root, ref, p["patterns"], check, allowed=set(), pending=found)
    return found - index_paths(p)


def check_index(db, p, parent, target):
    allowed = effective_index(p)
    old = db.manifest(parent)
    new = old if parent == target else db.manifest(target)
    for m in (old, new):
        if m["project"] != p["id"] or not m["files"].keys() <= allowed:
            raise Problem("舊快照含檔案索引以外的內容，請重新審查。")
    # A file that has become unreadable is not an intentional deletion.
    blocked = set(hidden_paths(old["files"], new["skipped"]))
    blocked.update(hidden_paths(new["files"], old["skipped"]))
    if blocked:
        raise Problem("以下檔案進出排除範圍，請先核對：" + "、".join(sorted(blocked)[:8]))


def current_base(db, p, check=lambda: None, name=None):
    """Read a branch at one commit without changing the selected baseline."""
    root = project_root(p)
    names = branches(root)
    ref = selection(db, p, names) if name is None else name
    if not ref:
        if names:
            raise Problem("請選擇基準分支。")
        return p["ref"], db.snapshot(folder_version(p))
    if ref not in names:
        raise Problem("找不到指定的基準分支。")
    oid = resolve_ref(root, branch_ref(ref))
    tracked = db.branch(p["id"], ref)
    vid = tracked["tip"] if tracked else p["current"]
    manifest = db.manifest(vid)
    allowed = index_paths(p)
    if manifest["rev"] == oid and manifest["files"].keys() <= allowed:
        return ref, db.snapshot(vid)
    return ref, capture(root, oid, p["patterns"], check, allowed=allowed)


def sync(db, pid, name=None, check=lambda: None):
    p = db.project(pid)
    root = project_root(p)
    names = branches(root)
    ref = selection(db, p, names) if name is None else name
    if ref and ref not in names:
        raise Problem("指定的基準分支不存在，請重新選擇。")
    if not ref:
        if names or db.manifest(p["base"])["rev"]:
            raise Problem("找不到指定的基準分支。")
        fixed = folder_version(p)
        if p["current"] != fixed:
            # Pre-2.0 folder projects used the last accepted worktree as the baseline.
            db.execute(
                "UPDATE projects SET current=? WHERE id=? AND current=? AND patterns=?",
                fixed,
                pid,
                p["current"],
                p["patterns"],
            )
        return dict(
            ref=p["ref"],
            names=[],
            head="",
            tip="",
            oid="",
            title=FIXED,
            pending=None,
            changed=fixed != p["current"],
            vid=fixed,
        )
    branch = db.branch(pid, ref)
    oid = resolve_ref(root, branch_ref(ref))
    vid = p["current"]
    changed = (
        not branch or p["ref"] != ref or branch["tip"] != vid or db.manifest(vid)["rev"] != oid
    )
    if changed:
        ref, snap = current_base(db, p, check, ref)
        oid = snap.rev
        origin = branch["memory"] if branch else db.memory_version(p)
        forward = can_inherit(root, db.manifest(origin)["rev"], oid)
        cards, covered = inherited(db, origin, snap) if forward else ([], set())
        anchor = branch["anchor"] if branch else None
        resolved_head = name is None and p["ref"] == "HEAD" and ref != p["ref"]
        if not branch and (ref == p["ref"].removeprefix("refs/heads/") or resolved_head):
            original = db.manifest(p["base"])
            if original["rev"]:
                anchor = p["settings"].get("scoped_base", original["id"])
            if origin != p["base"] and can_inherit(root, original["rev"], oid):
                previous, done = inherited(db, p["settings"].get("scoped_base", p["base"]), snap)
                cards.extend(previous)
                covered.update(done)
        check()
        if resolve_ref(root, branch_ref(ref)) != oid:
            raise Problem("同步期間分支有新提交，請重新整理。")
        if resolved_head:
            base = db.manifest(p["base"])["rev"]
            if head(root) != (ref, oid) or (base and not can_inherit(root, base, oid)):
                raise Problem("同步期間 HEAD 或提交歷史已變更，請重新整理。")
        prior = (
            branch["tip"]
            if branch
            else (anchor or (origin if db.manifest(origin)["rev"] else None))
        )
        learn = 0
        if prior and db.manifest(prior)["rev"] != snap.rev:
            prior_files = db.manifest(prior)["files"]
            if any(prior_files.get(n) != digest(t) for n, t in snap.files.items()):
                learn = prior
        elif (
            not branch
            and not covered
            and not (ref == p["ref"] and p["settings"].get("exclusion_revision"))
        ):
            learn = -1
        if not forward:
            # Keep the outstanding review anchor, never the later memory pointer.
            learn = -1 if not covered else 0
        vid = db.follow(p, ref, snap, anchor, cards, covered, learn, keep_memory=forward)
        branch = db.branch(pid, ref)
    title = describe(root, oid)
    pending = None
    if branch["anchor"] != vid:
        start = db.manifest(branch["anchor"])
        try:
            left = describe(root, start["rev"])
        except Problem:
            left = "已儲存的快照  ·  " + start["created"][:10]
        pending = dict(
            start=start["rev"], end=oid, old=start["id"], new=vid, left=left, right=title
        )
    active, tip = head(root)
    return dict(
        ref=ref,
        names=names,
        head=active,
        tip=tip,
        oid=oid,
        title=title,
        pending=pending,
        changed=changed,
        vid=vid,
    )


def _https_origin(url):
    """Use the system Git credential helper, never put origin userinfo in argv."""
    if re.search(r"[\s\\?#\x00-\x1f\x7f]", url):
        return None
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or not parts.path.strip("/")
            or parts.netloc.count("@") > 1
            or parts.password is not None
            or parts.port == 0
        ):
            return None
    except ValueError:
        return None
    host = parts.netloc.rpartition("@")[2]
    if not re.fullmatch(r"(?:[\w.-]+|\[[\da-fA-F:.]+\])(?::[0-9]+)?", host):
        return None
    return "https://" + host + parts.path


def remote_status(root, ref, local):
    """Contact only the configured origin, without fetching objects or moving refs."""
    if not local:
        return ""
    if ref.startswith(REMOTE):
        remote_name, _, ref = ref.removeprefix(REMOTE).partition("/")
        if remote_name != "origin" or not ref:
            return "僅使用遠端追蹤快照"
    try:
        url = git(root, "remote", "get-url", "origin").decode().rstrip("\r\n")
    except Problem:
        return "未設 origin"
    except UnicodeError:
        return "略過此遠端位址"
    # Run outside the repo so remote helpers, credentials and sshCommand from
    # untrusted local git config are never executed. Never print a URL.
    if url.lower().startswith("https://"):
        url = _https_origin(url)
        if not url:
            return "略過此遠端位址"
    elif not (
        re.fullmatch(r"ssh://(?:[\w.-]+@)?[\w.-]+(?::\d+)?/[\w./~+-]+", url)
        or re.fullmatch(r"[\w.-]+@[\w.-]+:[\w./~+-]+", url)
        or (Path(url).is_absolute() and not url.startswith(("\\\\", "//")))
    ):
        return "略過此遠端位址"
    prefix = "origin/" + ref
    cached = False
    try:
        out = git(
            Path(shutil.which("git")).resolve().parent,
            "ls-remote",
            "--heads",
            "--",
            url,
            "refs/heads/" + ref,
            timeout=9,
        )
        lines = [
            s.partition("\t")[0]
            for s in out.decode().splitlines()
            if s.partition("\t")[2] == "refs/heads/" + ref
        ]
        if not lines:
            return "遠端無此分支"
        remote = lines[0]
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", remote):
            return "遠端狀態未知"
    except (OSError, Problem, UnicodeError):
        try:
            remote = resolve_ref(root, "refs/remotes/" + prefix)
        except Problem:
            return "遠端無法連線"
        cached = True
    suffix = "（離線快取）" if cached else ""
    if remote == local:
        return "與遠端一致" + suffix
    try:
        ancestor = git(root, "merge-base", local, remote).decode().strip()
    except Problem:
        return "遠端有不同提交" + suffix
    if ancestor == local:
        return "遠端較新" + suffix
    if ancestor == remote:
        return "本機領先" + suffix
    return "分支已分歧" + suffix


def workspace_scope(root, ref, base, work, patterns, check=lambda: None, at_head=None):
    """Keep the actual branch-to-worktree diff. Separate changes introduced upstream."""
    active, tip = at_head if at_head is not None else head(root)
    scope = dict(
        kind="workspace",
        branch=ref,
        base=base.rev,
        head=active,
        tip=tip,
        left=ref if base.rev else FIXED,
        right="工作區",
        upstream=[],
        both=[],
    )
    if active == "尚無提交":
        try:
            scope["unborn_branch"] = _head_name(root)
        except Problem:
            pass
    if base.rev:
        scope["title"] = describe(root, base.rev)
    if base.rev and tip and tip != base.rev:
        try:
            ancestor = git(root, "merge-base", base.rev, tip).decode().strip()
        except Problem:
            scope["unrelated"] = True
        else:
            if ancestor != base.rev:
                common = capture(
                    root, ancestor, patterns, check, allowed=base.files.keys() | work.files.keys()
                )
                upstream = set(common.delta(base)) & set(base.delta(work))
                local = set(common.delta(work))
                scope.update(upstream=sorted(upstream - local), both=sorted(upstream & local))
    return scope


def project_ref(scope):
    """A frozen comparison may use a different branch than project memory."""
    if scope.get("uncommitted"):
        return scope.get("project_ref")
    return (
        scope.get("project_ref", scope.get("branch"))
        if scope.get("pinned")
        else scope.get("branch")
    )


def verify_uncommitted(root, selection):
    # A historical commit on the same branch would include committed work.
    current = head(root)
    if (
        not selection.get("pinned")
        or not current[1]
        or current != (selection.get("head"), selection.get("tip"))
        or current != (selection.get("branch"), selection.get("base"))
    ):
        raise Problem("工作分支或 HEAD 已變更，請重新整理後再選擇只看未提交修改。")
    return current


def freeze_workspace(db, p, check=lambda: None, *, pending=None, choice=None):
    root = project_root(p)
    pinned = bool(choice and choice.get("pinned"))
    uncommitted = bool(choice and choice.get("uncommitted"))
    if (
        choice
        and not uncommitted
        and (
            choice.get("project_ref", p["ref"]) != p["ref"]
            or (choice["branch"] != p["ref"] and not (pinned and "project_ref" in choice))
        )
    ):
        raise Problem("比較基準已變更，請重新整理後確認。")
    start = verify_uncommitted(root, choice) if uncommitted else None
    if pinned:
        ref = choice["branch"]
        if not uncommitted:
            verify_commit(root, ref, choice["base"])
        base = capture(
            root, choice["base"], p["patterns"], check, allowed=index_paths(p), pending=pending
        )
    else:
        ref, base = current_base(db, p, check)
    start = start or head(root)
    if choice:
        if choice["base"] != base.rev:
            raise Problem("比較基準已變更，請重新整理後確認。")
        if start[0] != choice["head"] or start[1] != choice.get("tip", start[1]):
            raise Problem("工作區分支或提交已變更，請重新整理後確認。")
    work = capture(
        root, patterns=p["patterns"], check=check, allowed=index_paths(p), pending=pending
    )
    scope = workspace_scope(root, ref, base, work, p["patterns"], check, start)
    if choice:
        scope["pinned"] = pinned
        if pinned and ref != p["ref"]:
            scope["project_ref"] = p["ref"]
        if uncommitted:
            scope.update(uncommitted=True, project_ref=p["ref"], right="工作區（只看未提交修改）")
        verify_branch(p, scope)
    elif start != head(root) or (base.rev and resolve_ref(root, branch_ref(ref)) != base.rev):
        raise Problem("讀取時工作分支或基準已改變，請重新整理後再試。")
    return base, work, scope


def item_scope(p, scope):
    """An unrelated repair may be committed on the same work branch.
    Keep the frozen baseline, branch name and any detached HEAD fixed.
    """
    if scope.get("uncommitted"):
        return scope
    if scope.get("kind") == "workspace" and scope.get("tip") and scope["head"] != "分離 HEAD":
        branch, tip = head(project_root(p))
        if branch != scope["head"]:
            raise StaleReview("工作分支已變更，請切回原分支複核。")
        if tip != scope["tip"] and branch == scope["branch"] and scope["base"] == scope["tip"]:
            # Only this item may follow the work branch. verify_branch will check
            # the original commit is still on its first-parent history.
            return scope | {"pinned": True, "tip": tip}
        return scope | {"tip": tip}
    return scope


def verify_branch(p, scope):
    if scope["kind"] == "range":
        return
    root = project_root(p)
    if scope.get("uncommitted"):
        verify_uncommitted(root, scope)
        return
    if scope.get("pinned"):
        verify_commit(root, scope["branch"], scope["base"])
    elif scope.get("base"):
        if resolve_ref(root, branch_ref(scope["branch"])) != scope["base"]:
            raise Problem("基準分支有新提交，請重新審查。")
    if "tip" in scope and head(root) != (scope["head"], scope["tip"]):
        raise StaleReview("工作分支已變更，請重新審查。")

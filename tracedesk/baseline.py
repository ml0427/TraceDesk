"""Branch tracking, immutable comparison endpoints and non-mutating remote status."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .changes import project_root
from .files import SECRET, Problem, capture, digest, git, git_root, resolve_ref
from .knowledge import units

FIXED = "初始快照"


def branches(root):
    if not git_root(root):
        return []
    return (
        git(root, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads")
        .decode()
        .splitlines()
    )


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
        return git(root, "symbolic-ref", "--short", "HEAD").decode().strip()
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
    if db.branch(p["id"], p["ref"]):
        raise Problem("找不到原本的本機分支「" + p["ref"] + "」，請選擇其他基準分支。")
    if not names and db.manifest(p["base"])["rev"]:
        raise Problem("找不到本機分支，請確認 Git 資料夾仍存在。")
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


def inherited(db, vid, target):
    """Invalidate a changed file's claims even if its quoted fragment survived."""
    hashes = {n: digest(s) for n, s in target.files.items()}
    cards = [c for c in db.cards(vid) if hashes.get(c["path"]) == c["hash"]]
    old = db.manifest(vid)["files"]
    keep = [n for n, h in hashes.items() if old.get(n) == h]
    done = set(db.done(vid)) & {key for _, _, _, key in units(target, keep)}
    return cards, done


def current_base(db, p, check=lambda: None, name=None):
    """Read a branch at one commit without changing the selected baseline."""
    root = project_root(p)
    names = branches(root)
    ref = selection(db, p, names) if name is None else name
    if not ref:
        if names:
            raise Problem("請選擇本機分支。")
        return p["ref"], db.snapshot(p["base"])
    if ref not in names:
        raise Problem("找不到指定的本機分支。")
    oid = resolve_ref(root, "refs/heads/" + ref)
    tracked = db.branch(p["id"], ref)
    vid = tracked["tip"] if tracked else p["current"]
    if db.manifest(vid)["rev"] == oid:
        return ref, db.snapshot(vid)
    return ref, capture(root, oid, p["patterns"], check)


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
        if p["current"] != p["base"]:
            # Pre-2.0 folder projects used the last accepted worktree as the baseline.
            db.execute(
                "UPDATE projects SET current=base WHERE id=? AND current=?", pid, p["current"]
            )
        return dict(
            ref=p["ref"],
            names=[],
            head="",
            oid="",
            title=FIXED,
            pending=None,
            changed=p["base"] != p["current"],
            vid=p["base"],
        )
    branch = db.branch(pid, ref)
    oid = resolve_ref(root, "refs/heads/" + ref)
    vid = p["current"]
    changed = (
        not branch or p["ref"] != ref or branch["tip"] != vid or db.manifest(vid)["rev"] != oid
    )
    if changed:
        ref, snap = current_base(db, p, check, ref)
        oid = snap.rev
        origin = branch["tip"] if branch else p["current"]
        cards, covered = inherited(db, origin, snap)
        anchor = branch["anchor"] if branch else None
        if not branch and ref == p["ref"].removeprefix("refs/heads/"):
            original = db.manifest(p["base"])
            if original["rev"]:
                anchor = original["id"]
            if origin != p["base"]:
                previous, done = inherited(db, p["base"], snap)
                cards.extend(previous)
                covered.update(done)
        check()
        if resolve_ref(root, "refs/heads/" + ref) != oid:
            raise Problem("同步期間分支有新提交，請重新整理。")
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
        elif not branch and not covered:
            learn = -1
        vid = db.follow(p, ref, snap, anchor, cards, covered, learn)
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
    return dict(
        ref=ref,
        names=names,
        head=head(root)[0],
        oid=oid,
        title=title,
        pending=pending,
        changed=changed,
        vid=vid,
    )


def remote_status(root, ref, local):
    """Contact only the configured origin, without fetching objects or moving refs."""
    if not local:
        return ""
    try:
        url = git(root, "remote", "get-url", "origin").decode().strip()
    except Problem:
        return "未設 origin"
    # Run outside the repo so remote helpers, credentials and sshCommand from
    # untrusted local git config are never executed. Never print a URL.
    if not (
        re.fullmatch(r"https://[^/\s@]+/[^\s]+", url)
        or re.fullmatch(r"ssh://(?:[\w.-]+@)?[\w.-]+(?::\d+)?/[\w./~+-]+", url)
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
    if base.rev:
        scope["title"] = describe(root, base.rev)
    if base.rev and tip and tip != base.rev:
        try:
            ancestor = git(root, "merge-base", base.rev, tip).decode().strip()
        except Problem:
            scope["unrelated"] = True
        else:
            if ancestor != base.rev:
                common = capture(root, ancestor, patterns, check)
                upstream = set(common.delta(base)) & set(base.delta(work))
                local = set(common.delta(work))
                scope.update(upstream=sorted(upstream - local), both=sorted(upstream & local))
    return scope


def freeze_workspace(db, p, check=lambda: None):
    root = project_root(p)
    ref, base = current_base(db, p, check)
    start = head(root)
    work = capture(root, patterns=p["patterns"], check=check)
    scope = workspace_scope(root, ref, base, work, p["patterns"], check, start)
    if start != head(root) or (base.rev and resolve_ref(root, "refs/heads/" + ref) != base.rev):
        raise Problem("讀取時工作分支或基準已改變，請重新交接。")
    return base, work, scope


def verify_branch(p, scope):
    if scope["kind"] == "range":
        return
    root = project_root(p)
    if scope.get("base"):
        if resolve_ref(root, "refs/heads/" + scope["branch"]) != scope["base"]:
            raise Problem("基準分支有新提交，請重新審查。")
    if "tip" in scope and head(root) != (scope["head"], scope["tip"]):
        raise Problem("工作分支已變更，請重新審查。")

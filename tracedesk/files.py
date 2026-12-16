"""Read immutable project versions without checking them out or touching the Git index."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Callable

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 96 * 1024 * 1024
MAX_FILES = 30000
IGNORED = set(
    """.git .svn .hg .idea .vs .codex .ssh .aws .azure .gnupg .venv venv
node_modules bower_components __pycache__ .mypy_cache .ruff_cache .pytest_cache .next
.nuxt coverage .cache dist target build .gradle .direnv .terraform""".split()
)
PRIVATE = {
    "auth.json",
    "credentials.json",
    "credentials",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "private.key",
    "kubeconfig",
    "keyring",
    "local.settings.json",
    ".envrc",
    "service-account.json",
}
NON_TEXT = set(
    """7z rar tar gz zip bz2 xz dmg iso doc docx xls xlsx pptx pdf epub
png webp jpg jpeg gif ico tiff bmp avif heic psd webm mov mp3 wav mp4 m4a ogg avi
woff woff2 ttf otf eot sqlite sqlite3 db dll exe dat bin so obj pyd pyc wasm pdb
jar apk class a lib o map lock pak parquet feather""".split()
)
SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"\b(?:sk-(?:proj-|svcacct-)?[a-zA-Z0-9_-]{24,}|gh[pousr]_[\w]{24,}|github_pat_[\w]{24,}|AKIA[A-Z0-9]{16})\b|"
    r'(?im:^\s*(?:export\s+)?["\x27]?(?:\w*api[_-]?key|password|access_token|client_secret|secret_key|auth_token)["\x27]?\s*[:=]\s*["\x27]?[A-Za-z0-9+/_.=-]{14,})'
)
BAD_NAME = re.compile(r'[\x00-\x1f<>:"\\|?*]')


class Problem(Exception):
    """A message that can be displayed to the user."""


class Stopped(Problem):
    pass


def digest(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def safe_name(name: str) -> bool:
    return (
        bool(name)
        and not BAD_NAME.search(name)
        and all(
            c not in ("", ".", "..")
            and not c.endswith((" ", "."))
            and not PureWindowsPath(c).is_reserved()
            for c in name.split("/")
        )
    )


def reason(name: str, patterns: str = "", *, directory=False) -> str:
    if not safe_name(name):
        return "不支援的路徑"
    path = name.casefold()
    parts = path.split("/")
    base = parts[-1]
    if any(p in IGNORED for p in parts):
        return "工具或產物"
    if (
        base in PRIVATE
        or base.startswith((".env", "id_rsa", "service-account", "credentials."))
        or base.endswith((".pem", ".key", ".pfx", ".jks", ".p12", ".keystore", ".kdbx", ".tfstate"))
        or any(x in parts for x in ("secrets", ".secrets"))
    ):
        return "敏感檔名"
    if base.rsplit(".", 1)[-1] in NON_TEXT or base.endswith((".min.js", ".min.css")):
        return "二進位或產物"
    excluded = False
    for glob in reversed(patterns.splitlines()):
        pattern = glob.strip().replace("\\", "/")
        # Rooted entries are literal file paths. They override general rules,
        # never the built-in exclusions above or a whole directory.
        if pattern.startswith(("/", "!/")):
            if not directory and pattern.removeprefix("!") == "/" + name:
                return "" if pattern.startswith("!") else "自訂排除"
            continue
        pattern = pattern.casefold().rstrip("/")
        if (
            pattern
            and not excluded
            and (
                path == pattern
                or path.startswith(pattern + "/")
                or fnmatch.fnmatchcase(path, pattern)
                or ("/" not in pattern and any(fnmatch.fnmatchcase(x, pattern) for x in parts))
            )
        ):
            excluded = True
    return "自訂排除" if excluded else ""


def toggle_exclusion(patterns: str, name: str, exclude: bool) -> str:
    """Edit only this file's literal rule and preserve any broader user patterns."""
    if reason(name) or name.splitlines() != [name]:
        raise Problem("此項目由內建規則排除，無法單獨變更。")
    literal = "/" + name
    lines = [
        line
        for line in patterns.splitlines()
        if line.strip().replace("\\", "/") not in (literal, "!" + literal)
    ]
    if bool(reason(name, "\n".join(lines))) != exclude:
        lines.append(literal if exclude else "!" + literal)
    return "\n".join(lines)


def is_link(p: Path) -> bool:
    try:
        st = p.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def inside(root: Path, name: str) -> Path:
    if not safe_name(name):
        raise Problem("路徑不安全，已停止。")
    p = root
    for part in name.split("/"):
        p = p / part
        if is_link(p):
            raise Problem(f"拒絕透過連結存取 {name}")
    if not p.resolve().is_relative_to(root.resolve()):
        raise Problem(f"路徑超出專案範圍：{name}")
    return p


def root_of(value) -> Path:
    p = Path(value).expanduser().resolve(strict=True)
    if not p.is_dir() or p == p.parent or p == Path.home().resolve():
        raise Problem("請選擇專案資料夾，請勿選整個磁碟或家目錄。")
    return p


def git_root(root: Path) -> bool:
    return (root / ".git").exists()


def git(root: Path, *args: str, data: bytes | None = None, timeout: int = 45) -> bytes:
    exe = shutil.which("git")
    if not exe:
        raise Problem("找不到 Git。請安裝 Git for Windows 並重新啟動。")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GCM_INTERACTIVE="never",
        GIT_ALLOW_PROTOCOL="https:ssh:file",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no",
    )
    try:
        ret = subprocess.run(
            [
                exe,
                "--no-pager",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.untrackedCache=false",
                "-c",
                "core.quotePath=false",
                "-C",
                str(root),
                *args,
            ],
            cwd=exe_parent(exe),
            env=env,
            capture_output=True,
            input=data,
            timeout=timeout,
            creationflags=HIDDEN,
        )
    except subprocess.TimeoutExpired as e:
        raise Problem("Git 讀取逾時。請檢查資料夾與 Git 狀態。") from e
    if ret.returncode:
        raise Problem("Git 無法讀取此版本。" + ret.stderr.decode("utf8", "replace").strip()[:400])
    return ret.stdout


def exe_parent(exe):
    return str(Path(exe).resolve().parent)


def resolve_ref(root: Path, ref: str) -> str:
    if not git_root(root):
        raise Problem("不是 Git 根目錄，請使用工作目錄快照。")
    ref = ref.strip()
    if not ref or ref.startswith("-") or "\0" in ref or len(ref) > 1024:
        raise Problem("請選擇有效的 Git 版本。")
    oid = git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid):
        raise Problem("無法解析 Git 版本。")
    return oid


def refs(root: Path, *, frozen=False) -> list[tuple[str, str]]:
    """When frozen, return the commit displayed beside each selectable reference."""
    if not git_root(root):
        return []
    rows = []
    try:
        head = resolve_ref(root, "HEAD")
    except Problem:
        git(root, "rev-parse", "--git-dir")
        return []
    branch = "分離 HEAD"
    names = git(
        root,
        "for-each-ref",
        "--sort=-creatordate",
        "--format=%(refname)%00%(symref)%00%(HEAD)%00%(objectname)%00%(objecttype)%00%(*objectname)%00%(*objecttype)",
        "refs/tags",
        "refs/heads",
        "refs/remotes",
    )
    kinds = {"heads": "本機", "remotes": "遠端", "tags": "標籤"}
    for row in names.decode("utf8", "replace").split("\n"):
        if not row:
            continue
        ref, symbolic, current, oid, kind, peeled, target = row.split("\0")
        if symbolic:
            continue
        _, group, name = ref.split("/", 2)
        if current == "*" and oid == head:
            branch = name
        if kind == "tag":
            oid, kind = peeled, target
        if kind != "commit":
            continue
        title = f"{kinds[group]}  ·  {name}  ·  {oid[:10]}"
        rows.append((title, oid if frozen else ref))
    rows.insert(0, (f"HEAD  ·  {branch}  ·  {head[:10]}", head if frozen else "HEAD"))
    for line in (
        git(root, "log", "-80", "--format=%H %cs  ·  %s", head)
        .decode("utf8", "replace")
        .splitlines()
    ):
        sha, _, title = line.partition(" ")
        rows.append((f"提交  ·  {sha[:10]}  ·  {title[:72]}", sha))
    return rows


@dataclass
class Snapshot:
    files: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    rev: str = ""
    size: int = 0

    def __post_init__(self):
        if self.files and not self.size:
            self.size = sum(len(s.encode()) for s in self.files.values())

    def add(self, name: str, data: bytes):
        if b"\0" in data:
            self.skipped[name] = "二進位"
            return
        try:
            source = normalize(data.decode("utf-8-sig"))
        except UnicodeDecodeError:
            self.skipped[name] = "非 UTF-8"
            return
        if SECRET.search(source):
            self.skipped[name] = "疑似密鑰"
            return
        self.size += len(data)
        if self.size > MAX_TOTAL or len(self.files) >= MAX_FILES:
            raise Problem("此範圍超過 96 MiB 或 30,000 個文字檔。請增加排除規則後再試。")
        self.files[name] = source

    def signature(self):
        return digest("".join(f"{digest(n)}{digest(self.files[n])}" for n in sorted(self.files)))

    def delta(self, other: Snapshot) -> list[str]:
        return sorted(
            n
            for n in self.files.keys() | other.files.keys()
            if self.files.get(n) != other.files.get(n)
        )


def capture(
    root: Path,
    ref: str = "",
    patterns: str = "",
    check: Callable = lambda: None,
    *,
    allowed: set[str] | None = None,
    pending: set[str] | None = None,
) -> Snapshot:
    """Only initial registration is unrestricted. Check eligibility before opening any file."""
    root = root_of(root)
    snap = Snapshot()
    seen = set()

    def outside_index(name):
        if allowed is None or name in allowed:
            return False
        if pending is not None:
            pending.add(name)
        return True

    def skip(name, length=0):
        check()
        why = reason(name, patterns)
        if not why and length > MAX_FILE:
            why = "大於 2 MiB"
        if why:
            snap.skipped[name] = why
            return True
        if name.casefold() in seen:
            raise Problem("檔名大小寫衝突：" + name)
        seen.add(name.casefold())
        return False

    if ref:
        snap.rev = resolve_ref(root, ref)
        raw = git(root, "ls-tree", "-rlz", snap.rev)
        queue = []
        total = 0
        for row in raw.split(b"\0"):
            if not row:
                continue
            meta, name_b = row.split(b"\t", 1)
            name = name_b.decode("utf8", "replace")
            mode, kind, oid, length = meta.split()
            if mode not in (b"100644", b"100755") or kind != b"blob":
                snap.skipped[name] = "連結或子模組"
                continue
            if skip(name, int(length)) or outside_index(name):
                continue
            total += int(length)
            if total > MAX_TOTAL or len(queue) >= MAX_FILES:
                raise Problem("基準太大，請增加排除規則。")
            queue.append((name, oid, int(length)))
        if queue:
            buf = git(
                root,
                "cat-file",
                "--batch",
                data=b"".join(o + b"\n" for _, o, _ in queue),
                timeout=120,
            )
            pos = 0
            for name, oid, length in queue:
                check()
                header = oid + b" blob " + str(length).encode() + b"\n"
                if not buf.startswith(header, pos):
                    raise Problem("Git 檔案內容不完整：" + name)
                pos += len(header)
                snap.add(name, buf[pos : pos + length])
                pos += length + 1
    else:
        if git_root(root):
            names = git(
                root,
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "--deduplicate",
                "-z",
            )
            paths = sorted(set(n.decode("utf8") for n in names.split(b"\0") if n))
        else:
            paths = []

            def fail(err):
                raise err

            for parent, dirs, files in os.walk(root, onerror=fail):
                check()
                for sub in list(dirs):
                    folder = Path(parent) / sub
                    rel = folder.relative_to(root).as_posix()
                    if (
                        reason(rel, patterns, directory=True)
                        or is_link(folder)
                        or (folder / ".git").exists()
                    ):
                        dirs.remove(sub)
                        snap.skipped[rel + "/"] = "略過目錄"
                paths.extend((Path(parent) / n).relative_to(root).as_posix() for n in files)
        for name in paths:
            if skip(name):
                continue
            try:
                p = inside(root, name)
            except Problem:
                snap.skipped[name] = "連結"
                continue
            if not p.exists():
                continue
            if not p.is_file():
                snap.skipped[name] = "非一般檔案"
                continue
            if p.stat().st_size > MAX_FILE:
                snap.skipped[name] = "大於 2 MiB"
                continue
            if outside_index(name):
                continue
            with p.open("rb") as f:
                data = f.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Problem("讀取時檔案變動，請重試。")
            snap.add(name, data)
    return snap

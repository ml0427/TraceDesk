"""Proposals stay in memory until the user explicitly accepts the reviewed diff."""

from __future__ import annotations

import codecs
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path, PurePosixPath

from .bridge import clean_env, redact, run_process
from .files import (
    MAX_FILE,
    MAX_TOTAL,
    SECRET,
    Problem,
    Snapshot,
    capture,
    digest,
    inside,
    normalize,
    reason,
    root_of,
    safe_name,
)


def project_root(p):
    root = root_of(p["root"])
    if root != Path(p["root"]):
        raise Problem("專案路徑已改變，請重新選擇專案。")
    return root


def verify(snap, other):
    if snap.signature() != other.signature() or snap.skipped != other.skipped:
        raise Problem("工作目錄已變動，這份結果已過期。沒有覆蓋檔案，請重新審查。")


def editable(path, patterns):
    if (
        reason(path, patterns)
        or any(c.startswith(".") for c in path.split("/"))
        or PurePosixPath(path).name.lower()
        in {
            "agents.md",
            "agents.override.md",
            "claude.md",
            "gemini.md",
            "desktop.ini",
            "autorun.inf",
        }
    ):
        raise Problem("不可自動修改此路徑：" + path[:200])


def edit(snap, edits, patterns=""):
    if len(edits) > 80:
        raise Problem("單輪最多 80 處修改，請縮小需求。")
    updated = snap.files.copy()
    existing = {s.casefold() for s in updated.keys() | snap.skipped.keys()}
    for item in edits:
        path = item["path"]
        editable(path, patterns)
        before = normalize(item["before"])
        after = normalize(item["after"])
        if item["action"] == "create":
            if before or path.casefold() in existing or not after:
                raise Problem("無法建立檔案，名稱重複或內容錯誤：" + path)
            existing.add(path.casefold())
            updated[path] = after
        else:
            if path not in updated or not before or updated[path].count(before) != 1:
                raise Problem("找不到唯一可替換的原文，未套用：" + path)
            updated[path] = updated[path].replace(before, after, 1)
        if not updated[path].strip() or "\0" in updated[path] or SECRET.search(updated[path]):
            raise Problem("候選內容為空或含疑似密鑰，已停止：" + path)
        if len(updated[path].encode()) > MAX_FILE:
            raise Problem("候選檔案超過 2 MiB：" + path)
    if any(
        str(p).casefold() in existing
        for n in updated
        for p in PurePosixPath(n).parents
        if str(p) != "."
    ):
        raise Problem("候選檔案與目錄路徑衝突。")
    changed = Snapshot(updated, snap.skipped.copy())
    if changed.size > MAX_TOTAL:
        raise Problem("候選專案超過大小限制。")
    return changed


def parse_tests(command):
    try:
        parts = shlex.split(command, posix=os.name != "nt")
        if os.name == "nt":
            parts = [v[1:-1] if v.startswith('"') and v.endswith('"') else v for v in parts]
    except ValueError as e:
        raise Problem("測試指令的引號不完整。") from e
    if not parts or any(x in parts for x in ("|", "&&", ">", ";", "||", "&")):
        raise Problem("請填寫單一執行檔及參數，不支援串接命令。")
    if not Path(parts[0]).is_absolute() and any(c in parts[0] for c in ("/", "\\", ":")):
        raise Problem("請使用執行檔名稱或完整路徑。")
    return parts


def test_snapshot(snap, command, control, timeout, log):
    parts = parse_tests(command)
    if parts[0] == "python" and not getattr(sys, "frozen", False):
        exe = sys.executable
    else:
        exe = shutil.which(parts[0])
    if not exe:
        raise Problem("找不到測試執行檔：" + parts[0])
    if os.name == "nt" and Path(exe).suffix.lower() != ".exe":
        raise Problem("請指定 .exe，例如 python.exe 或 node.exe，不支援批次檔。")
    with tempfile.TemporaryDirectory(prefix="tracedesk-test-") as tmp:
        root = Path(tmp)
        for n, txt in snap.files.items():
            control.check()
            if not safe_name(n) or reason(n):
                raise Problem("測試快照路徑無效。")
            dest = inside(root, n)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(txt.encode())
        output = []

        def line(text):
            output.append(redact(text[:600]))
            del output[:-45]

        log("執行指定測試  ·  暫存副本")
        env = clean_env()
        env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", CI="1")
        code, err = run_process([exe, *parts[1:]], root, b"", control, timeout, line, env)
        return {"code": code, "output": ("\n".join(output) + "\n" + err).strip()[-6000:]}


def _encode(text, original):
    clean = original.removeprefix(codecs.BOM_UTF8)
    if b"\r\n" in clean and b"\n" not in clean.replace(b"\r\n", b""):
        text = text.replace("\n", "\r\n")
    elif b"\r" in clean and b"\n" not in clean:
        text = text.replace("\n", "\r")
    elif b"\r" in clean:
        raise Problem("原檔混用換行格式，請手動處理。")
    return (codecs.BOM_UTF8 if original.startswith(codecs.BOM_UTF8) else b"") + text.encode()


def _replace(dest, data, expect):
    if expect is None:
        # Exclusive creation refuses to clobber an ignored or concurrently created file.
        with dest.open("xb") as f:
            try:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                dest.unlink()
                raise
        return
    fd, temp = tempfile.mkstemp(prefix=".tracedesk-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(dest, temp)
        if dest.read_bytes() != expect:
            raise Problem("寫入前發現檔案已被其他工具修改。")
        os.replace(temp, dest)
    finally:
        Path(temp).unlink(missing_ok=True)


def apply_checked(store, run, source, target, approve):
    p = store.project(run["project"])
    root = project_root(p)
    verify(source, capture(root, patterns=p["patterns"]))
    names = source.delta(target)
    if not names:
        raise Problem("沒有要套用的修改。")
    plan = {}
    for name in names:
        editable(name, p["patterns"])
        dest = inside(root, name)
        if name not in target.files:
            raise Problem("不允許自動刪除檔案。")
        if name in source.files:
            raw = dest.read_bytes()
            if normalize(raw.decode("utf-8-sig")) != source.files[name]:
                raise Problem("檔案已變動，已取消。")
        else:
            if dest.exists():
                raise Problem("已有同名檔案：" + name)
            raw = None
        data = _encode(target.files[name], raw or b"")
        plan[name] = (raw, data)
    folder = store.folder / "backups" / str(p["id"])
    folder.mkdir(parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=f"run-{run['id']}-", dir=folder))
    for name, (old, new) in plan.items():
        if old is not None:
            path = inside(backup / "before", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(old)
    journal = backup / "manifest.json"
    meta = {
        "root": str(root),
        "run": run["id"],
        "edits": {
            n: {"old": None if old is None else digest(old), "new": digest(new)}
            for n, (old, new) in plan.items()
        },
    }
    journal.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8")
    written = []
    dirs = []
    try:
        for name, (old, data) in plan.items():
            path = inside(root, name)
            missing = []
            for parent in path.parents:
                if parent == root or parent.exists():
                    break
                missing.append(parent)
            for d in reversed(missing):
                d.mkdir()
                dirs.append(d)
            _replace(inside(root, name), data, old)
            written.append(name)
        verify(target, capture(root, patterns=p["patterns"]))
        approve()
    except BaseException as exc:
        conflicts = []
        for name in reversed(written):
            try:
                old, new = plan[name]
                path = inside(root, name)
                if path.read_bytes() != new:
                    conflicts.append(name)
                elif old is None:
                    path.unlink()
                else:
                    _replace(path, old, new)
            except (OSError, Problem):
                conflicts.append(name)
        for d in reversed(dirs):
            try:
                d.rmdir()
            except OSError:
                pass
        if conflicts:
            raise Problem(
                "套用中斷，部分檔案有其他異動，請檢查備份 "
                + str(backup)
                + "\n"
                + "、".join(conflicts)
            ) from exc
        raise Problem("未完成套用，已回復這次寫入。" + str(exc)) from exc
    return backup

"""Read-only reviews. Optional trusted test programs run in a disposable copy."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from .bridge import clean_env, redact, run_process
from .files import (
    Problem,
    inside,
    reason,
    root_of,
    safe_name,
)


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

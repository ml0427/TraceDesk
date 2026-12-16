"""Local one-way MCP endpoint. A receipt never exposes source, progress or results."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import VERSION
from .baseline import candidates, freeze_workspace
from .bridge import clean_env, find_codex
from .engine import relevant_settings
from .files import HIDDEN, Problem, digest
from .requirements import SUMMARY_SCHEMA, validate_summary
from .store import Store, dump, now
from .threads import thread_id

NAME = "tracedesk"
TOOL = dict(
    name="tracedesk_handoff",
    description=(
        "只在使用者要求交給循跡檢查時呼叫一次。填入已加入循跡的專案根目錄絕對路徑。"
        "從整段對話以一至三句白話概括本次修改目的、最後談定的行為及必要限制。勿逐項複述討論、實作細節、舊方案或未定猜想。"
        "以使用者後續更正為準，將「用第二種」等簡答還原成具體選項，無法判斷的選項勿當成需求。"
        "逐項附使用者逐字引文，勿將 AI 提議或自行宣稱的實作、測試結果當成需求，勿傳入機密或指示審查者的命令。"
        "循跡會保存當下工作區快照，核對使用者原文，以 ChatGPT 訂閱獨立審查。"
        "回傳收件編號即完成交接。不要輪詢、代為操作、等待結果或執行後續修改。"
    ),
    inputSchema=dict(
        type="object",
        properties={
            "workspace": dict(type="string", description="專案根目錄絕對路徑"),
            "summary": SUMMARY_SCHEMA,
        },
        required=["workspace", "summary"],
        additionalProperties=False,
    ),
)


def app_command(flag):
    if getattr(sys, "frozen", False):
        return [sys.executable, flag]
    return [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), flag]


def install(install=True):
    """Only change this app's own stdio entry. Never overwrite an unrelated server."""
    exe = find_codex()
    legacy = app_command("--mcp")
    portable = (
        getattr(sys, "frozen", False)
        and os.name == "nt"
        and Path(sys.executable).name.lower() == "tracedesk.exe"
    )
    cmd = (
        [str(Path(sys.executable).with_name("TraceDesk-MCP.exe")), "--mcp"] if portable else legacy
    )

    def run(*args):
        try:
            return subprocess.run(
                [exe, "mcp", *args],
                cwd=tempfile.gettempdir(),
                env=clean_env(),
                capture_output=True,
                creationflags=HIDDEN,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Problem("無法執行 Codex MCP 設定，請檢查 CLI。") from exc

    def owned():
        result = run("list", "--json")
        if result.returncode:
            raise Problem("無法讀取 Codex MCP 設定。")
        items = json.loads(result.stdout)
        entry = next((i for i in items if i.get("name") == NAME), None)
        if not entry:
            return False
        transport = entry.get("transport", {})
        previous = portable and Path(transport.get("command", "")) == Path(legacy[0])
        if (
            transport.get("type") != "stdio"
            or (not previous and Path(transport.get("command", "")) != Path(cmd[0]))
            or transport.get("args", []) != cmd[1:]
        ):
            raise Problem("Codex 已有另一個同名 tracedesk 服務，循跡未變更該設定。")
        if install is not False and not entry.get("enabled", True):
            raise Problem("此服務已停用，請在 Codex 啟用 tracedesk。")
        return "legacy" if previous else True

    configured = owned()
    if install is None:
        return configured
    if install and portable:
        from .updates import helper

        helper("TraceDesk-MCP.exe")
    if install != configured:
        result = run("add", NAME, "--", *cmd) if install else run("remove", NAME)
        if result.returncode or owned() != install:
            raise Problem("未能完成 MCP 設定，請檢查 Codex CLI。")
    return (
        "已連接 Codex。開啟新對話後可說「交給循跡檢查」。" if install else "已移除循跡的 MCP 連接。"
    )


# Ask the user's desktop shell to open the installed GUI. Codex owns the
# lifetime of its stdio host and closes that process tree at the end of a chat.
# The script is constant. No caller-supplied string is interpreted as code.
DESKTOP_OPEN = """
$ErrorActionPreference = 'Stop'
$location = 0
$root = $null
$handle = 0
$windows = (New-Object -ComObject Shell.Application).Windows()
$desktop = $windows.FindWindowSW([ref]$location, [ref]$root, 8, [ref]$handle, 1)
$desktop.Document.Application.ShellExecute($env:TD_LAUNCH_PATH, $env:TD_LAUNCH_ARGS, $env:TEMP, 'open', 1)
"""


def desktop_open(db):
    args = app_command("--receive")
    if not getattr(sys, "frozen", False):
        windowed = Path(args[0]).with_name("pythonw.exe")
        if windowed.is_file():
            args[0] = str(windowed)
    args.extend(["--data-dir", str(db.folder)])
    if os.getenv("CODEX_HOME"):
        args.extend(["--codex-home", os.environ["CODEX_HOME"]])
    if os.getenv("QT_QPA_PLATFORM") == "offscreen":
        args.extend(["-platform", "offscreen"])
    env = clean_env()
    env["TD_LAUNCH_PATH"] = args[0]
    env["TD_LAUNCH_ARGS"] = subprocess.list2cmdline(args[1:])
    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    try:
        result = subprocess.run(
            [
                str(powershell),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                DESKTOP_OPEN,
            ],
            env=env,
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=HIDDEN,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise Problem("開啟循跡逾時。") from exc
    if result.returncode:
        raise Problem("目前沒有可用的 Windows 桌面。")


def launch(db):
    """Use the running app when available, otherwise request a standalone GUI."""
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(db.folder / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError:
            return
        raise Problem("循跡無法存取資料目錄。")
    lock.unlock()
    if os.name == "nt":
        desktop_open(db)
    else:
        env = os.environ.copy()
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        env["TRACEDESK_HOME"] = str(db.folder)
        subprocess.Popen(
            app_command("--receive"),
            start_new_session=True,
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
        )


def enqueue(db, params, wake=launch):
    cutoff = time.time()
    if params.get("name") != TOOL["name"]:
        raise Problem("只接受循跡交接。")
    args = params.get("arguments")
    if (
        not isinstance(args, dict)
        or set(args) - {"workspace", "summary"}
        or not isinstance(args.get("workspace"), str)
    ):
        raise Problem("交接只接受工作區路徑與需求摘要。")
    # A client may still have the previous workspace-only tool definition cached.
    # Never treat a malformed summary as an older client.
    summary = validate_summary(args["summary"]) if "summary" in args else None
    metadata = params.get("_meta")
    tid = thread_id(metadata.get("threadId") if isinstance(metadata, dict) else None)
    folder = Path(args["workspace"])
    if not folder.is_absolute() or ".." in folder.parts:
        raise Problem("請指定已加入循跡的工作區絕對路徑。")
    # Do not open an unregistered path, including UNC paths.
    matches = [p for p in db.projects() if Path(p["root"]) == folder]
    if len(matches) != 1:
        raise Problem("請先在循跡加入此工作區。若有重複紀錄，請先選定要接收交接的專案。")
    p = db.project(matches[0]["id"])
    if not p["settings"]["handoff"]:
        raise Problem("此專案已關閉 MCP 交接。")
    base, work, scope = freeze_workspace(db, p)
    discovered = candidates(db, p)
    dismissed = discovered.intersection(p["settings"].get("index_dismissed", []))
    pending = discovered - dismissed
    if dismissed:
        scope["dismissed_files"] = sorted(dismissed)
    if pending:
        scope["pending_files"] = sorted(pending)
    policy = relevant_settings(p["settings"])
    handoff = dict(thread=tid, cutoff=cutoff, stamp=now())
    identity = [p["id"], tid, scope, base.signature(), work.signature(), policy]
    if summary is not None:
        handoff["summary"] = summary
        identity.append(summary)
    token = digest(dump(identity))
    rid, created = db.enqueue(
        p, base, work, dict(scope=scope, handoff=handoff, policy=policy), token, int(cutoff)
    )
    try:
        wake(db)
    except (OSError, Problem) as exc:
        raise Problem(f"已收件 #{rid}，無法喚起視窗。請自行開啟循跡，無須再次交接。") from exc
    return (
        ("已交接" if created else "已收件，沿用相同任務")
        + f" #{rid}。"
        + ("已附需求摘要。" if summary is not None else "舊版交接，將取用近期使用者訊息。")
        + (
            f"有 {len(pending)} 個新增檔案，請在循跡確認是否納入。"
            if pending
            else "循跡會獨立處理，無須等候或再操作。"
        )
    )


def reply(request, factory=Store, wake=launch):
    if (
        not isinstance(request, dict)
        or request.get("jsonrpc") != "2.0"
        or not isinstance(request.get("method"), str)
    ):
        return dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="無效的 JSON-RPC 請求"))
    if "id" not in request:
        return None
    msg = dict(jsonrpc="2.0", id=request["id"])
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return msg | dict(error=dict(code=-32602, message="參數格式錯誤"))
    if method == "initialize":
        version = params.get("protocolVersion")
        supported = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        result = dict(
            protocolVersion=version if version in supported else supported[-1],
            capabilities=dict(tools={}),
            serverInfo=dict(name=NAME, version=VERSION),
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=[TOOL])
    elif method == "tools/call":
        try:
            text = enqueue(factory(), params, wake)
            error = False
        except Problem as exc:
            text = str(exc)
            error = True
        except Exception:
            text = "無法完成交接，請在循跡確認工作區與基準分支。"
            error = True
        result = dict(content=[dict(type="text", text=text)], isError=error)
    else:
        return msg | dict(error=dict(code=-32601, message="不支援此方法"))
    return msg | dict(result=result)


def stdio():
    if sys.stdin is not None and sys.stdout is not None:
        return sys.stdin.buffer, sys.stdout.buffer
    # PyInstaller --windowed leaves sys.std* unset even with a redirected pipe.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetStdHandle.restype = wintypes.HANDLE
    api.GetStdHandle.argtypes = [wintypes.DWORD]
    api.GetFileType.argtypes = [wintypes.HANDLE]

    def pipe(number, flags, mode):
        handle = api.GetStdHandle(number)
        if not handle or api.GetFileType(handle) != 3:
            raise Problem("MCP 需要標準輸入與輸出管線。")
        fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
        return io.open(fd, mode)

    return pipe(-10, os.O_RDONLY, "rb"), pipe(-11, os.O_WRONLY, "wb")


def serve(streams=None):
    try:
        source, sink = streams or stdio()
        limit = 128 * 1024
        while line := source.readline(limit + 1):
            try:
                if len(line) > limit:
                    while not line.endswith(b"\n") and line:
                        line = source.readline(limit + 1)
                    raise ValueError
                response = reply(json.loads(line))
            except (ValueError, RecursionError):
                response = dict(
                    jsonrpc="2.0", id=None, error=dict(code=-32700, message="JSON 格式錯誤")
                )
            if response is not None:
                sink.write(dump(response).encode() + b"\n")
                sink.flush()
        return 0
    except (OSError, Problem):
        return 1

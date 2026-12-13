"""Subscription-only, fresh Codex CLI sessions. No HTTP or API client."""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .files import HIDDEN, SECRET, Problem, Stopped


def clean_env():
    keep_codex = {
        "CODEX_HOME",
        "CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY",
        "CODEX_WINDOWS_REGISTERED_CORE",
    }
    out = {}
    for key, val in os.environ.items():
        name = key.upper()
        if (
            name.startswith(("OPENAI", "AZURE_OPENAI", "ANTHROPIC", "GIT_", "PYTHON", "QT_"))
            or (name.startswith("CODEX_") and name not in keep_codex)
            or name.endswith(("_API_KEY", "_ACCESS_TOKEN", "_AUTH_TOKEN", "_SECRET", "_PASSWORD"))
            or name in ("NODE_OPTIONS", "NODE_PATH", "VIRTUAL_ENV", "TRACEDESK_HOME")
        ):
            continue
        out[key] = val
    out["NO_COLOR"] = "1"
    out["GIT_TERMINAL_PROMPT"] = "0"
    return out


def find_codex():
    # Prefer a real executable. Do not launch .ps1 / .cmd through a shell.
    if os.name != "nt":
        command = shutil.which("codex")
        if command:
            return str(Path(command).resolve())
    else:
        folders = [Path(os.environ.get("APPDATA", "")) / "npm"]
        folders.extend(
            Path(p.strip('"')) for p in os.environ.get("PATH", "").split(os.pathsep) if p
        )
        for folder in folders:
            if not folder.is_absolute():
                continue
            native = folder / "codex.exe"
            if native.is_file():
                return str(native.resolve())
            if not (folder / "codex.cmd").exists():
                continue
            npm = folder / "node_modules" / "@openai" / "codex"
            for base in (
                npm / "node_modules" / "@openai",
                folder / "node_modules" / "@openai",
                npm,
            ):
                for pat in (
                    "codex-win32-*/vendor/*-pc-windows-msvc/bin/codex.exe",
                    "codex-win32-*/vendor/*-pc-windows-msvc/codex/codex.exe",
                    "vendor/*-pc-windows-msvc/codex/codex.exe",
                ):
                    exe = next(base.glob(pat), None)
                    if exe:
                        return str(exe.resolve())
    raise Problem("找不到 Codex CLI。請先安裝新版 Codex CLI，執行 codex login，再重新開啟循跡。")


def redact(text):
    text = re.sub(r"(?i)(?:bearer\s+|sk-|sess-|eyJ)[a-z0-9._=-]{6,}", "[已遮蔽]", text)
    return "\n".join("[已遮蔽]" if SECRET.search(line) else line for line in text.splitlines())


def terminate(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                    "/PID",
                    str(proc.pid),
                    "/T",
                    "/F",
                ],
                capture_output=True,
                creationflags=HIDDEN,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


class Control:
    def __init__(self):
        self.stop = threading.Event()
        self.pause = threading.Event()

    def check(self):
        if self.stop.is_set():
            raise Stopped("已停止。可從紀錄重試，沿用本次完成的檢查。")

    def boundary(self):
        self.check()
        while self.pause.is_set():
            self.stop.wait(0.15)
            self.check()


def run_process(args, cwd, data, control, timeout, on_line, env=None):
    """Feed input concurrently so a stalled client cannot block stop/timeout."""
    control.check()
    lines = queue.Queue(maxsize=1024)
    errors = []
    start = time.monotonic()
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        env=env or clean_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=HIDDEN,
    )

    def feed():
        try:
            with proc.stdin:
                proc.stdin.write(data)
        except (BrokenPipeError, OSError):
            pass

    done = threading.Event()

    def read(pipe, err):
        with pipe:
            while not done.is_set():
                line = pipe.readline(4 * 1024 * 1024)
                if not line:
                    break
                text = line.decode("utf8", "replace").rstrip()
                if err:
                    if text:
                        errors.append(text[-1000:])
                        del errors[:-8]
                else:
                    while not done.is_set():
                        try:
                            lines.put(text, timeout=0.1)
                            break
                        except queue.Full:
                            pass

    threads = [
        threading.Thread(target=feed, daemon=True),
        threading.Thread(target=read, args=(proc.stdout, False), daemon=True),
        threading.Thread(target=read, args=(proc.stderr, True), daemon=True),
    ]
    for t in threads:
        t.start()
    try:
        while proc.poll() is None or threads[1].is_alive() or not lines.empty():
            control.check()
            if time.monotonic() - start > timeout:
                raise Problem(f"超過 {timeout} 秒，已停止此階段。可在設定調整逾時後重試。")
            try:
                on_line(lines.get(timeout=0.08))
            except queue.Empty:
                pass
    finally:
        done.set()
        terminate(proc)
        for t in threads:
            t.join(timeout=1)
    return proc.returncode, redact("\n".join(errors))


def validate(value, schema, field="結果"):
    kind = schema["type"]
    if (
        type(value)
        is not {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}[kind]
    ):
        raise Problem("Codex 回傳格式不符：" + field)
    if "enum" in schema and value not in schema["enum"]:
        raise Problem("Codex 回傳選項無效：" + field)
    if kind == "object":
        if set(value) != set(schema["properties"]):
            raise Problem("Codex 回傳欄位不完整：" + field)
        for k, sub in schema["properties"].items():
            validate(value[k], sub, field + "." + k)
    if kind == "array":
        for child in value:
            validate(child, schema["items"], field + "[]")
    if kind == "string" and "\0" in value:
        raise Problem("回傳文字含有無效字元。")
    return value


class Codex:
    def __init__(self, exe=None):
        self.exe = exe or find_codex()

    def status(self):
        try:
            p = subprocess.run(
                [self.exe, "login", "status"],
                cwd=tempfile.gettempdir(),
                env=clean_env(),
                capture_output=True,
                timeout=12,
                creationflags=HIDDEN,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Problem("無法確認 Codex CLI 登入狀態，請檢查安裝。") from e
        msg = (p.stdout + p.stderr).decode("utf8", "replace")
        if (
            p.returncode
            or not re.search(r"(?im)^\s*Logged in using ChatGPT\s*$", msg)
            or "api key" in msg.lower()
        ):
            raise Problem(
                "只接受 ChatGPT 登入。請先在終端執行 codex login，選擇 ChatGPT 登入後再試。"
            )
        return "ChatGPT 已登入"

    def ask(self, prompt, schema, settings, control, log):
        control.boundary()
        self.status()
        if len(prompt) > 115000:
            raise Problem("本次內容過大，請縮小範圍或分成多次需求。")
        with tempfile.TemporaryDirectory(prefix="tracedesk-") as tmp:
            folder = Path(tmp)
            spec = folder / "schema.json"
            output = folder / "result.json"
            spec.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            args = [
                self.exe,
                "exec",
                "--ignore-user-config",
                "--ephemeral",
                "--json",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--color",
                "never",
                "--output-schema",
                str(spec),
                "-o",
                str(output),
            ]
            for flag in (
                "memories",
                "multi_agent",
                "apps",
                "hooks",
                "plugins",
                "shell_tool",
                "unified_exec",
                "browser_use",
                "computer_use",
                "shell_snapshot",
                "js_repl",
                "image_generation",
            ):
                args += ["--disable", flag]
            for key, val in {
                "forced_login_method": "chatgpt",
                "model_provider": "openai",
                "approval_policy": "never",
                "project_doc_max_bytes": 0,
                "web_search": "disabled",
                "model_reasoning_effort": settings["effort"],
            }.items():
                args += ["-c", key + "=" + json.dumps(val)]
            model = settings["model"].strip()
            if model:
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", model):
                    raise Problem("模型名稱格式錯誤。")
                args += ["-m", model]
            args += ["-"]
            usage = {}
            failure = []
            completed = False

            def line(text):
                nonlocal completed
                if not text:
                    return
                try:
                    event = json.loads(text)
                except ValueError:
                    return
                kind = event.get("type")
                if kind == "thread.started":
                    log("獨立對話  ·  " + str(event.get("thread_id", ""))[-10:])
                elif kind == "turn.completed":
                    completed = True
                    usage.update(
                        {k: v for k, v in (event.get("usage") or {}).items() if type(v) is int}
                    )
                elif kind in ("turn.failed", "error"):
                    err = event.get("error") or event.get("message") or "工作階段失敗"
                    message = err.get("message", "") if isinstance(err, dict) else str(err)
                    failure.append(redact(message)[:400])
                elif kind == "item.started":
                    item = event.get("item", {}).get("type", "")
                    if item in (
                        "command_execution",
                        "file_change",
                        "mcp_tool_call",
                        "web_search",
                        "collab_tool_call",
                    ):
                        raise Problem("此階段只允許閱讀提供的資料，已停止額外工具操作。")

            code, err = run_process(
                args, folder, prompt.encode(), control, settings["timeout"], line
            )
            if code or not completed or not output.exists():
                detail = failure[-1] if failure else err[-550:]
                if any(term in detail.lower() for term in ("usage limit", "quota", "rate limit")):
                    detail = "ChatGPT 額度或頻率受限，請稍後重試。" + detail
                raise Problem(
                    "Codex 未完成，沒有切換其他付費方式。\n" + (detail or "請檢查登入與網路。")
                )
            try:
                answer = json.loads(output.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError) as e:
                raise Problem("Codex 未回傳可讀取的 JSON。") from e
            validate(answer, schema)
            return answer, usage

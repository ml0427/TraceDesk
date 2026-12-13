"""An update is a signed description plus one version-pinned Windows binary."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import VERSION
from .files import HIDDEN, Problem

PUBLIC_KEY = "6bf3d1361dca7c84324b0bf4ecc37263437a4b6d3df80e5b77f71322e86ee784"
RELEASES = "https://github.com/ml0427/TraceDesk/releases"
LATEST = RELEASES + "/latest/download/latest.json"
LIMIT = 64 * 1024


def number(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value
    ):
        raise ValueError("invalid version")
    return tuple(map(int, value.split(".")))


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    size: int
    sha256: str

    def newer(self):
        return number(self.version) > number(VERSION)


def parse_manifest(raw):
    try:
        if len(raw) > LIMIT:
            raise ValueError
        doc = json.loads(raw)
        payload = base64.b64decode(doc["payload"], validate=True)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY)).verify(
            bytes.fromhex(doc["signature"]), payload
        )
        release = Release(**json.loads(payload))
        number(release.version)
        if (
            type(release.size) is not int
            or not 0 < release.size <= 200 * 1024 * 1024
            or not re.fullmatch("[a-f0-9]{64}", release.sha256)
            or not isinstance(release.notes, str)
            or len(release.notes) > 8000
        ):
            raise ValueError
        return release
    except (InvalidSignature, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise Problem("更新資訊的簽章或內容無效，已停止更新。") from exc


def fetch(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "TraceDesk/" + VERSION, "Cache-Control": "no-cache"}
    )
    response = urllib.request.urlopen(request, timeout=12)
    if not response.geturl().startswith("https://"):
        response.close()
        raise Problem("無法建立安全的下載連線。")
    return response


def latest():
    try:
        with fetch(LATEST) as response:
            return parse_manifest(response.read(LIMIT + 1))
    except OSError as exc:
        raise Problem("無法向 GitHub 檢查更新，請確認網路後重試。") from exc


def helper(name):
    """Materialise only bundled binaries. Never run a pre-existing different file."""
    root = Path(sys.executable).parent
    output = root / name
    data = (Path(sys._MEIPASS) / name).read_bytes()
    if not output.is_symlink() and output.is_file() and output.read_bytes() == data:
        return output
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_bytes(data)
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)
    return output


def download(release, folder, progress):
    if not release.newer():
        raise Problem("僅可安裝較新的正式版。")
    url = f"{RELEASES}/download/v{release.version}/TraceDesk.exe"
    temp = None
    try:
        with (
            fetch(url) as source,
            tempfile.NamedTemporaryFile(
                prefix=".TraceDesk-", suffix=".part", dir=folder, delete=False
            ) as dest,
        ):
            temp = Path(dest.name)
            sha = hashlib.sha256()
            count = 0
            deadline = time.monotonic() + 300
            while chunk := source.read(256 * 1024):
                count += len(chunk)
                if count > release.size or time.monotonic() > deadline:
                    raise Problem("更新檔過大或下載逾時，請重試。")
                dest.write(chunk)
                sha.update(chunk)
                progress("download", count * 100 // release.size)
            if count != release.size or not hmac.compare_digest(sha.hexdigest(), release.sha256):
                raise Problem("下載的更新檔不完整或驗證失敗。原版本未變更。")
        return temp
    except Exception:
        if temp:
            temp.unlink(missing_ok=True)
        raise


def start_update(temp, release):
    exe = Path(sys.executable)
    if (
        not getattr(sys, "frozen", False)
        or exe.name.lower() != "tracedesk.exe"
        or temp.parent != exe.parent
    ):
        raise Problem("請使用正式版 TraceDesk.exe 更新。")
    updater = helper("TraceDesk-Updater.exe")
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(
        [str(updater), str(os.getpid()), temp.name, release.sha256],
        cwd=exe.parent,
        creationflags=HIDDEN,
        env=env,
    )

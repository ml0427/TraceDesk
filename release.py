"""Local release signing. The DPAPI envelope stays outside the repository."""

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tracedesk import VERSION


def dpapi(data, action):
    # Use the inbox Windows PowerShell, with key material only on redirected pipes.
    system = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = """
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Security
$raw=[Convert]::FromBase64String([Console]::ReadLine())
$bytes=[System.Security.Cryptography.ProtectedData]::ACTION($raw,$null,'CurrentUser')
[Console]::WriteLine([Convert]::ToBase64String($bytes))
"""
    result = subprocess.run(
        [
            str(system),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script.replace("ACTION", action),
        ],
        input=base64.b64encode(data) + b"\n",
        capture_output=True,
        timeout=15,
        check=True,
    )
    return base64.b64decode(result.stdout.strip(), validate=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--init-key", action="store_true")
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--notes", type=Path)
    args = parser.parse_args()
    if not args.init_key:
        from build_info import verified_release

        if not args.notes:
            parser.error("請指定 --notes 更新說明。")
        try:
            build = verified_release(args.dist)
            notes = args.notes.read_text(encoding="utf-8-sig").strip()
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))
        if not notes or len(notes) > 8000:
            sys.exit("請提供 1 至 8,000 字的更新說明。")
    path = Path(os.environ["LOCALAPPDATA"]) / "TraceDesk-Signing/ed25519.dpapi"
    if args.init_key:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = Ed25519PrivateKey.generate().private_bytes_raw()
        encrypted = dpapi(raw, "Protect")
        with path.open("xb") as f:
            f.write(encrypted)
    key = Ed25519PrivateKey.from_private_bytes(dpapi(path.read_bytes(), "Unprotect"))
    public = key.public_key().public_bytes_raw().hex()
    if args.init_key:
        print(public)
        return
    from tracedesk.updates import PUBLIC_KEY, parse_manifest

    if public != PUBLIC_KEY:
        sys.exit("請核對簽章公鑰。")
    doc = dict(
        version=VERSION,
        notes=notes,
        size=build["size"],
        sha256=build["sha256"],
    )
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    manifest = json.dumps(
        dict(payload=base64.b64encode(payload).decode(), signature=key.sign(payload).hex()),
        indent=2,
    ).encode()
    if parse_manifest(manifest).version != VERSION:
        sys.exit("更新說明版本驗證失敗。")
    (args.dist / "latest.json").write_bytes(manifest)
    print(VERSION, doc["sha256"])


if __name__ == "__main__":
    main()

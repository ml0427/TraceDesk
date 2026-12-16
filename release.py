"""Sign a verified release with a local DPAPI key or an explicit Actions secret."""

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tracedesk import VERSION

SIGNING_SECRET = "TRACEDESK_SIGNING_KEY_B64"
REPOSITORY = "ml0427/TraceDesk"


def child_environment():
    return {k: os.environ[k] for k in os.environ if k.upper() != SIGNING_SECRET}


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
        env=child_environment(),
        capture_output=True,
        timeout=15,
        check=True,
    )
    return base64.b64decode(result.stdout.strip(), validate=True)


def local_key(initialize):
    path = Path(os.environ["LOCALAPPDATA"]) / "TraceDesk-Signing/ed25519.dpapi"
    if initialize:
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = Ed25519PrivateKey.generate().private_bytes_raw()
        encrypted = dpapi(raw, "Protect")
        with path.open("xb") as f:
            f.write(encrypted)
    return Ed25519PrivateKey.from_private_bytes(dpapi(path.read_bytes(), "Unprotect"))


def actions_key(encoded):
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) != 32 or base64.b64encode(raw).decode("ascii") != encoded:
            raise ValueError
        return Ed25519PrivateKey.from_private_bytes(raw)
    except ValueError:
        raise SystemExit(f"{SIGNING_SECRET} 未設定或格式無效，已停止簽署。") from None


def configure_github(key):
    # Never inherit a different GitHub Enterprise host, debug logs or repository.
    env = child_environment()
    env.pop("GH_REPO", None)
    env.pop("GH_DEBUG", None)
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    try:
        subprocess.run(
            ["gh", "secret", "set", SIGNING_SECRET, "--repo", REPOSITORY, "--env", "release"],
            input=base64.b64encode(key.private_bytes_raw()),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise SystemExit("設定 GitHub release 環境失敗，請確認 gh 登入狀態與權限。") from None
    print(f"已設定 {REPOSITORY} 的 release 環境簽署金鑰。")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init-key", action="store_true")
    mode.add_argument("--github-actions", action="store_true")
    mode.add_argument("--configure-github", action="store_true")
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--notes", type=Path)
    args = parser.parse_args()
    if args.configure_github:
        if args.notes is not None or args.dist is not None or os.environ.get("GITHUB_ACTIONS"):
            parser.error("--configure-github 僅可在本機單獨執行。")
    elif not args.init_key:
        # Remove the secret before importing build tools that may start subprocesses.
        if args.github_actions:
            encoded = os.environ.pop(SIGNING_SECRET, "")
        from build_info import verified_release

        if not args.notes:
            parser.error("請指定 --notes 更新說明。")
        dist = args.dist or Path("dist")
        try:
            build = verified_release(dist)
            notes = args.notes.read_text(encoding="utf-8-sig").strip()
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))
        if not notes or len(notes) > 8000:
            sys.exit("請提供 1 至 8,000 字的更新說明。")
    if args.github_actions:
        key = actions_key(encoded)
    else:
        try:
            key = local_key(args.init_key)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError):
            raise SystemExit("無法使用本機 DPAPI 簽署金鑰，請核對使用者與金鑰檔案。") from None
    public = key.public_key().public_bytes_raw().hex()
    if args.init_key:
        print(public)
        return
    from tracedesk.updates import PUBLIC_KEY, parse_manifest

    if public != PUBLIC_KEY:
        sys.exit("請核對簽章公鑰。")
    if args.configure_github:
        configure_github(key)
        return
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
    (dist / "latest.json").write_bytes(manifest)
    print(VERSION, doc["sha256"])


if __name__ == "__main__":
    main()

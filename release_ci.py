"""GitHub Actions only. Manual runs test the package without publishing it."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from build_info import verified_release
from release import REPOSITORY
from tracedesk import VERSION, updates

DIST = Path("dist")
TAG = "v" + VERSION
API = "repos/" + REPOSITORY
ASSETS = ("TraceDesk.exe", "latest.json")
GROUPS = {
    "branches": {"branches", "remote_branches"},
    "review": {"engine", "selected_fixes", "item_scope", "scope_validity", "dispute_references"},
    "ui": {"ui", "scope_accounting", "handoff", "summary_import", "pending_review"},
}


def tests(group):
    # Run each module once. New tests automatically join the remaining group.
    paths = {p.stem[5:]: str(p) for p in Path("tests").glob("test_*.py")}
    grouped = set().union(*GROUPS.values())
    if grouped - paths.keys() or len(grouped) != sum(map(len, GROUPS.values())):
        raise ValueError("Review the Windows test groups.")
    names = paths.keys() - grouped if group == "other" else GROUPS[group]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--durations=10",
            *[paths[n] for n in sorted(names)],
        ],
        check=True,
    )


def smoke():
    build = verified_release(DIST)
    exe = (DIST / ASSETS[0]).resolve()
    # Discovery exercises the packaged Windows transport without a Codex account.
    data = b"".join(
        json.dumps(dict(jsonrpc="2.0", id=i, method=method, params={})).encode() + b"\n"
        for i, method in enumerate(("initialize", "tools/list", "ping"))
    )
    with tempfile.TemporaryDirectory() as temp:
        result = subprocess.run(
            [str(exe), "--mcp"],
            input=data,
            capture_output=True,
            cwd=temp,
            env=dict(os.environ, TRACEDESK_HOME=temp, CODEX_HOME=temp),
            timeout=90,
            check=True,
        )
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    if [reply["id"] for reply in replies] != [0, 1, 2] or any("error" in r for r in replies):
        raise ValueError("MCP discovery failed")
    if replies[0]["result"]["serverInfo"]["version"] != VERSION:
        raise ValueError("Packaged version mismatch")
    [tool] = replies[1]["result"]["tools"]
    if tool["name"] != "tracedesk_handoff" or "summary" not in tool["inputSchema"]["required"]:
        raise ValueError("Unexpected handoff schema")
    print("Verified Windows executable and MCP", TAG, build["sha256"])


def gh(*args):
    return subprocess.run(
        ["gh", *args],
        check=True,
        timeout=180,
        stdout=subprocess.PIPE,
        env=dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1"),
    ).stdout


def api(path, *args):
    return json.loads(gh("api", API + path, *args))


def check_ref():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REPOSITORY") != REPOSITORY
        or os.environ.get("GITHUB_EVENT_NAME") != "push"
        or os.environ.get("GITHUB_REF") != "refs/tags/" + TAG
    ):
        raise ValueError("Only a matching release tag in the official repository may publish.")
    sha = os.environ["GITHUB_SHA"]
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != sha or api("/commits/main")["sha"] != sha or api("/commits/" + TAG)["sha"] != sha:
        raise ValueError("The checked-out commit, pushed tag and main must agree.")


def preflight():
    check_ref()
    build = verified_release(DIST)
    notes = Path("RELEASE.md").read_text(encoding="utf-8-sig").strip()
    if not notes or len(notes) > 8000 or notes.splitlines()[0] != "### 循跡 " + TAG:
        raise ValueError("Update the version heading and notes in RELEASE.md.")
    version = updates.number(VERSION)
    for row in api("/releases?per_page=100"):
        tag = row["tag_name"]
        if tag == TAG:
            raise ValueError("This version already has a release or draft. Refusing to overwrite.")
        if tag.startswith("v") and not row["draft"] and not row["prerelease"]:
            if updates.number(tag[1:]) >= version:
                raise ValueError("Refusing to replace a newer published release.")
    return build, notes


def verify_assets(build, notes, executable, manifest):
    signed = updates.parse_manifest(manifest)
    if (
        signed.version != VERSION
        or signed.notes != notes
        or signed.size != build["size"]
        or signed.sha256 != build["sha256"]
        or len(executable) != signed.size
        or hashlib.sha256(executable).hexdigest() != signed.sha256
    ):
        raise ValueError("Signed release, binary, build record or release notes disagree.")


def verify_public(build, notes):
    for delay in (0, 5, 10, 20, 40):
        time.sleep(delay)
        try:
            with updates.fetch(updates.LATEST) as response:
                manifest = response.read(updates.LIMIT + 1)
            with updates.fetch(f"{updates.RELEASES}/download/{TAG}/TraceDesk.exe") as response:
                exe = response.read(build["size"] + 1)
            verify_assets(build, notes, exe, manifest)
            print("Verified public update", TAG, build["sha256"])
            return
        except (OSError, ValueError, updates.Problem):
            if delay == 40:
                raise


def publish():
    build, notes = preflight()
    verify_assets(build, notes, *[(DIST / name).read_bytes() for name in ASSETS])
    gh(
        "release",
        "create",
        TAG,
        *[str(DIST / name) for name in ASSETS],
        "--repo",
        REPOSITORY,
        "--verify-tag",
        "--draft",
        "--title",
        "循跡 TraceDesk " + TAG,
        "--notes-file",
        "RELEASE.md",
    )
    # Locate the draft as an authenticated publisher; never publish on a partial upload.
    [draft] = [row for row in api("/releases?per_page=100") if row["tag_name"] == TAG]
    assets = draft["assets"]
    if (
        not draft["draft"]
        or draft["prerelease"]
        or sorted(a["name"] for a in assets) != sorted(ASSETS)
    ):
        raise ValueError("Unexpected draft state or attachments.")
    downloaded = {
        a["name"]: gh(
            "api", API + f"/releases/assets/{a['id']}", "-H", "Accept: application/octet-stream"
        )
        for a in assets
    }
    verify_assets(build, notes, *(downloaded[name] for name in ASSETS))
    check_ref()
    public = api(
        f"/releases/{draft['id']}",
        "--method",
        "PATCH",
        "-F",
        "draft=false",
        "-f",
        "make_latest=true",
    )
    if public["draft"] or public["tag_name"] != TAG:
        raise ValueError("Release did not publish as expected.")
    verify_public(build, notes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("test").add_argument("group", choices=(*GROUPS, "other"))
    for name in ("preflight", "smoke", "publish"):
        commands.add_parser(name)
    args = parser.parse_args()
    if args.command == "test":
        tests(args.group)
    else:
        {"preflight": preflight, "smoke": smoke, "publish": publish}[args.command]()

"""Offline release checks. All GitHub, executable and Git calls are replaced."""

import base64
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import release_ci as ci

SHA = "a" * 40
NOTES = "### 循跡 " + ci.TAG + "\n\n測試版本"
EXE = b"fake executable"
BUILD = dict(size=len(EXE), sha256=hashlib.sha256(EXE).hexdigest())


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name, value in dict(
        ACTIONS="true",
        REPOSITORY=ci.REPOSITORY,
        EVENT_NAME="push",
        REF="refs/tags/" + ci.TAG,
        SHA=SHA,
    ).items():
        monkeypatch.setenv("GITHUB_" + name, value)
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(ci.updates, "PUBLIC_KEY", key.public_key().public_bytes_raw().hex())

    def signed(**changes):
        data = dict(version=ci.VERSION, notes=NOTES, **BUILD) | changes
        payload = json.dumps(data).encode()
        return json.dumps(
            dict(payload=base64.b64encode(payload).decode(), signature=key.sign(payload).hex())
        ).encode()

    ci.DIST.mkdir()
    Path("RELEASE.md").write_text(NOTES, encoding="utf8")
    files = {"TraceDesk.exe": EXE, "latest.json": signed()}
    for name, data in files.items():
        (ci.DIST / name).write_bytes(data)
    (ci.DIST / "TraceDesk.build.json").write_bytes(b"local record")
    state = SimpleNamespace(
        signed=signed,
        head=SHA,
        main=SHA,
        tag=SHA,
        releases=[],
        created=[],
        patches=[],
        fetched=[],
        draft=dict(
            id=10,
            tag_name=ci.TAG,
            draft=True,
            prerelease=False,
            assets=[dict(id=1, name="latest.json"), dict(id=2, name="TraceDesk.exe")],
        ),
        downloaded={1: files["latest.json"], 2: EXE},
        public={
            ci.updates.LATEST: files["latest.json"],
            f"{ci.updates.RELEASES}/download/{ci.TAG}/TraceDesk.exe": EXE,
        },
    )

    def api(path, *args):
        if path == "/commits/main":
            return dict(sha=state.main)
        if path == "/commits/" + ci.TAG:
            return dict(sha=state.tag)
        if path == "/releases?per_page=100":
            return [state.draft] if state.created else state.releases
        assert path == "/releases/10" and "PATCH" in args
        state.patches.append(args)
        return dict(draft=False, tag_name=ci.TAG)

    def gh(*args):
        if args[:2] == ("release", "create"):
            state.created.append(args)
            return b""
        assert args[0] == "api" and args[1].startswith(ci.API + "/releases/assets/")
        return state.downloaded[int(args[1].rsplit("/", 1)[1])]

    def fetch(url):
        state.fetched.append(url)
        return io.BytesIO(state.public[url])

    monkeypatch.setattr(ci, "subprocess", SimpleNamespace(check_output=lambda *a, **kw: state.head))
    monkeypatch.setattr(ci, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(ci, "api", api)
    monkeypatch.setattr(ci, "gh", gh)
    monkeypatch.setattr(ci.updates, "fetch", fetch)
    monkeypatch.setattr(ci, "verified_release", lambda dist: BUILD.copy())
    return state


@pytest.mark.parametrize(
    "name,value",
    [
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_EVENT_NAME", "workflow_dispatch"),
        ("GITHUB_REPOSITORY", "fork/TraceDesk"),
        ("GITHUB_REF", "refs/heads/main"),
        ("GITHUB_REF", "refs/tags/v0.0.1"),
    ],
)
def test_only_official_matching_tag_push_can_publish(sandbox, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="tag"):
        ci.publish()
    assert not sandbox.created


@pytest.mark.parametrize("ref", ["head", "main", "tag"])
def test_every_ref_must_match_the_event(sandbox, ref):
    setattr(sandbox, ref, "b" * 40)
    with pytest.raises(ValueError, match="agree"):
        ci.publish()
    assert not sandbox.created


@pytest.mark.parametrize("tag,draft", [(ci.TAG, True), (ci.TAG, False), ("v99.0.0", False)])
def test_no_overwrite_or_downgrade(sandbox, tag, draft):
    sandbox.releases.append(dict(tag_name=tag, draft=draft, prerelease=False))
    with pytest.raises(ValueError, match="Refusing"):
        ci.publish()
    assert not sandbox.created


def test_stale_notes_heading_never_reaches_draft(sandbox):
    Path("RELEASE.md").write_text("### 循跡 v0.0.1", encoding="utf8")
    with pytest.raises(ValueError, match="heading"):
        ci.publish()
    assert not sandbox.created


@pytest.mark.parametrize(
    "changes", [dict(version="0.0.1"), dict(notes="other"), dict(size=2), dict(sha256="0" * 64)]
)
def test_valid_signature_must_match_release_inputs(sandbox, changes):
    (ci.DIST / "latest.json").write_bytes(sandbox.signed(**changes))
    with pytest.raises(ValueError, match="disagree"):
        ci.publish()
    assert not sandbox.created


@pytest.mark.parametrize("fault", ["missing", "extra", "prerelease", "binary", "signature"])
def test_never_publish_an_unverified_draft(sandbox, fault):
    if fault == "missing":
        sandbox.draft["assets"].pop()
    elif fault == "extra":
        sandbox.draft["assets"].append(dict(id=3, name="TraceDesk.build.json"))
    elif fault == "prerelease":
        sandbox.draft["prerelease"] = True
    elif fault == "binary":
        sandbox.downloaded[2] = b"X" + EXE[1:]
    else:
        doc = json.loads(sandbox.downloaded[1])
        doc["signature"] = "00" * 64
        sandbox.downloaded[1] = json.dumps(doc).encode()
    with pytest.raises((ValueError, ci.updates.Problem)):
        ci.publish()
    assert len(sandbox.created) == 1 and not sandbox.patches and not sandbox.fetched


def test_publish_exactly_two_artifacts_and_verify_public_download(sandbox):
    ci.publish()
    [create] = sandbox.created
    assert create[2:5] == (ci.TAG, str(ci.DIST / "TraceDesk.exe"), str(ci.DIST / "latest.json"))
    assert "--draft" in create and "--verify-tag" in create
    assert "TraceDesk.build.json" not in " ".join(create)
    [patch] = sandbox.patches
    assert "draft=false" in patch and "make_latest=true" in patch
    assert sandbox.fetched == list(sandbox.public)


def test_bad_public_download_fails_after_retry(sandbox):
    sandbox.public[ci.updates.LATEST] = b"{}"
    with pytest.raises(ci.updates.Problem):
        ci.publish()
    assert sandbox.fetched.count(ci.updates.LATEST) > 1 and len(sandbox.patches) == 1


@pytest.mark.parametrize("flag", ["--mcp", "--receive"])
def test_retired_launchers_exit_without_starting_the_app(flag, monkeypatch, tmp_path):
    import app

    home = tmp_path / "retired"
    monkeypatch.setattr(app.sys, "argv", ["TraceDesk.exe", flag, "--data-dir", str(home)])
    monkeypatch.setenv("TRACEDESK_HOME", str(home))
    assert app.main() == 2
    assert not home.exists()


@pytest.mark.parametrize(
    "override", [{}, {"version": "0.0.1"}, {"release": False}, {"snapshot": "失敗"}]
)
def test_manual_smoke_runs_an_isolated_offline_comparison(sandbox, monkeypatch, override):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")

    def run(cmd, *, cwd, env, check, **kwargs):
        assert cmd == [str((ci.DIST / "TraceDesk.exe").resolve()), "--self-test", "--offline"]
        assert env["CODEX_HOME"] == env["TRACEDESK_HOME"] == cwd
        assert check and env["QT_QPA_PLATFORM"] == "offscreen"
        result = dict(version=ci.VERSION, release=True, start="OK", snapshot="完成")
        (Path(cwd) / "self-test.txt").write_text(json.dumps(result | override), encoding="utf8")

    monkeypatch.setattr(ci.subprocess, "run", run, raising=False)
    if override:
        with pytest.raises(ValueError, match="Packaged"):
            ci.smoke()
    else:
        ci.smoke()
    assert not sandbox.created and not sandbox.patches and not sandbox.fetched

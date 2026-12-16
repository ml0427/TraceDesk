"""Synthetic signing keys, fake Windows profile and no external processes."""

import base64
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import build_info
import release
from tracedesk import VERSION, updates

RAW = bytes(range(32))
ENCODED = base64.b64encode(RAW).decode("ascii")
SECRET = "TRACEDESK_SIGNING_KEY_B64"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    env = {"LOCALAPPDATA": str(tmp_path), "SystemRoot": str(tmp_path / "mock-windows")}
    monkeypatch.setattr(release, "os", SimpleNamespace(environ=env))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    public = Ed25519PrivateKey.from_private_bytes(RAW).public_key().public_bytes_raw().hex()
    monkeypatch.setattr(updates, "PUBLIC_KEY", public)
    dist = tmp_path / "dist"
    dist.mkdir()
    notes = tmp_path / "notes.md"
    notes.write_text("更新說明", encoding="utf-8")
    local = tmp_path / "TraceDesk-Signing/ed25519.dpapi"
    verified = []

    def verify(path):
        if "--github-actions" in sys.argv:
            assert SECRET not in env
        verified.append(path.resolve())
        return {"size": 123, "sha256": "a" * 64}

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["release.py", *args])
        release.main()

    monkeypatch.setattr(build_info, "verified_release", verify)
    return SimpleNamespace(
        run=run, env=env, local=local, manifest=dist / "latest.json", verified=verified
    )


def test_actions_signs_verified_release_without_profile_or_child_process(cli):
    cli.env.clear()
    cli.env[SECRET] = ENCODED
    cli.run("--github-actions", "--notes", "notes.md")
    assert cli.verified == [cli.manifest.parent] and not cli.local.exists()
    assert updates.parse_manifest(cli.manifest.read_bytes()) == updates.Release(
        VERSION, "更新說明", 123, "a" * 64
    )


def test_actions_cannot_skip_build_verification(cli, monkeypatch):
    cli.env[SECRET] = ENCODED

    def reject(path):
        raise ValueError("未通過建置驗證")

    monkeypatch.setattr(build_info, "verified_release", reject)
    with pytest.raises(SystemExit, match="未通過建置驗證"):
        cli.run("--github-actions", "--notes", "notes.md")
    assert not cli.manifest.exists()


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "不合法",
        ENCODED + "\n",
        ENCODED + "=",
        ENCODED[:-2] + "9=",  # Same bytes with non-zero pad bits.
        base64.b64encode(RAW[:-1]).decode(),
        base64.b64encode(RAW * 2).decode(),
        base64.b64encode(RAW[::-1]).decode(),
    ],
)
def test_invalid_actions_key_is_fatal_without_fallback_or_disclosure(cli, capsys, value):
    cli.local.parent.mkdir()
    cli.local.write_bytes(b"fake-envelope")
    if value is not None:
        cli.env[SECRET] = value
    with pytest.raises(SystemExit, match="格式無效|核對簽章公鑰") as exc:
        cli.run("--github-actions", "--notes", "notes.md")
    output = "".join(capsys.readouterr()) + str(exc.value)
    assert "Traceback" not in output and (not value or value not in output)
    assert not cli.manifest.exists()


@pytest.mark.parametrize(
    "args",
    [
        ("--github-actions", "--init-key"),
        ("--github-actions", "--configure-github"),
        ("--configure-github", "--init-key"),
        ("--configure-github", "--notes", "notes.md"),
        ("--configure-github", "--dist", "dist"),
        ("--configure-gith",),
        ("--github-actions",),
        ("--configure-github",),  # Running inside Actions.
    ],
)
def test_mode_guards_precede_any_key_use(cli, args):
    cli.env["GITHUB_ACTIONS"] = "true"
    with pytest.raises(SystemExit) as exc:
        cli.run(*args)
    assert exc.value.code == 2
    assert not cli.local.exists() and not cli.manifest.exists() and not cli.verified


def test_local_init_and_signing_ignore_environment_secret(cli, monkeypatch, capsys):
    cli.env[SECRET] = "unused"
    calls = []

    def powershell(command, **options):
        assert SECRET not in options["env"]
        assert command[0].endswith("powershell.exe")
        calls.append(command[-1])
        protected = "::Protect(" in command[-1]
        data = b"fake-envelope" if protected else RAW
        return SimpleNamespace(stdout=base64.b64encode(data))

    monkeypatch.setattr(subprocess, "run", powershell)
    cli.run("--init-key")
    assert capsys.readouterr().out.strip() == updates.PUBLIC_KEY
    assert cli.local.read_bytes() == b"fake-envelope" and not cli.verified
    cli.run("--notes", "notes.md", "--dist", "dist")
    assert len(calls) == 3 and "::Unprotect(" in calls[-1]
    assert updates.parse_manifest(cli.manifest.read_bytes()).version == VERSION


@pytest.mark.parametrize("failure", [False, True])
def test_configure_uses_official_environment_and_stdin_only(cli, monkeypatch, capsys, failure):
    cli.local.parent.mkdir()
    cli.local.write_bytes(b"fake-envelope")
    cli.env.update(GH_HOST="untrusted.invalid", GH_REPO="other/project", GH_DEBUG="api")
    cli.env[SECRET] = "not-the-local-key"
    calls = []

    def gh(command, **kwargs):
        calls.append(command)
        assert command == [
            "gh",
            "secret",
            "set",
            SECRET,
            "--repo",
            "ml0427/TraceDesk",
            "--env",
            "release",
        ]
        assert kwargs.pop("input") == ENCODED.encode()
        assert ENCODED not in str(kwargs)
        env = kwargs["env"]
        assert env["GH_HOST"] == "github.com" and not {"GH_DEBUG", "GH_REPO", SECRET} & env.keys()
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL and kwargs["check"]
        if failure:
            raise subprocess.CalledProcessError(1, command, stderr=ENCODED.encode())

    monkeypatch.setattr(release, "dpapi", lambda data, action: RAW)
    monkeypatch.setattr(subprocess, "run", gh)
    if failure:
        with pytest.raises(SystemExit, match="設定 GitHub release 環境失敗") as exc:
            cli.run("--configure-github")
        assert ENCODED not in str(exc.value)
    else:
        cli.run("--configure-github")
    assert len(calls) == 1 and ENCODED not in "".join(capsys.readouterr())
    assert not cli.manifest.exists() and not cli.verified


@pytest.mark.parametrize("raw", [None, b"bad", RAW[::-1]])
def test_configure_never_replaces_a_missing_invalid_or_different_key(cli, monkeypatch, raw):
    if raw is not None:
        cli.local.parent.mkdir()
        cli.local.write_bytes(b"fake-envelope")
    monkeypatch.setattr(release, "dpapi", lambda data, action: raw)
    with pytest.raises(SystemExit, match="DPAPI|核對簽章公鑰"):
        cli.run("--configure-github")
    assert not cli.local.exists() if raw is None else cli.local.read_bytes() == b"fake-envelope"

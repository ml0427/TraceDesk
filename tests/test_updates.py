import base64
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tracedesk import handoff, updates
from tracedesk.files import Problem


@pytest.fixture
def signed(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(updates, "PUBLIC_KEY", key.public_key().public_bytes_raw().hex())

    def make(**fields):
        doc = {
            "version": "2.10.0",
            "notes": "循跡更新",
            "size": 3,
            "sha256": hashlib.sha256(b"abc").hexdigest(),
        }
        payload = json.dumps(doc | fields).encode()
        return json.dumps(
            dict(payload=base64.b64encode(payload).decode(), signature=key.sign(payload).hex())
        ).encode()

    return make


def test_upgrade_checks_signed_metadata_before_fetching(signed, monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "VERSION", "2.9.99")
    calls = []

    def fetch(url):
        calls.append(url)
        return io.BytesIO(signed() if len(calls) == 1 else b"abc")

    monkeypatch.setattr(updates, "fetch", fetch)
    r = updates.latest()
    assert r.newer() and r.notes == "循跡更新"
    progress = []
    temp = updates.download(r, tmp_path, lambda _, n: progress.append(n))
    assert temp.read_bytes() == b"abc" and progress[-1] == 100
    assert calls == [updates.LATEST, updates.RELEASES + "/download/v2.10.0/TraceDesk.exe"]


@pytest.mark.parametrize(
    "fields",
    [
        dict(version="../x"),
        dict(version="1.2"),
        dict(size=True),
        dict(size=-5),
        dict(sha256="x"),
        dict(url="http://invalid"),
        dict(notes=[]),
        dict(version="3.4.5-beta"),
    ],
)
def test_malformed_release(signed, fields):
    with pytest.raises(Problem):
        updates.parse_manifest(signed(**fields))


def test_bad_signature(signed):
    doc = json.loads(signed())
    doc["payload"] = json.loads(signed(version="999.0.0"))["payload"]
    for data in (json.dumps(doc).encode(), b"{}", b"x" * 70000):
        with pytest.raises(Problem):
            updates.parse_manifest(data)


@pytest.mark.parametrize("body", [b"ab", b"abcd", b"xyz", None])
def test_no_partial_update(tmp_path, monkeypatch, body, signed):
    monkeypatch.setattr(updates, "VERSION", "2.3.0")

    class Broken(io.BytesIO):
        def read(self, n):
            raise TimeoutError

    monkeypatch.setattr(updates, "fetch", lambda _: io.BytesIO(body) if body else Broken())
    with pytest.raises((Problem, TimeoutError)):
        updates.download(updates.parse_manifest(signed()), tmp_path, lambda *_: None)
    assert not list(tmp_path.iterdir())


def test_no_downgrade(signed, monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "VERSION", "2.3.0")
    monkeypatch.setattr(updates, "fetch", lambda _: pytest.fail("unexpected fetch"))
    for version in ("2.3.0", "1.99.99"):
        with pytest.raises(Problem):
            updates.download(updates.parse_manifest(signed(version=version)), tmp_path, None)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaged bridge")
def test_legacy_mcp_migration_is_explicit(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    app = tmp_path / "TraceDesk.exe"
    helper = tmp_path / "TraceDesk-MCP.exe"
    embed = tmp_path / "bundle"
    embed.mkdir()
    (embed / helper.name).write_bytes(b"bundled")
    monkeypatch.setattr(sys, "executable", str(app))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(embed), raising=False)
    monkeypatch.setattr(handoff, "find_codex", lambda: "codex")
    transport = dict(type="stdio", command=str(app), args=["--mcp"])

    def run(cmd, **opts):
        if cmd[2] == "add":
            assert cmd[3:] == ["tracedesk", "--", str(helper), "--mcp"]
            transport["command"] = cmd[5]
        data = [dict(name="tracedesk", transport=transport)]
        return CompletedProcess(cmd, 0, json.dumps(data).encode())

    monkeypatch.setattr(handoff.subprocess, "run", run)
    assert handoff.install(None) == "legacy"
    assert not helper.exists()
    handoff.install()
    assert handoff.install(None) is True
    assert Path(transport["command"]).read_bytes() == b"bundled"

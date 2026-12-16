import base64
import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import build_info
import tracedesk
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


def test_only_explicit_packaged_release_has_release_identity(monkeypatch, tmp_path):
    marker = tmp_path / tracedesk.BUNDLE_MARKER
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert not tracedesk.packaged_release()
    for content in ("bad json", "null", '{"mode":"release","version":"0.0.0"}'):
        marker.write_text(content)
        assert not tracedesk.packaged_release()
    for release in (False, True):
        marker.write_text(json.dumps(build_info.build_marker(release)))
        assert tracedesk.packaged_release() is release
    monkeypatch.setattr(sys, "frozen", False)
    assert not tracedesk.packaged_release()


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("a=1")
    dist = tmp_path / "dist"
    dist.mkdir()
    exe = dist / "TraceDesk.exe"
    exe.write_bytes(b"fixture")
    monkeypatch.setattr(build_info, "HERE", root)
    embedded = build_info.build_marker(True)

    def archive(name):
        assert Path(name) == exe

        def extract(key):
            assert key == tracedesk.BUNDLE_MARKER
            return json.dumps(embedded).encode()

        return SimpleNamespace(extract=extract)

    monkeypatch.setattr(build_info, "CArchiveReader", archive)
    return dist, embedded


def test_release_requires_record_and_fresh_inputs(artifact):
    dist, marker = artifact
    with pytest.raises(ValueError, match="建置紀錄"):
        build_info.verified_release(dist)
    build_info.record_build(dist, marker)
    info = build_info.verified_release(dist)
    assert info["sha256"] == hashlib.sha256(b"fixture").hexdigest()
    assert info["size"] == 7 and info["version"] == tracedesk.VERSION
    (build_info.HERE / "app.py").write_text("a=2")
    with pytest.raises(ValueError, match="來源不符"):
        build_info.verified_release(dist)


@pytest.mark.parametrize("change", ["binary", "version", "channel", "record"])
def test_reject_mismatched_artifact(artifact, change):
    dist, marker = artifact
    build_info.record_build(dist, marker)
    if change == "binary":
        (dist / "TraceDesk.exe").write_bytes(b"changed")
    elif change == "version":
        marker["version"] = "0.0.1"
    elif change == "channel":
        marker["mode"] = "local"
    else:
        record = dist / build_info.BUILD_RECORD
        record.write_text(json.dumps(json.loads(record.read_bytes()) | {"sha256": "0" * 64}))
    with pytest.raises(ValueError, match="不符"):
        build_info.verified_release(dist)


def test_local_build_rejected_before_signing(artifact, tmp_path, monkeypatch):
    import release

    dist, marker = artifact
    marker["mode"] = "local"
    build_info.record_build(dist, marker)
    notes = tmp_path / "notes.md"
    notes.write_text("notes")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty"))
    monkeypatch.setattr(sys, "argv", ["release.py", "--dist", str(dist), "--notes", str(notes)])
    monkeypatch.setattr(release, "dpapi", lambda *_: pytest.fail("unexpected key access"))
    with pytest.raises(SystemExit, match="本機開發版不能簽署"):
        release.main()
    assert not (dist / "latest.json").exists()


@pytest.mark.parametrize("release", [False, True])
def test_switching_local_build_requires_explicit_consent(qtbot, monkeypatch, tmp_path, release):
    from PySide6.QtWidgets import QWidget

    from tracedesk import update_ui

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.busy = owner.watching = owner.closing = False
    owner.db = SimpleNamespace(pref=lambda *_: False, next_handoff=lambda: None)
    owner.drafts = {}
    owner.save_draft = lambda: None
    monkeypatch.setattr(update_ui, "IS_RELEASE", release)
    monkeypatch.setattr(
        update_ui, "sys", SimpleNamespace(frozen=True, executable=str(tmp_path / "TraceDesk.exe"))
    )
    jobs, prompts = [], []
    monkeypatch.setattr(update_ui, "Job", lambda *args: jobs.append(args))
    monkeypatch.setattr(update_ui, "confirm", lambda *args: prompts.append(args) or False)
    controller = update_ui.UpdateController(owner)
    controller.checked(updates.Release("99.0.0", "notes", 4, "a" * 64))
    dialog = controller.dialog
    assert dialog.warning.isHidden() is release
    dialog.action.click()
    if release:
        assert not prompts and len(jobs) == 1
        assert dialog.action.text() == "更新並重新開啟"
        return
    assert not jobs and not controller.downloading
    assert "切換到正式版" in dialog.action.text()
    assert "取代" in prompts[0][2] and prompts[0][-1] == "保留開發版"
    owner.drafts["demo"] = ("unsaved",)
    monkeypatch.setattr(update_ui, "confirm", lambda *args: prompts.append(args) or True)
    dialog.action.click()
    assert len(prompts) == 2 and "草稿" in prompts[-1][2] and "取代" in prompts[-1][2]
    assert controller.downloading and len(jobs) == 1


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

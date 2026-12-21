import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QFile, QFileInfo

from tracedesk.desktop_shortcut import sync_shortcut

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="QFile.link creates .lnk on Windows"
)


@pytest.fixture
def install(tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    executable = tmp_path / "TraceDesk.exe"
    executable.touch()
    return desktop, executable


def link(path, target):
    assert QFile.link(str(target), str(path))
    assert Path(QFileInfo(str(path)).symLinkTarget()) == target
    return path.read_bytes()


@pytest.mark.parametrize("name", ["循跡 TraceDesk", "TraceDesk", "循跡"])
def test_rename_preserves_shortcut_across_restarts_and_upgrades(install, name):
    desktop, exe = install
    shortcut = desktop / f"{name}.lnk"
    original = link(shortcut, exe)
    file_id = shortcut.stat().st_ino
    for version in ("2.9.0", "2.9.0", "2.10.1"):
        sync_shortcut(desktop, exe, version)
        renamed = desktop / f"{name} v{version}.lnk"
        assert list(desktop.iterdir()) == [renamed]
        assert renamed.stat().st_ino == file_id
        assert renamed.read_bytes() == original
        assert Path(QFileInfo(str(renamed)).symLinkTarget()) == exe


def test_occupied_name_preserves_both_shortcuts(install):
    desktop, exe = install
    old = desktop / "循跡 TraceDesk v2.8.0.lnk"
    occupied = desktop / "循跡 TraceDesk v2.9.0.lnk"
    other = exe.with_name("Other.exe")
    other.touch()
    before = {old: link(old, exe), occupied: link(occupied, other)}
    sync_shortcut(desktop, exe, "2.9.0")
    assert {p: p.read_bytes() for p in desktop.iterdir()} == before


def test_other_installation_and_custom_names_are_untouched(install):
    desktop, exe = install
    other = exe.parent / "other" / exe.name
    other.parent.mkdir()
    other.touch()
    standard = desktop / "循跡 TraceDesk.lnk"
    custom = desktop / "循跡 TraceDesk v2.8.0 測試.lnk"
    before = {standard: link(standard, other), custom: link(custom, exe)}
    sync_shortcut(desktop, exe, "2.9.0")
    assert {p: p.read_bytes() for p in desktop.iterdir()} == before


def test_no_shortcut_is_created(install):
    desktop, exe = install
    sync_shortcut(desktop, exe, "2.9.0")
    assert not list(desktop.iterdir())

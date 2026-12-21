"""Keep an existing Windows desktop shortcut in sync with its installed release."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from PySide6.QtCore import QFileInfo, QStandardPaths, QThreadPool

from . import IS_RELEASE, VERSION

_NAME = re.compile(r"(循跡 TraceDesk|TraceDesk|循跡)(?: v[0-9]+\.[0-9]+\.[0-9]+)?\.lnk", re.I)


def sync_shortcut(desktop: Path, executable: Path, version: str):
    """Rename the link itself to preserve its icon, arguments and working directory."""
    if executable.name.casefold() != "tracedesk.exe":
        return
    for link in desktop.glob("*.lnk"):
        match = _NAME.fullmatch(link.name)
        if not match:
            continue
        updated = link.with_name(f"{match[1]} v{version}.lnk")
        try:
            if updated == link or updated.exists() or link.is_symlink() or not link.is_file():
                continue
            target = QFileInfo(str(link)).symLinkTarget()
            if target and Path(target) == executable:
                # On Windows rename also refuses a destination created after the check.
                link.rename(updated)
        except OSError:
            # OneDrive may temporarily lock a shortcut. Retry on the next launch.
            continue


def refresh_desktop_shortcut():
    if not IS_RELEASE or os.name != "nt":
        return
    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
    if folder:
        QThreadPool.globalInstance().start(
            lambda: sync_shortcut(Path(folder), Path(sys.executable), VERSION)
        )

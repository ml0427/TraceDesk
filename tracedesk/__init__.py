"""循跡 TraceDesk — project memory and independent review."""

import json
import sys
from pathlib import Path

VERSION = "2.11.0"
BUNDLE_MARKER = "TraceDesk-build.json"


def packaged_release():
    """Source runs and unidentified bundles get the local-build update guard."""
    root = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not root:
        return False
    try:
        info = json.loads((Path(root) / BUNDLE_MARKER).read_bytes())
    except (OSError, ValueError):
        return False
    return (
        isinstance(info, dict) and info.get("mode") == "release" and info.get("version") == VERSION
    )


IS_RELEASE = packaged_release()
DISPLAY_VERSION = f"v{VERSION} · " + ("正式版" if IS_RELEASE else "本機開發版")

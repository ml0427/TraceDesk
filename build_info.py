"""Build-time checks. Only the embedded marker travels with TraceDesk.exe."""

import hashlib
import json
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

from tracedesk import BUNDLE_MARKER, VERSION

HERE = Path(__file__).resolve().parent
BUILD_RECORD = "TraceDesk.build.json"


def source_digest():
    """Check the application sources and packaged inputs without requiring a Git checkout."""
    inputs = [
        "app.py",
        "build.py",
        "build_info.py",
        "README.md",
        "requirements*.txt",
        "tracedesk/**/*.py",
        "native/*.cs",
        "LICENSE",
        "LICENSES/**/*",
    ]
    files = sorted(p for pattern in inputs for p in HERE.glob(pattern) if p.is_file())
    result = hashlib.sha256()
    for path in files:
        result.update(path.relative_to(HERE).as_posix().encode() + b"\0")
        result.update(hashlib.sha256(path.read_bytes()).digest())
    return result.hexdigest()


def build_marker(release):
    return dict(mode="release" if release else "local", version=VERSION, source=source_digest())


def artifact_info(dist, expected):
    exe = dist / "TraceDesk.exe"
    try:
        marker = json.loads(CArchiveReader(str(exe)).extract(BUNDLE_MARKER))
    except Exception as exc:
        raise ValueError("無法核對 TraceDesk.exe 內嵌的建置資訊，請重新打包。") from exc
    if marker != expected:
        raise ValueError("執行檔的建置模式、版本或來源不符，請重新打包。")
    data = exe.read_bytes()
    return dict(**expected, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def record_build(dist, marker):
    info = artifact_info(dist, marker)
    (dist / BUILD_RECORD).write_text(json.dumps(info, indent=2), encoding="utf8")


def verified_release(dist):
    try:
        record = json.loads((dist / BUILD_RECORD).read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError("找不到有效建置紀錄，請執行 python build.py --release。") from exc
    if not isinstance(record, dict) or record.get("mode") != "release":
        raise ValueError("本機開發版不能簽署，請執行 python build.py --release。")
    info = artifact_info(dist, build_marker(True))
    if info != record:
        raise ValueError("執行檔與建置紀錄不符，請以 --release 重新打包。")
    return info

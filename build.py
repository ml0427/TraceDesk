"""Rebuild a portable Windows application from this directory."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=HERE / "build")
    parser.add_argument("--dist", type=Path, default=HERE / "dist")
    args = parser.parse_args()
    build = args.work.resolve()
    build.mkdir(parents=True, exist_ok=True)
    icon = build / "TraceDesk.ico"
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    if os.name == "nt":
        # Qt targets Windows' ICU. Do not let unrelated programs on PATH
        # (e.g. Poppler) inject incompatible ICU/zlib binaries into the bundle.
        win = Path(os.environ["SystemRoot"])
        os.environ["PATH"] = os.pathsep.join(
            map(str, (Path(sys.executable).parent, Path(sys.base_prefix), win / "System32", win))
        )
    from PySide6.QtWidgets import QApplication

    from tracedesk.ui_kit import logo

    app = QApplication([])
    if not logo().pixmap(256, 256).save(str(icon), "ICO"):
        raise RuntimeError("圖示建立失敗")
    app.quit()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--noupx",
        "--name",
        "TraceDesk",
        "--icon",
        str(icon),
        "--distpath",
        str(args.dist.resolve()),
        "--workpath",
        str(build),
        "--specpath",
        str(build),
        "--add-data",
        str(HERE / "README.md") + os.pathsep + ".",
        "--add-data",
        str(HERE / "LICENSES") + os.pathsep + "LICENSES",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "httpx",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "PySide6.QtNetwork",
        "--exclude-module",
        "PySide6.QtQml",
        "--exclude-module",
        "PySide6.QtQuick",
        "--exclude-module",
        "PySide6.QtOpenGL",
        str(HERE / "app.py"),
    ]
    subprocess.run(cmd, cwd=HERE, check=True)


if __name__ == "__main__":
    main()

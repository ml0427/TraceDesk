"""Rebuild a portable Windows application from this directory."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from build_info import build_marker, record_build
from tracedesk import BUNDLE_MARKER, VERSION

HERE = Path(__file__).resolve().parent
PRODUCT = "TraceDesk"
PUBLISHER = "ml0427"


def app_version_file(build):
    """Write the Windows version resource consumed by PyInstaller."""
    from PyInstaller.utils.win32 import versioninfo as vi

    major, minor, patch = map(int, VERSION.split("."))
    version = (major, minor, patch, 0)
    fields = {
        "CompanyName": PUBLISHER,
        "ProductName": PRODUCT,
        "FileDescription": "循跡 TraceDesk 專案記憶與程式碼審查",
        "InternalName": PRODUCT,
        "OriginalFilename": f"{PRODUCT}.exe",
        "FileVersion": VERSION,
        "ProductVersion": VERSION,
    }
    strings = [vi.StringStruct(key, value) for key, value in fields.items()]
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=version, prodvers=version),
        kids=[
            vi.StringFileInfo([vi.StringTable("040404B0", strings)]),
            vi.VarFileInfo([vi.VarStruct("Translation", [0x0404, 1200])]),
        ],
    )
    path = build / "TraceDesk.version.txt"
    path.write_text(str(info), encoding="utf8")
    return path


def helper_assembly_info(binary, description):
    """The C# compiler maps AssemblyTitle to the Windows file description."""
    path = binary.with_suffix(".AssemblyInfo.cs")
    path.write_text(
        f"""using System.Reflection;
[assembly: AssemblyCompany("{PUBLISHER}")]
[assembly: AssemblyProduct("{PRODUCT}")]
[assembly: AssemblyTitle("{description}")]
[assembly: AssemblyVersion("{VERSION}.0")]
[assembly: AssemblyFileVersion("{VERSION}")]
[assembly: AssemblyInformationalVersion("{VERSION}")]
""",
        encoding="utf8",
    )
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=HERE / "build")
    parser.add_argument("--dist", type=Path, default=HERE / "dist")
    parser.add_argument(
        "--release", action="store_true", help="建置供簽署的正式版，預設為本機開發版"
    )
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
    if os.name != "nt":
        raise RuntimeError("請在 Windows 建置循跡")
    marker = build_marker(args.release)
    metadata = build / BUNDLE_MARKER
    metadata.write_text(json.dumps(marker), encoding="utf8")
    csc = win / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    helpers = []
    for name, source, description in [
        ("MCP", "Mcp", "TraceDesk 與 Codex 的 MCP 交接程式"),
        ("Updater", "Updater", "TraceDesk 更新程式"),
    ]:
        binary = build / f"{PRODUCT}-{name}.exe"
        subprocess.run(
            [
                str(csc),
                "/nologo",
                "/optimize+",
                "/codepage:65001",
                "/target:winexe",
                f"/out:{binary}",
                str(helper_assembly_info(binary, description)),
                str(HERE / f"native/{source}.cs"),
            ],
            check=True,
        )
        helpers.extend(["--add-data", str(binary) + os.pathsep + "."])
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
        *helpers,
        "--copy-metadata",
        "cryptography",
        "--copy-metadata",
        "cffi",
        "--copy-metadata",
        "pycparser",
        "--windowed",
        "--noupx",
        "--name",
        PRODUCT,
        "--version-file",
        str(app_version_file(build)),
        "--icon",
        str(icon),
        "--distpath",
        str(args.dist.resolve()),
        "--workpath",
        str(build),
        "--specpath",
        str(build),
        "--add-data",
        str(metadata) + os.pathsep + ".",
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
    record_build(args.dist.resolve(), marker)
    print("已建置正式版，仍需簽署及發布。" if args.release else "已建置本機開發版。")


if __name__ == "__main__":
    main()

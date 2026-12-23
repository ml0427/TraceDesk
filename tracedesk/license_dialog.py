"""Read local license texts in both a checkout and the Windows bundle."""

from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from PySide6.QtWidgets import QDialog, QTabWidget, QWidget

from .ui_kit import btn, col, combo, label, put, row, view

ROOT = Path(__file__).resolve().parents[1]
NOTICES = {
    "元件與原始碼": "LICENSES/THIRD_PARTY.txt",
    "Qt、PySide6、Shiboken  ·  LGPL v3": "LICENSES/LGPL-3.0.txt",
    "LGPL 引用條款  ·  GPL v3": "LICENSES/GPL-3.0.txt",
    "Python": "LICENSES/Python.txt",
    "PyInstaller": "LICENSES/PyInstaller.txt",
    "cryptography": ("cryptography", "LICENSE"),
    "cryptography、OpenSSL 3  ·  Apache 2.0": ("cryptography", "LICENSE.APACHE"),
    "cryptography  ·  BSD 3-Clause": ("cryptography", "LICENSE.BSD"),
    "cffi": ("cffi", "LICENSE"),
    "pycparser": ("pycparser", "LICENSE"),
}


def license_text(source):
    try:
        if isinstance(source, str):
            return (ROOT / source).read_text(encoding="utf-8-sig")
        package, filename = source
        text = distribution(package).read_text("licenses/" + filename)
        if text:
            return text
    except (OSError, UnicodeError, PackageNotFoundError):
        pass
    return "無法讀取授權文件，請確認安裝檔是否完整。"


class LicenseDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("授權條款  ·  循跡")
        self.resize(680, 540)
        tabs = QTabWidget()
        terms = view(license_text("LICENSE"))
        terms.setAccessibleName("循跡使用授權")
        tabs.addTab(terms, "循跡使用授權")
        third_party = QWidget()
        tabs.addTab(third_party, "第三方授權")
        picker = combo(list(NOTICES))
        picker.setAccessibleName("第三方授權文件")
        content = view()
        content.setAccessibleName("第三方授權內容")

        def show_notice(name):
            content.setPlainText(license_text(NOTICES[name]))

        picker.currentTextChanged.connect(show_notice)
        show_notice(picker.currentText())
        put(col(third_party), picker, (content, 1))
        put(
            col(self, 12, 16),
            (tabs, 1),
            put(
                row(),
                label("Qt、PySide6、Shiboken 採用 LGPLv3。", "small"),
                None,
                btn("關閉", self.accept),
            ),
        )

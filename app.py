"""TraceDesk desktop entry point."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path


def main():
    # A retired launcher must never open a desktop window or access project data.
    if "--mcp" in sys.argv or "--receive" in sys.argv:
        return 2
    test = "--self-test" in sys.argv
    offline = "--offline" in sys.argv
    if (test and not os.getenv("TRACEDESK_HOME")) or (offline and not test):
        return 2
    from PySide6.QtCore import QLockFile, Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from tracedesk.store import Store, app_dir
    from tracedesk.ui_kit import info, theme
    from tracedesk.window import Main

    if os.name == "nt":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TraceDesk.Desktop.1")
    app = QApplication(sys.argv)
    theme(app)
    home = app_dir()
    home.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(home / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        info(None, "這個資料目錄已在使用。請查看工作列或系統匣的循跡視窗。")
        return 1

    def error(tp, exc, tb):
        if test:
            import traceback

            (home / "self-test-error.txt").write_text(
                "".join(traceback.format_exception(tp, exc, tb)), encoding="utf8"
            )
            if sys.stderr:
                sys.__excepthook__(tp, exc, tb)
            app.exit(2)
            return
        if not getattr(sys, "frozen", False):
            sys.__excepthook__(tp, exc, tb)
        info(None, "操作未完成。\n" + str(exc))

    sys.excepthook = error
    try:
        tmp = tempfile.TemporaryDirectory(prefix="tracedesk-check-") if test else None
        win = Main(Store(tmp.name if test else home), check_login=not test)
        if test:
            win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        win.show()
        if not test:
            from tracedesk.desktop_shortcut import refresh_desktop_shortcut

            QTimer.singleShot(0, refresh_desktop_shortcut)
        if test:
            from tracedesk import IS_RELEASE, VERSION
            from tracedesk.bridge import Codex
            from tracedesk.engine import LOCAL, Pipeline
            from tracedesk.files import git
            from tracedesk.sample import create_demo

            def smoke():
                assert not win.grab().isNull() and win.dash.go.text() == "開始審查"
                result = {"start": "OK", "version": VERSION, "release": IS_RELEASE}
                pid = create_demo(win.db)
                win.refresh(pid)
                rid = win.db.new_run(pid, LOCAL, "")
                result["snapshot"] = Pipeline(win.db, rid).execute()
                assert result["snapshot"] == "完成"
                assert len(win.db.run(rid)["result"]["changes"]) == 2
                win.navigate(1)
                assert len(win.memory.left.entries) >= 4
                win.home_button.click()
                assert win.welcome.isVisible() and win.pid is None
                win.welcome.resume.click()
                assert (
                    win.pid == pid and win.dash.isVisible() and win.db.run(rid)["state"] == "完成"
                )
                result["home"] = "返回與重開成功"
                if not offline:
                    result["login"] = Codex().status()
                result["git"] = git(Path(tmp.name), "--version").decode().strip()
                if hasattr(sys, "_MEIPASS"):
                    assert (Path(sys._MEIPASS) / "README.md").is_file()
                (home / "self-test.txt").write_text(
                    json.dumps(result, ensure_ascii=False), encoding="utf8"
                )
                win.close()

            QTimer.singleShot(550, smoke)
        return app.exec()
    finally:
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())

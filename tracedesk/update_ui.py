"""Manual and automatic checks share the same non-blocking request."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QProgressBar

from . import DISPLAY_VERSION, IS_RELEASE, updates
from .ui_kit import Job, btn, col, confirm, label, put, row, view

LOCAL_WARNING = "切換到正式版會取代目前的本機開發版，尚未發布的功能可能消失。"


class UpdateDialog(QDialog):
    def __init__(self, controller):
        super().__init__(controller.owner)
        self.controller = controller
        self.setWindowTitle("軟體更新  ·  循跡")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setMinimumWidth(445)
        self.status = label("", "mint", True)
        self.warning = label(LOCAL_WARNING, "muted", True)
        self.warning.setVisible(not IS_RELEASE)
        self.notes = view()
        self.notes.setFixedHeight(156)
        self.auto = QCheckBox("啟動循跡時自動檢查更新")
        self.auto.setChecked(controller.owner.db.pref("update_auto", True))
        self.auto.toggled.connect(
            lambda enabled: controller.owner.db.set_pref("update_auto", enabled)
        )
        self.progress = QProgressBar()
        self.progress.hide()
        self.action = btn("檢查更新", self.activate, "primary")
        self.later = btn("關閉", self.dismiss, "plain")
        put(
            col(self, 14, 20),
            label("循跡  ·  " + DISPLAY_VERSION, "section"),
            self.warning,
            self.status,
            self.notes,
            self.progress,
            self.auto,
            put(row(), None, self.later, self.action),
        )

    def render(self):
        c = self.controller
        release = c.available
        self.notes.setVisible(bool(release))
        self.notes.setPlainText(release.notes.replace("### ", "") if release else "")
        self.progress.setVisible(c.downloading)
        self.later.setText("稍後再說" if release else "關閉")
        self.later.setEnabled(not c.downloading)
        install_label = "更新並重新開啟" if IS_RELEASE else "切換到正式版…"
        self.action.setText(install_label if release else "重新檢查")
        self.action.setEnabled(not c.checking and not c.downloading)
        self.status.setText(c.status)
        self.adjustSize()

    def activate(self):
        if self.controller.available:
            self.controller.install()
        else:
            self.controller.check()

    def dismiss(self):
        c = self.controller
        if c.available:
            c.owner.db.set_pref("update_skipped", c.available.version)
        self.reject()

    def reject(self):
        if not self.controller.downloading:
            super().reject()


class UpdateController(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.reminding = False
        self.checking = False
        self.downloading = False
        self.available = None
        self.status = ""
        self.dialog = UpdateDialog(self)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.notify)

    def schedule(self):
        if getattr(sys, "frozen", False) and os.name == "nt" and "--self-test" not in sys.argv:
            QTimer.singleShot(5000, self.automatic)

    def automatic(self):
        if not self.owner.closing and not self.status and self.dialog.auto.isChecked():
            self.check()

    def manual(self):
        self.reminding = False
        self.delay.stop()
        self.check()
        self.show_dialog()

    def show_dialog(self):
        self.dialog.render()
        self.dialog.show()
        self.dialog.raise_()

    def check(self):
        if self.checking or self.downloading:
            return
        self.available = None
        self.checking = True
        self.status = "正在向 GitHub 檢查更新…"
        self.dialog.render()
        Job(self.owner, lambda _: updates.latest(), self.checked, self.failed)

    def checked(self, release):
        self.checking = False
        self.available = release if release.newer() else None
        if self.available:
            self.status = f"發現新版  v{release.version}   ·   按下更新後才會下載。"
            if not IS_RELEASE:
                self.status = f"有較新的正式版 v{release.version}。確認切換後才會下載。"
        else:
            self.status = "你使用的已是最新版本。" if IS_RELEASE else "目前沒有版本號更高的正式版。"
        self.dialog.render()
        if not self.dialog.isVisible():
            self.notify()

    def notify(self):
        w = self.owner
        if (
            w.closing
            or not self.available
            or not self.dialog.auto.isChecked()
            or self.available.version == w.db.pref("update_skipped")
        ):
            return
        if (
            w.busy
            or w.watching
            or not w.isVisible()
            or w.isMinimized()
            or QApplication.activeModalWidget()
            or w.db.next_handoff()
        ):
            self.delay.start(3000)
            return
        self.reminding = True
        self.show_dialog()

    def yield_to_handoff(self):
        if (
            self.reminding
            and not self.downloading
            and QApplication.activeModalWidget() is self.dialog
            and self.owner.db.next_handoff()
        ):
            self.dialog.reject()
            self.delay.start(3000)

    def failed(self, message):
        self.checking = self.downloading = False
        self.status = message
        self.dialog.render()

    def install(self):
        w = self.owner
        if not self.available or self.downloading or w.closing:
            return
        if w.busy or w.watching or w.db.next_handoff():
            self.failed("請先完成目前的審查或同步，稍後再按更新。")
            return
        if (
            not getattr(sys, "frozen", False)
            or Path(sys.executable).name.lower() != "tracedesk.exe"
        ):
            self.failed("請使用打包後的 TraceDesk.exe。若下載時改了檔名，請先改回原名。")
            return
        w.save_draft()
        warnings = [] if IS_RELEASE else [LOCAL_WARNING]
        if any(draft[0].strip() for draft in w.drafts.values()):
            warnings.append("重開後工作台的暫存文字會消失。請先保留需要的草稿。")
        if warnings and not confirm(
            self.dialog,
            "更新前確認" if IS_RELEASE else f"切換到正式版 v{self.available.version}？",
            "\n\n".join(warnings),
            "繼續更新" if IS_RELEASE else "切換並重新開啟",
            "先返回" if IS_RELEASE else "保留開發版",
        ):
            return
        self.downloading = True
        self.status = "正在下載更新並驗證檔案…"
        self.dialog.progress.setValue(0)
        self.dialog.render()
        release = self.available
        Job(
            w,
            lambda emit: updates.download(release, Path(sys.executable).parent, emit),
            self.ready,
            self.failed,
            lambda _, n: self.dialog.progress.setValue(n),
        )

    def ready(self, temp):
        w = self.owner
        try:
            if w.closing or w.busy or w.db.next_handoff():
                temp.unlink(missing_ok=True)
                self.failed("有待處理的任務，請在審查完成後再更新。")
                return
            updates.start_update(temp, self.available)
        except Exception as exc:
            temp.unlink(missing_ok=True)
            self.failed("無法啟動更新，原版本未變更。\n" + str(exc))
            return
        self.downloading = False
        self.dialog.accept()
        w.close()

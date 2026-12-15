"""Confirm new project paths before reading any of their contents."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QListWidget, QListWidgetItem

from .display_order import path_key
from .ui_kit import Tick, btn, col, label, put, row


class IndexDialog(QDialog):
    def __init__(self, owner, paths):
        super().__init__(owner)
        self.setWindowTitle("確認新增檔案  ·  循跡")
        self.resize(740, 510)
        self.selected: set[str] = set()
        self.dismissed: set[str] = set()
        self.files = QListWidget()
        self.files.setAccessibleName("待確認的新增檔案")
        self.files.setWordWrap(False)
        self.files.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.files.setHorizontalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        for path in sorted(set(paths), key=path_key):
            item = QListWidgetItem(path)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.files.addItem(item)

        self.remember = Tick("下次不再詢問未勾選的檔案")
        put(
            col(self, 10, 18),
            put(
                row(),
                label(f"新增檔案  ({self.files.count():,})", "section"),
                None,
                btn("全選", lambda: self.check_all(Qt.CheckState.Checked), "link"),
                btn("取消全選", lambda: self.check_all(Qt.CheckState.Unchecked), "plain"),
            ),
            label(
                "勾選的檔案會加入專案索引，適用於本次及後續審查。未勾選的檔案只列出路徑，不讀取內容。",
                "muted",
                True,
            ),
            (self.files, 1),
            self.remember,
            put(
                row(),
                None,
                btn("取消", self.reject, "plain"),
                btn("確認並繼續", self.accept, "primary"),
            ),
        )

    def check_all(self, state):
        for i in range(self.files.count()):
            self.files.item(i).setCheckState(state)

    def accept(self):
        for i in range(self.files.count()):
            item = self.files.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                self.selected.add(item.text())
            elif self.remember.isChecked():
                self.dismissed.add(item.text())
        super().accept()

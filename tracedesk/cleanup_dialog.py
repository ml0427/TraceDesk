"""Manual cleanup of a project's unreferenced local snapshots."""

from datetime import datetime, timedelta
from html import escape

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QHeaderView, QTreeWidget, QTreeWidgetItem

from .activity_view import ShortLine
from .ui_kit import DIM, MINT, Job, btn, col, confirm, label, put, row
from .version_cleanup import delete_versions, preview_versions

WARNING = "刪除的版本快照和該版記憶無法復原。Git、原始檔和任務紀錄都會保留。"


class CleanupDialog(QDialog):
    def __init__(self, parent, store, project):
        super().__init__(parent)
        self.store = store
        self.pid = project["id"]
        self.name = project["label"]
        self.working = False
        self.deleted_count = 0
        self.choices = []
        self.setWindowTitle("清理舊版本  ·  循跡")
        screen = self.screen().availableGeometry()
        self.resize(min(800, screen.width() - 48), min(510, screen.height() - 48))
        title = ShortLine(middle=True)
        title.setObjectName("section")
        title.show_text(self.name)
        self.refresh = btn("重新整理", self.load, "link")
        self.status = label("", "muted", True)
        self.older = btn("勾選 30 天前", lambda: self.select("old"))
        self.all = btn("全選可刪版本", lambda: self.select("all"))
        self.clear = btn("取消勾選", lambda: self.select("none"), "plain")
        self.table = QTreeWidget()
        self.table.setAccessibleName("專案版本與保護原因")
        self.table.setHeaderLabels(["建立時間", "版本", "檔案", "記憶", "用途", "清理狀態"])
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setColumnWidth(4, 125)
        for i in range(4):
            self.table.header().setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemChanged.connect(self.update_selection)
        self.selection = label("", "mint")
        self.cancel = btn("關閉", self.reject, "plain")
        self.remove = btn("刪除勾選版本", self.delete_selected, "danger")
        put(
            col(self, 9, 16),
            put(row(), (title, 1), self.refresh),
            self.status,
            put(row(), self.older, self.all, self.clear, None),
            (self.table, 1),
            label(WARNING, "muted", True),
            put(row(), (self.selection, 1), self.cancel, self.remove),
        )
        self.load()

    def done(self, result):
        if not self.working:
            super().done(result)

    def set_working(self, working, message):
        self.working = working
        self.status.setText(message)
        for widget in (self.table, self.refresh, self.cancel):
            widget.setEnabled(not working)
        self.update_selection()

    def load(self, notice=""):
        if self.working:
            return
        self.table.clear()
        self.choices.clear()
        self.set_working(True, notice + "正在讀取版本…")
        Job(
            self,
            lambda _: preview_versions(self.store, self.pid),
            lambda versions: self.loaded(versions, notice),
            lambda error: self.set_working(
                False, notice + "讀取版本失敗。你可以重新整理。 " + error
            ),
        )

    def loaded(self, versions, notice):
        cutoff = datetime.now().astimezone() - timedelta(days=30)
        with QSignalBlocker(self.table):
            for version in sorted(versions, key=lambda v: bool(v.protected)):
                try:
                    created = datetime.fromisoformat(version.created).astimezone()
                except ValueError:
                    # An unrecognised timestamp must never qualify for age-based selection.
                    created = None
                short = version.rev[:10] if version.rev else f"快照 #{version.id}"
                state = "受保護 · " + version.protected if version.protected else "可刪除"
                item = QTreeWidgetItem(
                    [
                        created.strftime("%Y-%m-%d %H:%M") if created else "時間不明",
                        short,
                        str(version.files),
                        str(version.cards),
                        version.label,
                        state,
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, version.id)
                item.setToolTip(0, version.created)
                item.setToolTip(1, f"快照 #{version.id}  {version.rev}".strip())
                item.setToolTip(4, f"<qt>{escape(version.label)}</qt>")
                item.setToolTip(5, f"<qt>{escape(state)}</qt>")
                item.setForeground(5, QColor(DIM if version.protected else MINT))
                if version.protected:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                else:
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                    self.choices.append((item, version, created is not None and created < cutoff))
                self.table.addTopLevelItem(item)
        self.table.resizeColumnToContents(5)
        count = len(self.choices)
        summary = f"可刪除 {count} 個版本　·　受保護 {len(versions) - count} 個版本"
        self.set_working(False, notice + (summary if versions else "目前沒有版本。"))

    def select(self, group):
        if self.working:
            return
        with QSignalBlocker(self.table):
            for item, _, old in self.choices:
                checked = group == "all" or (group == "old" and old)
                item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.update_selection()

    def selected(self):
        return [v for item, v, _ in self.choices if item.checkState(0) == Qt.CheckState.Checked]

    def update_selection(self):
        picked = self.selected()
        cards = sum(v.cards for v in picked)
        self.selection.setText(f"已勾選 {len(picked)} 個版本　·　{cards} 筆記憶")
        self.older.setEnabled(not self.working and any(old for _, _, old in self.choices))
        self.all.setEnabled(not self.working and bool(self.choices))
        self.clear.setEnabled(not self.working and bool(picked))
        self.remove.setEnabled(not self.working and bool(picked))

    def delete_selected(self):
        if self.working or not (picked := self.selected()):
            return
        ids = {v.id for v in picked}
        cards = sum(v.cards for v in picked)
        if not confirm(
            self,
            "刪除勾選的版本？",
            f"將刪除「{self.name}」的 {len(ids)} 個版本快照和 {cards} 筆記憶。\n\n{WARNING}\n\n"
            "任務仍在使用的版本都會保留。若要清理這些版本，請先到「任務紀錄」處理相關任務。",
            "確認刪除",
        ):
            return
        self.set_working(True, "正在刪除勾選的版本…")

        def deleted(count):
            self.deleted_count += count
            self.working = False
            self.load(f"已刪除 {count} 個版本。 " if count else "未刪除任何版本。 ")

        Job(
            self,
            lambda _: delete_versions(self.store, self.pid, ids),
            deleted,
            lambda error: self.set_working(False, "刪除失敗。請重新整理後再試。 " + error),
        )

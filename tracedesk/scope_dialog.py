"""Edit the initial scan without changing the project until the user applies it."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QListWidgetItem

from .display_order import path_key
from .files import Problem, capture, toggle_exclusion
from .knowledge import scope_overview
from .ui_kit import Job, btn, col, label, put, row, view

PATH = Qt.ItemDataRole.UserRole
HELP = "按住 Ctrl 或 Shift 可多選。灰色項目無法移動。"


class ScopeList(QListWidget):
    def __init__(self, title):
        super().__init__()
        self.setAccessibleName(title)
        self.setSelectionMode(self.SelectionMode.ExtendedSelection)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setHorizontalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setStyleSheet("QListWidget::item {padding: 4px 7px;}")
        copy = QShortcut(QKeySequence.StandardKey.Copy, self)
        copy.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy.activated.connect(self.copy_paths)

    def copy_paths(self):
        paths = sorted((item.data(PATH) for item in self.selectedItems()), key=path_key)
        if paths:
            QApplication.clipboard().setText("\n".join(paths))

    def insert_path(self, index, path, why, protected=False):
        locked = why if why != "自訂排除" else ""
        if protected and path.rsplit("/", 1)[-1].casefold() in ("agents.md", "agents.override.md"):
            locked = "專案規範不可排除"
        item = QListWidgetItem(f"{why}   {path}" if why else path)
        item.setData(PATH, path)
        item.setToolTip(f"{path}\n{locked or why}".strip())
        if locked:
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setForeground(self.palette().placeholderText())
        self.insertItem(index, item)


class ScopeDialog(QDialog):
    def __init__(self, parent, root, snap, patterns):
        super().__init__(parent)
        self.root = root
        self.snap = snap
        self.patterns = patterns
        self.working = False
        self.paths = sorted(snap.files.keys() | snap.skipped.keys(), key=path_key)
        self.chosen = set(snap.files)
        self.setWindowTitle("本次掃描範圍")
        screen = self.screen().availableGeometry()
        self.resize(min(1120, screen.width() - 48), min(660, screen.height() - 72))
        self.summary = view("", True, wrap=False)
        self.summary.setFixedHeight(self.summary.fontMetrics().lineSpacing() * 4 + 44)
        self.left_title = label("", "section")
        self.right_title = label("", "section")
        self.included = ScopeList("納入")
        self.excluded = ScopeList("排除")
        self.exclude_btn = btn("排除 →", lambda: self.transfer(True))
        self.include_btn = btn("← 納入", lambda: self.transfer(False))
        for button in (self.exclude_btn, self.include_btn):
            button.setStyleSheet("QPushButton:disabled {border-color:#323c42; color:#83919a;}")
        self.included.itemSelectionChanged.connect(self.buttons)
        self.excluded.itemSelectionChanged.connect(self.buttons)
        self.hint = label(HELP, "muted", True)
        self.cancel_btn = btn("取消", self.reject, "plain")
        self.apply_btn = btn("套用", self.apply, "primary")
        panels = put(
            row(space=12),
            put(col(), self.left_title, (self.included, 1)),
            put(col(), None, self.exclude_btn, self.include_btn, None),
            put(col(), self.right_title, (self.excluded, 1)),
        )
        panels.setStretch(0, 1)
        panels.setStretch(2, 1)
        put(
            col(self, 12, 16),
            self.summary,
            panels,
            put(row(), (self.hint, 1), self.cancel_btn, self.apply_btn),
        )
        for path in self.paths:
            if path in self.chosen:
                self.included.insert_path(self.included.count(), path, "", protected=True)
            else:
                self.excluded.insert_path(self.excluded.count(), path, snap.skipped[path])
        self.refresh()

    def buttons(self):
        self.exclude_btn.setEnabled(self.included.selectionModel().hasSelection())
        self.include_btn.setEnabled(self.excluded.selectionModel().hasSelection())
        self.apply_btn.setEnabled(bool(self.chosen) and self.chosen != self.snap.files.keys())

    def refresh(self):
        files = [path for path in self.paths if path in self.chosen]
        self.left_title.setText(f"納入  ({len(files):,})")
        self.right_title.setText(f"排除  ({self.excluded.count():,})")
        self.summary.setPlainText(scope_overview(files, self.excluded.count(), display=True))
        self.hint.setText(HELP if self.chosen else "請至少納入一個文字檔。")
        self.buttons()

    def transfer(self, exclude):
        source, target = self.included, self.excluded
        if not exclude:
            source, target = target, source
        with QSignalBlocker(source), QSignalBlocker(target):
            x = source.horizontalScrollBar().value()
            y = source.verticalScrollBar().value()
            rows = sorted((source.row(item) for item in source.selectedItems()), reverse=True)
            moved = {source.takeItem(i).data(PATH) for i in rows}
            if exclude:
                self.chosen.difference_update(moved)
            else:
                self.chosen.update(moved)
            target.clearSelection()
            destinations = (p for p in self.paths if (p in self.chosen) != exclude)
            for index, path in enumerate(destinations):
                if path in moved:
                    target.insert_path(index, path, "自訂排除" if exclude else "")
                    target.item(index).setSelected(True)
            source.doItemsLayout()
            source.verticalScrollBar().setValue(y)
            source.horizontalScrollBar().setValue(x)
        self.refresh()

    def reject(self):
        if not self.working:
            super().reject()

    def apply(self):
        if self.working or not self.chosen:
            return
        self.working = True
        self.setEnabled(False)
        self.hint.setText("正在核對掃描範圍…")
        chosen = self.chosen.copy()

        def scan(_):
            patterns = self.patterns
            for path in sorted(chosen ^ self.snap.files.keys()):
                patterns = toggle_exclusion(patterns, path, path not in chosen)
            # Keep the preview's Git commit and never opt in newly appeared paths.
            snap = capture(self.root, self.snap.rev, patterns, allowed=chosen)
            if missing := chosen - snap.files.keys():
                path = min(missing, key=path_key)
                why = snap.skipped.get(path, "找不到檔案")
                raise Problem(f"無法納入 {path}（{why}）。請移回排除或重新掃描。")
            return snap, patterns

        def done(result):
            self.working = False
            self.snap, self.patterns = result
            self.accept()

        def failed(message):
            self.working = False
            self.setEnabled(True)
            self.hint.setText(message)

        Job(self, scan, done, failed)

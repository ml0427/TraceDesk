"""Edit the initial scan without changing the project until the user applies it."""

from collections import Counter
from html import escape

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QListWidget, QListWidgetItem

from .bridge import Control
from .display_order import path_key
from .files import Problem, capture, toggle_exclusion
from .knowledge import scope_overview
from .scope_suggestions import is_candidate, split_batches, suggest
from .ui_kit import GOLD, MINT, Job, btn, col, label, put, row, view

PATH = Qt.ItemDataRole.UserRole
HELP = "按住 Ctrl 或 Shift 可多選。灰色項目無法移動。"


def advice_text(advice):
    choice, reason = advice
    label = "待確認" if choice == "待確認" else "AI 建議" + choice
    return f"{label}　{reason}"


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

    def insert_path(self, index, path, why, protected=False, advice=None):
        locked = why if why != "自訂排除" else ""
        if protected and path.rsplit("/", 1)[-1].casefold() in ("agents.md", "agents.override.md"):
            locked = "專案規範不可排除"
        item = QListWidgetItem(f"{why}   {path}" if why else path)
        item.setData(PATH, path)
        detail = locked or why
        if advice:
            choice = advice[0]
            detail = advice_text(advice)
            if choice == "排除":
                item.setText("AI 建議排除   " + path)
                item.setForeground(QColor(MINT))
            elif choice == "待確認":
                item.setText("待確認   " + path)
                item.setForeground(QColor(GOLD))
        item.setToolTip(f"<qt>{escape(path)}<br>{escape(detail)}</qt>" if detail else path)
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
        self.control = None
        self.closing = False
        self.suggestions = {}
        lines = (s.strip().replace("\\", "/") for s in patterns.splitlines())
        explicit = {s[2:] for s in lines if s.startswith("!/")}
        self.candidates = {p for p in self.chosen - explicit if is_candidate(p)}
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
        self.ai_btn = btn("AI 建議範圍", self.ai_action)
        self.ai_status = label("", "muted", True)
        self.uncertain_btn = btn("下一個待確認", self.next_uncertain, "link")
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
            put(row(), self.ai_btn, (self.ai_status, 1), self.uncertain_btn),
            panels,
            put(row(), (self.hint, 1), self.cancel_btn, self.apply_btn),
        )
        self.populate()

    def populate(self):
        with QSignalBlocker(self.included), QSignalBlocker(self.excluded):
            self.included.clear()
            self.excluded.clear()
            for path in self.paths:
                include = path in self.chosen
                pane = self.included if include else self.excluded
                why = "" if include else self.snap.skipped.get(path, "自訂排除")
                pane.insert_path(pane.count(), path, why, include, self.suggestions.get(path))
        self.refresh()

    def buttons(self):
        enabled = not self.working
        self.exclude_btn.setEnabled(enabled and self.included.selectionModel().hasSelection())
        self.include_btn.setEnabled(enabled and self.excluded.selectionModel().hasSelection())
        self.apply_btn.setEnabled(
            enabled
            and bool(self.chosen)
            and (bool(self.suggestions) or self.chosen != self.snap.files.keys())
        )
        pane = self.sender()
        if enabled and isinstance(pane, ScopeList) and self.suggestions:
            selected = pane.selectedItems()
            if len(selected) == 1:
                advice = self.suggestions.get(selected[0].data(PATH))
                if advice:
                    self.hint.setText(advice_text(advice))
                    return
            self.hint.setText(self.help_text())

    def help_text(self):
        if not self.chosen:
            return "請至少納入一個文字檔。"
        if self.suggestions:
            return "點選檔案看理由。可用中間的箭頭調整，按「套用」才會生效。"
        return HELP

    def refresh(self):
        files = [path for path in self.paths if path in self.chosen]
        self.left_title.setText(f"納入  ({len(files):,})")
        self.right_title.setText(f"排除  ({self.excluded.count():,})")
        self.summary.setPlainText(scope_overview(files, self.excluded.count(), display=True))
        self.hint.setText(self.help_text())
        self.buttons()
        counts = Counter(choice for choice, _ in self.suggestions.values())
        self.uncertain_btn.setVisible(bool(counts["待確認"]))
        if self.suggestions:
            self.ai_btn.setText("還原 AI 建議")
            self.ai_status.setText(
                f"建議納入 {counts['納入']:,} 檔　排除 {counts['排除']:,} 檔　待確認 {counts['待確認']:,} 檔（先納入）"
            )
        else:
            self.ai_btn.setText("AI 建議範圍")
            self.ai_btn.setEnabled(bool(self.candidates))
            if self.candidates:
                count = len(split_batches(p for p in files if p in self.candidates))
                self.ai_status.setText(
                    f"使用 ChatGPT 訂閱（{count} 批）。只傳可調整檔案的相對路徑，不傳內容。"
                )
            else:
                self.ai_status.setText("沒有需要 AI 判斷的檔案。手動調整及鎖定項目均會保留。")

    def next_uncertain(self):
        pane = self.included
        for offset in range(1, pane.count() + 1):
            i = (pane.currentRow() + offset) % pane.count()
            advice = self.suggestions.get(pane.item(i).data(PATH))
            if advice and advice[0] == "待確認":
                pane.setCurrentRow(i, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                pane.scrollToItem(pane.item(i))
                pane.setFocus()
                self.hint.setText(advice_text(advice))
                break

    def ai_action(self):
        if self.control:
            self.control.stop.set()
            self.ai_btn.setEnabled(False)
            self.ai_status.setText("正在停止…")
            return
        if self.working:
            return
        if self.suggestions:
            # Manual moves remove the path from suggestions, so undo preserves them.
            self.chosen.update(self.suggestions)
            self.suggestions.clear()
            self.populate()
            return
        paths = [p for p in self.paths if p in self.candidates and p in self.chosen]
        if not paths:
            return
        self.working = True
        control = self.control = Control()
        self.included.setEnabled(False)
        self.excluded.setEnabled(False)
        self.ai_btn.setText("停止分析")
        self.ai_status.setText("正在整理檔案清單…")
        self.buttons()

        def progress(_, batch):
            if self.control is control and not control.stop.is_set():
                index, total = batch
                self.ai_status.setText(f"AI 正在判斷掃描範圍　第 {index} / {total} 批")

        def finish(result, error=""):
            self.working = False
            self.control = None
            self.ai_btn.setEnabled(True)
            self.included.setEnabled(True)
            self.excluded.setEnabled(True)
            if self.closing:
                self.reject()
                return
            if error or control.stop.is_set():
                self.refresh()
                self.hint.setText("已停止，清單未變更。" if control.stop.is_set() else error[:250])
                return
            self.suggestions = {p: result[p] for p in paths if p in result}
            excluded = {p for p, (choice, _) in self.suggestions.items() if choice == "排除"}
            if excluded == self.chosen:
                self.suggestions = {
                    p: ("待確認", "AI 建議全部排除，請自行確認。" + reason)
                    for p, (_, reason) in self.suggestions.items()
                }
            else:
                self.chosen.difference_update(excluded)
            self.populate()

        Job(
            self,
            lambda emit: suggest(paths, control, lambda i, n: emit("batch", (i, n))),
            finish,
            lambda message: finish(None, message),
            progress,
        )

    def transfer(self, exclude):
        if self.working:
            return
        source, target = self.included, self.excluded
        if not exclude:
            source, target = target, source
        with QSignalBlocker(source), QSignalBlocker(target):
            x = source.horizontalScrollBar().value()
            y = source.verticalScrollBar().value()
            rows = sorted((source.row(item) for item in source.selectedItems()), reverse=True)
            moved = {source.takeItem(i).data(PATH) for i in rows}
            self.candidates.difference_update(moved)
            for path in moved:
                self.suggestions.pop(path, None)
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
        if self.control:
            self.closing = True
            self.ai_action()
        elif not self.working:
            super().reject()

    def closeEvent(self, event):
        if self.working:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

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

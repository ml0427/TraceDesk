"""Case -> editable proposal -> explicit, project-scoped approval."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from .bridge import Control
from .display_order import natural_key
from .files import Problem
from .rule_draft import (
    FIELDS,
    LIMITS,
    MAX_CASE,
    SEVERITIES,
    draft_rule,
    validate_case,
    validate_rule_fields,
)
from .rule_store import all_rules, save_rule
from .ui_kit import GOLD, Job, Tick, btn, col, combo, confirm, label, line, put, row, view

LABELS = dict(
    zip(FIELDS, ("分類", "規範名稱", "適用條件", "規範內容", "建議寫法", "嚴重程度", "來源依據"))
)


def describe_rule(rule):
    return "\n\n".join(f"{LABELS[k]}\n{rule[k]}" for k in FIELDS)


def scroll_panel(content):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(content)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return area


def size_dialog(dialog, width, height):
    space = dialog.screen().availableGeometry()
    dialog.resize(min(width, space.width() - 44), min(height, space.height() - 62))
    dialog.setSizeGripEnabled(True)
    dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)


class StepDialog(QDialog):
    """A double click on Next must not also confirm the subsequent page."""

    def advance_button(self, text):
        button = btn(text, self.advance, "primary")
        button.installEventFilter(self)
        return button

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonDblClick:
            return True
        if (
            event.type() == QEvent.Type.KeyPress
            and event.isAutoRepeat()
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
        ):
            return True
        return super().eventFilter(obj, event)


class ProjectPath(QLabel):
    def __init__(self, path):
        super().__init__()
        self.setObjectName("small")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(path)
        self.setAccessibleName(path)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(
            self.fontMetrics().elidedText(
                self.toolTip(), Qt.TextElideMode.ElideMiddle, self.contentsRect().width()
            )
        )


class ProjectChecks(QFrame):
    """The project list is a proposal until the containing dialog explicitly saves."""

    def __init__(self, store, pid, selected):
        super().__init__()
        self.setObjectName("card")
        self.applies = label("", "mint", True)
        self.projects = {}
        options = QWidget()
        options.setObjectName("root")
        checks = col(options, 6, (0, 0, 8, 0))
        projects = sorted(store.projects(), key=lambda p: (p["id"] != pid, natural_key(p["label"])))
        for p in projects:
            key = p["id"]
            tick = Tick(p["label"].replace("&", "&&") + ("  ·  目前" if key == pid else ""))
            tick.setChecked(key in selected)
            tick.setToolTip(p["root"])
            tick.toggled.connect(self.update_count)
            self.projects[key] = tick
            put(checks, tick, ProjectPath(p["root"]), line())
        checks.addStretch()
        put(
            col(self, 9, 13),
            put(
                row(),
                self.applies,
                None,
                btn("全選", lambda: self.check_all(True), "link"),
                btn("清除", lambda: self.check_all(False), "plain"),
            ),
            (scroll_panel(options), 1),
        )
        self.update_count()

    def check_all(self, enabled):
        for tick in self.projects.values():
            tick.setChecked(enabled)

    def update_count(self):
        count = sum(t.isChecked() for t in self.projects.values())
        self.applies.setText(f"套用至 {count} 個專案" if count else "僅存入規範庫")

    def selected(self):
        return [pid for pid, tick in self.projects.items() if tick.isChecked()]


class RuleEditor(StepDialog):
    def __init__(self, parent, store, pid, *, case="", existing=None):
        super().__init__(parent)
        self.store, self.pid = store, pid
        self.existing = existing
        self.saved_id = None
        self.control = None
        self.close_pending = False
        self.has_draft = False
        self.categories = sorted({r["category"] for r in all_rules(store)}, key=natural_key)
        self.setWindowTitle(("編輯" if existing else "新增") + "共用規範  ·  循跡")
        size_dialog(self, 820, 670)
        steps = (
            ("編輯規範", "確認套用範圍") if existing else ("提供案例", "編輯草稿", "確認套用範圍")
        )
        self.steps = [label(f"{i}　{text}", "muted") for i, text in enumerate(steps, 1)]
        header = row(space=16)
        for i, step in enumerate(self.steps):
            if i:
                header.addWidget(label("›", "muted"))
            header.addWidget(step)
        header.addStretch()
        self.stack = QStackedWidget()
        self.stack.addWidget(self._case_page(case))
        self.stack.addWidget(self._fields_page())
        self.stack.addWidget(self._projects_page())
        self.error = label("", "", True)
        self.error.setStyleSheet(f"color:{GOLD}")
        self.error.hide()
        self.cancel = btn("取消", self.reject, "plain")
        self.back = btn("上一步", self.previous)
        self.manual = btn("自行填寫", lambda: self.show_step(1), "link")
        self.stop = btn("停止整理", self.stop_draft)
        self.next = self.advance_button("")
        put(
            col(self, 12, 20),
            header,
            line(),
            (self.stack, 1),
            self.error,
            put(row(), self.cancel, None, self.back, self.manual, self.stop, self.next),
        )
        if existing:
            self.fill(existing)
        self.show_step(1 if existing else 0)

    def _case_page(self, text):
        page = QWidget()
        self.case = QPlainTextEdit()
        self.case.setAccessibleName("案例原文")
        self.case.setPlaceholderText(
            "貼上錯誤訊息、修改前後的程式碼，或用自己的話說明想記住的做法。\n\n"
            "如果知道是哪個工具或規範要求的，也可以一起寫在這裡。"
        )
        self.case.setPlainText(text)
        self.count = label("", "muted")
        self.case.textChanged.connect(self.count_case)
        self.count_case()
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(4)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.notice = label(
            "按「請 AI 整理」會使用目前專案的 Codex 設定，送出這段文字和既有分類名稱。請先移除帳密及個資。",
            "muted",
            True,
        )
        put(
            col(page, 10),
            label("你想讓循跡記住什麼？", "brand"),
            label(
                "提供一個案例，AI 會幫你整理分類和規範。確認加入前不會儲存或套用。", "muted", True
            ),
            (self.case, 1),
            self.progress,
            put(row(), (self.notice, 1), self.count),
        )
        return page

    def count_case(self):
        length = len(self.case.toPlainText())
        self.count.setText(f"{length:,} / {MAX_CASE:,} 字")
        self.count.setStyleSheet(f"color:{GOLD}" if length > MAX_CASE else "")

    def _fields_page(self):
        page = QWidget()
        body = QWidget()
        body.setObjectName("root")
        self.category = combo(self.categories)
        self.category.setEditable(True)
        self.category.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.category.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.category.setCurrentIndex(-1)
        self.category.lineEdit().setPlaceholderText("選擇既有分類或輸入新名稱")
        self.title = QLineEdit()
        self.title.setPlaceholderText("用一句短標題描述這條規範")
        self.severity = combo(SEVERITIES)
        self.severity.setCurrentText("待確認")
        self.severity.setToolTip("阻擋需要具體違規證據，待確認用於尚待釐清的條件，建議不影響結案。")
        self.fields = {"category": self.category, "title": self.title, "severity": self.severity}
        form = QFormLayout()
        form.setContentsMargins(0, 0, 8, 0)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("分類", put(row(), (self.category, 1), 6, label("嚴重程度"), self.severity))
        form.addRow("規範名稱", self.title)
        for key, hint in (
            ("condition", "適用哪些情況？也可以填「適用所有選取專案」。"),
            ("rule", "檢查什麼？哪些情況算違反規範？"),
            ("suggestion", "建議如何處理？"),
            ("source", "例如建置錯誤、團隊決策或專案文件。尚未核實可填「待確認」。"),
        ):
            field = QPlainTextEdit()
            field.setPlaceholderText(hint)
            field.setTabChangesFocus(True)
            field.setMinimumHeight(84 if key == "rule" else 65)
            field.setMaximumHeight(165 if key == "rule" else 118)
            form.addRow(LABELS[key], field)
            self.fields[key] = field
        for key, widget in self.fields.items():
            widget.setAccessibleName(LABELS[key])
            if key != "severity":
                widget.setToolTip(f"{LABELS[key]}最多 {LIMITS[key]:,} 字")
        body.setLayout(form)
        self.case_link = btn("對照原案例", self.show_case, "link")
        put(
            col(page, 10),
            put(row(), label("檢查並調整規範", "brand"), None, self.case_link),
            label(
                "每個欄位都能修改。請核對適用條件和來源，缺少依據時建議選「待確認」。",
                "muted",
                True,
            ),
            (scroll_panel(body), 1),
        )
        return page

    def _projects_page(self):
        page = QWidget()
        self.preview = view()
        self.preview.setAccessibleName("即將儲存的規範")
        selected = set(self.existing["projects"] if self.existing else [self.pid])
        party = self.project_checks = ProjectChecks(self.store, self.pid, selected)
        self.projects = party.projects
        self.applies = party.applies
        put(
            col(page, 10),
            label("確認規範與套用專案", "brand"),
            label(
                "只儲存下列七個欄位。勾選的專案會從下次審查起套用這條規範，既有任務沿用原版本。",
                "muted",
                True,
            ),
        )
        split = row(space=12)
        split.addWidget(self.preview, 5)
        split.addWidget(party, 4)
        page.layout().addLayout(split, 1)
        return page

    def check_all(self, enabled):
        self.project_checks.check_all(enabled)

    def fill(self, fields):
        for key in FIELDS:
            w = self.fields[key]
            if key in ("category", "severity"):
                w.setCurrentText(fields[key])
            elif key == "title":
                w.setText(fields[key])
            else:
                w.setPlainText(fields[key])
        self.has_draft = True

    def values(self):
        return {
            k: w.currentText()
            if k in ("category", "severity")
            else w.text()
            if k == "title"
            else w.toPlainText()
            for k, w in self.fields.items()
        }

    def show_case(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("原始案例  ·  循跡")
        size_dialog(dialog, 720, 460)
        put(
            col(dialog, 10, 16),
            (view(self.case.toPlainText(), True), 1),
            put(row(), None, btn("返回草稿", dialog.accept)),
        )
        dialog.exec()

    def show_error(self, message):
        self.error.setText(str(message)[:300])
        self.error.show()

    def show_step(self, page):
        self.error.hide()
        self.stack.setCurrentIndex(page)
        for i, w in enumerate(self.steps, start=int(bool(self.existing))):
            w.setObjectName("mint" if i == page else "muted")
            w.style().unpolish(w)
            w.style().polish(w)
        self.back.setVisible(page > (1 if self.existing else 0))
        self.manual.setVisible(page == 0)
        self.manual.setText("回到草稿" if self.has_draft else "自行填寫")
        self.case_link.setVisible(bool(self.case.toPlainText().strip()))
        self.stop.hide()
        self.next.setText(
            (
                "請 AI 重新整理" if self.has_draft else "請 AI 整理",
                "選擇套用專案",
                "確認更新" if self.existing else "確認加入",
            )[page]
        )
        (self.case, self.title, self.preview)[page].setFocus()

    def previous(self):
        self.has_draft = self.has_draft or any(
            v != ("待確認" if key == "severity" else "") for key, v in self.values().items()
        )
        self.show_step(self.stack.currentIndex() - 1)

    def advance(self):
        step = self.stack.currentIndex()
        self.error.hide()
        if self.control:
            return
        if step == 0:
            self.organize()
            return
        try:
            fields = validate_rule_fields(self.values())
            if step == 1:
                self.preview.setPlainText(describe_rule(fields))
                self.show_step(2)
                return
            selected = self.project_checks.selected()
            self.saved_id = save_rule(
                self.store,
                fields,
                selected,
                rule_id=self.existing["id"] if self.existing else None,
                expected_version=self.existing["version"] if self.existing else None,
            )
        except Problem as exc:
            self.show_error(exc)
            return
        self.accept()

    def organize(self):
        try:
            text = validate_case(self.case.toPlainText())
            settings = self.store.project(self.pid)["settings"]
        except Problem as exc:
            self.show_error(exc)
            return
        if self.has_draft and not confirm(
            self, "重新整理案例？", "取得新草稿後會取代目前的編輯內容。", "重新整理"
        ):
            return
        control = self.control = Control()
        categories = list(self.categories)
        self.case.setReadOnly(True)
        self.next.setText("正在整理…")
        self.next.setEnabled(False)
        self.manual.hide()
        self.stop.setEnabled(True)
        self.stop.show()
        self.progress.show()

        def finish(result, error):
            self.control = None
            self.case.setReadOnly(False)
            self.next.setEnabled(True)
            self.progress.hide()
            self.show_step(0)
            if self.close_pending:
                self.reject()
            elif control.stop.is_set():
                self.show_error("已停止整理，案例仍保留在這裡。")
            elif error:
                self.show_error(error)
            else:
                self.fill(result)
                self.show_step(1)

        Job(
            self,
            lambda _: draft_rule(text, categories, settings, control),
            lambda result: finish(result, ""),
            lambda error: finish(None, error or "無法整理，請稍後再試。"),
        )

    def stop_draft(self):
        if self.control:
            self.control.stop.set()
            self.stop.setEnabled(False)
            self.next.setText("正在停止…")

    def reject(self):
        if self.control:
            self.close_pending = True
            self.stop_draft()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.control:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

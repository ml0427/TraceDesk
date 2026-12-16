"""Views of unresolved findings. Only an explicit selection starts a review."""

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QListWidget, QListWidgetItem, QPlainTextEdit, QTextBrowser

from .disputes import FIX, item_level
from .engine import check_request
from .files import Problem
from .ui_kit import BLUE, DIM, GOLD, MINT, btn, col, info, label, put, row


def location(check, finding):
    if finding["path"]:
        return f"{finding['path']}:{finding['line']}"
    return f"第 {check['part']} 批摘要"


def caption(number, check, finding):
    place = location(check, finding).rsplit("/", 1)[-1]
    issue = " ".join(finding["issue"].split())
    return f"{number}   {issue[:60]}   ·   {check['role']}   ·   {place}"


class FindingDetail(QTextBrowser):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("問題、影響與處理建議")
        self.setOpenLinks(False)
        self.setStyleSheet(
            "QTextBrowser {background:#12181c;border:1px solid #29353b;border-radius:8px;"
            "padding:6px 10px;}"
        )

    def load(self, check, finding, history):
        level = item_level(check, finding, history[0] if history else None)
        self.title = f"目前狀態　{level}  ·  {check['role']}  ·  {location(check, finding)}"
        self.summary = [("問題與影響", finding["issue"])]
        for name, key in [
            ("原本", "before"),
            ("現在", "after"),
            ("需要確認", "question"),
            ("建議處理", "action"),
        ]:
            if value := finding.get(key):
                self.summary.append((name, value))
        self.technical = []
        if finding["evidence"]:
            self.technical.append(("技術依據", finding["evidence"]))
        if finding["fix"]:
            self.technical.append(("修正細節", finding["fix"]))
        if not finding["path"]:
            self.technical.append(("批次摘要", "複核會依原批次和提及的方法查找相關檔案。"))
        for i, rule in enumerate(history):
            source = "複核當時工作區" if rule["action"] == FIX else "原審查版本"
            if i == 0:
                outcome = "尚未確認原判" if rule["outcome"] == "證據不足" else rule["outcome"]
                self.summary.append((f"最近判斷（{source}）", outcome + "。 " + rule["reason"]))
            else:
                self.technical.append(
                    (
                        f"第 {len(history) - i} 次裁決（{source}）",
                        rule["outcome"] + "。 " + rule["reason"],
                    )
                )
            for name, key in [
                ("先前反證", "note"),
                ("引文", "quote"),
                ("Git 狀態", "git_evidence"),
            ]:
                if value := rule.get(key):
                    self.technical.append((name, value))
        self.show_details(False)

    def full_text(self):
        return "\n\n".join(
            [self.title, *(f"{name}  {value}" for name, value in self.summary + self.technical)]
        )

    def show_details(self, expanded):
        # No model output is interpreted as markup, including inside technical evidence.
        rows = self.summary + (self.technical if expanded else [])
        out = [f'<p style="color:{DIM}; margin:0">{escape(self.title)}</p>']
        for i, (name, value) in enumerate(rows):
            anchor = '<a name="details"></a>' if i == len(self.summary) else ""
            ink = GOLD if i == 0 else MINT if name == "建議處理" else BLUE
            text = escape(value).replace("\n", "<br>")
            out.append(
                f'<p style="margin:7px 0 0">{anchor}<b style="color:{ink}">{name}</b>　{text}</p>'
            )
        self.setHtml("".join(out))
        if expanded:
            self.scrollToAnchor("details")


class BatchReviewDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("勾選多項複核  ·  循跡")
        self.resize(720, min(540, self.screen().availableGeometry().height() - 48))
        self.drafts = parent.drafts
        self.options = parent.options
        self.items = QListWidget()
        self.items.setAccessibleName("勾選要逐項複核的問題")
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        for key, (check, finding) in self.options.items():
            item = QListWidgetItem(caption(parent.numbers[key], check, finding))
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(location(check, finding) + "\n" + finding["issue"])
            self.items.addItem(item)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("目前查看的問題")
        self.preview.setMaximumHeight(78)
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("本項修正說明")
        self.note.setMaximumHeight(80)
        self.note.setPlaceholderText("本項修正說明（選填）。填寫說明不會自動勾選。")
        self.start = btn("開始逐項複核", self.submit, "primary")
        self.start.setEnabled(False)
        self.count = label("已勾選 0 項", "mint")
        put(
            col(self, 8, 14),
            label(
                "請勾選至少兩項。AI 會逐項檢查最新工作區，每項都會使用訂閱額度。其他進度保留。",
                "muted",
                True,
            ),
            (self.items, 1),
            self.preview,
            self.note,
            put(row(), self.count, None, btn("取消", self.reject, "plain"), self.start),
        )
        self.items.currentItemChanged.connect(self.select)
        self.items.itemChanged.connect(self.update_count)
        self.note.textChanged.connect(self.save_note)
        self.items.setCurrentRow(parent.pick.currentIndex())

    def select(self, item, _):
        if not item:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        check, finding = self.options[key]
        self.preview.setPlainText(finding["issue"] + "\n" + location(check, finding))
        self.note.setPlainText(self.drafts.get(key, ""))

    def save_note(self):
        self.drafts[self.items.currentItem().data(Qt.ItemDataRole.UserRole)] = (
            self.note.toPlainText()
        )

    def checked(self):
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for i in range(self.items.count())
            if (item := self.items.item(i)).checkState() == Qt.CheckState.Checked
        ]

    def update_count(self):
        count = len(self.checked())
        self.count.setText(f"已勾選 {count} 項")
        self.start.setEnabled(count >= 2)

    def submit(self):
        keys = self.checked()
        if len(keys) < 2:
            return
        notes = {key: self.drafts.get(key, "").strip() for key in keys}
        for key, note in notes.items():
            try:
                check_request(note)
            except Problem as exc:
                self.items.setCurrentRow(list(self.options).index(key))
                info(self, exc)
                self.note.setFocus()
                return
        self.dispute = (keys, FIX, notes)
        self.accept()

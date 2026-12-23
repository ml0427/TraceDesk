"""Views of unresolved findings. Only an explicit selection starts a review."""

from html import escape

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QTextBrowser,
    QWidget,
)
from shiboken6 import isValid

from .activity_view import ShortLine
from .comparison import HeaderChoice
from .disputes import FIX, RECHECK, item_level
from .engine import check_request
from .files import Problem
from .reports import OBSERVATION_HEADING, observation_groups, observation_text
from .review_targets import load_targets
from .ui_kit import BLUE, DIM, GOLD, MINT, Job, btn, col, frame, info, label, put, row


class ReviewProgress(QWidget):
    """Show the running item and real pipeline events in place of the editor."""

    def __init__(self, dialog, version, total, completed):
        super().__init__()
        self.total = total
        self.completed = completed
        self.version = version
        target = {"original": "原審查版本", "workspace": "目前工作區"}.get(
            version, "提交 " + version[:10]
        )
        self.phase = label("正在讀取快照…", "section")
        self.count = label("", "mint")
        self.state = label("", "muted")
        self.elapsed = label("00:00", "muted")
        self.detail = ShortLine()
        self.detail.setObjectName("muted")
        self.detail.show_text("準備核對選取的問題與相關檔案。")
        self.bar = QProgressBar()
        self.bar.setAccessibleName("複核進度")
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setRange(0, 0)
        card = frame()
        put(
            col(card, 12, 16),
            put(row(), self.count, label(target, "muted"), None, self.state, self.elapsed),
            self.phase,
            self.detail,
            self.bar,
        )
        self.pause = btn("暫停")
        self.stop = btn("停止複核", style="danger")
        put(
            col(self, 10),
            card,
            put(
                row(),
                btn("回工作台", dialog.reject, "link", "關閉此視窗，複核會繼續執行。"),
                None,
                self.pause,
                self.stop,
            ),
        )
        self.describe_item()

    def describe_item(self):
        self.count.setText(
            f"複核中　{min(self.completed + 1, self.total)} / {self.total} 項"
            if self.total > 1
            else "單項複核"
        )

    def update_event(self, kind, message):
        if kind == "activity" and message.get("key"):
            if message["outcome"]:
                self.completed += 1
                self.phase.setText("正在整理複核結果…")
                self.detail.show_text(message["outcome"] + "　" + message["result"])
            else:
                self.describe_item()
                self.phase.setText("正在查找相關程式…")
                self.detail.show_text(message["focus"])
        elif kind == "waiting":
            self.phase.setText("AI 正在複核…" if message else "正在核對回覆…")
        elif kind == "stage" and message == "整理結果":
            self.phase.setText("正在整理複核結果…")
        elif kind == "log" and message.startswith(("引用查證", "補查引用", "複核已提交修正")):
            self.detail.show_text(message)
        elif kind == "index":
            self.phase.setText("等待確認新增檔案…")

    def sync(self, dashboard):
        self.elapsed.setText(dashboard.elapsed.text())
        self.state.setText(dashboard.record.state)
        self.pause.setEnabled(dashboard.pause.isEnabled())
        self.pause.setText(dashboard.pause.text())
        self.stop.setEnabled(dashboard.halt.isEnabled())
        self.bar.setVisible(dashboard.state.text() not in ("已暫停", "停止中"))


class ReviewTargets(QWidget):
    """Load on first use. Only the start button submits the selected snapshot."""

    chosen = Signal(str)

    def __init__(self, db, run):
        super().__init__()
        self.db, self.run = db, run
        self.preferred = None
        self.cursor = ""
        self.started = False
        self.pick = HeaderChoice("複核版本")
        self.pick.setPlaceholderText("請選擇複核版本")
        self.pick.setEnabled(False)
        self.start = btn(
            "開始複核", self.submit, "primary", "使用 ChatGPT 訂閱，只核對選取的問題和版本。"
        )
        self.start.setEnabled(False)
        self.status = label("", "muted", True)
        self.more = btn("載入更早的提交", lambda: self.load(self.cursor), "link")
        self.more.hide()
        self.refresh = btn("重新整理", self.load, "link", "重新讀取工作區和提交紀錄")
        self.refresh.setEnabled(False)
        put(
            col(self, 3),
            put(row(), label("複核版本", "section"), (self.pick, 1), self.start),
            put(row(), (self.status, 1), self.more, self.refresh),
        )
        self.pick.currentIndexChanged.connect(self.changed)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.started:
            self.load()

    def load(self, cursor=""):
        self.started = True
        self.pick.setEnabled(False)
        self.start.setEnabled(False)
        self.refresh.setEnabled(False)
        self.more.hide()
        self.status.setText("正在讀取複核版本…")
        db, run = self.db, self.run
        # Closing a report must not destroy a running worker. Main waits for its jobs on exit.
        owner = self.window().parent() or QApplication.instance()
        Job(
            owner,
            lambda _: load_targets(db, run, cursor),
            lambda page: self.loaded(page, cursor),
            self.failed,
        )

    def loaded(self, page, cursor):
        if not isValid(self):
            return
        rows, default, self.cursor, message = page
        selected = self.pick.currentData() if cursor else default
        if not cursor and self.preferred:
            selected, self.preferred = self.preferred, None
            if selected != default:
                message = ""
            if not any(value == selected for _, value in rows):
                selected = None
                message = "上次複核版本目前不在清單內，請重新選擇。"
        with QSignalBlocker(self.pick):
            if not cursor:
                self.pick.clear()
            for title, value in rows:
                self.pick.addItem(title, value)
                tip = title if value in ("original", "workspace") else title + "\n" + value
                self.pick.setItemData(self.pick.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
            self.pick.setCurrentIndex(self.pick.findData(selected) if selected else -1)
        self.more.setVisible(bool(self.cursor))
        self.refresh.setEnabled(True)
        self.pick.setEnabled(bool(self.pick.count()))
        self.changed()
        if not cursor:
            self.status.setToolTip(message)
        if message:
            if selected and selected not in ("original", "workspace"):
                # Long branch names and subjects can hide the commit ID in the combo.
                message = f"提交 {selected[:10]}  ·  {message}"
            self.status.setText(message)

    def failed(self, error):
        if not isValid(self):
            return
        self.status.setText(str(error))
        self.refresh.setEnabled(True)

    def changed(self):
        self.pick.setToolTip(self.pick.currentData(Qt.ItemDataRole.ToolTipRole) or "")
        value = self.pick.currentData()
        self.start.setEnabled(self.pick.isEnabled() and bool(value))
        if not value:
            self.status.setText("請選擇要複核的版本。")
        elif value == "original":
            self.status.setText("只核對原審查當時的內容，不含後續修改。")
        elif value == "workspace":
            self.status.setText("使用目前工作區的檔案，包含尚未提交的修改。")
        else:
            self.status.setText(f"只核對提交 {value[:10]} 的內容，不含工作區修改。")

    def submit(self):
        if self.start.isEnabled() and (value := self.pick.currentData()):
            self.chosen.emit(value)


def location(check, finding):
    if finding["path"]:
        return f"{finding['path']}:{finding['line']}"
    return f"第 {check['part']} 批摘要"


def caption(number, check, finding):
    place = location(check, finding).rsplit("/", 1)[-1]
    issue = " ".join(finding["issue"].split())
    return f"{number}   {issue[:60]}   ·   {check['role']}   ·   {place}"


def review_source(rule):
    branch = rule.get("review_branch")
    head = (rule.get("review_head") or "")[:10]
    target = rule.get("fix_target")
    if target and target not in ("original", "workspace"):
        return "  ·  ".join(filter(None, ("提交 " + target[:10], branch)))
    workspace = rule["action"] == FIX
    name = "複核當時工作區" if workspace else "原審查版本"
    if workspace and head:
        head = "HEAD " + head
    return "  ·  ".join(filter(None, (name, branch, head)))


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
        if finding.get("reference_request"):
            self.technical.append(("初審查證目標", finding["reference_request"]))
        if finding["evidence"]:
            self.technical.append(("技術依據", finding["evidence"]))
        if finding["fix"]:
            self.technical.append(("修正細節", finding["fix"]))
        if not finding["path"]:
            self.technical.append(("批次摘要", "複核會依原批次和提及的方法查找相關檔案。"))
        for i, rule in enumerate(history):
            source = review_source(rule)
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
                ("維持原判的反例", "counterexample"),
                ("原需求或規範", "requirement"),
                ("先前反證", "note"),
                ("引文", "quote"),
                ("Git 狀態", "git_evidence"),
            ]:
                if value := rule.get(key):
                    self.technical.append((name, value))
        if observations := observation_groups(history[:1]):
            rows = []
            for number, (subject, sources) in enumerate(observations.items(), 1):
                rows.append(f"{number}．" + observation_text(*subject))
                self.technical.append((f"觀察 {number} 的依據", "\n\n".join(sources)))
            self.summary.append((OBSERVATION_HEADING, "\n\n".join(rows)))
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
    def __init__(self, parent, target, title):
        super().__init__(parent)
        self.setWindowTitle("多項複核  ·  循跡")
        screen = self.screen().availableGeometry()
        self.resize(min(720, screen.width() - 48), min(550, screen.height() - 48))
        self.target = target
        self.version = ShortLine()
        self.version.setObjectName("mint")
        if target not in ("workspace", "original"):
            # Keep the commit ID visible even when the branch name alone fills the row.
            title = f"提交 {target[:10]}  ·  " + title.replace("  ·  " + target[:10], "", 1)
        self.version.show_text(title)
        self.drafts = parent.drafts
        self.options = parent.options
        self.select_all = btn("全選", lambda: self.set_all(True))
        self.clear_all = btn("取消全選", lambda: self.set_all(False), "link")
        self.count = label("", "mint")
        self.items = QListWidget()
        self.items.setAccessibleName("勾選要逐項複核的問題")
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        for key, (check, finding) in self.options.items():
            item = QListWidgetItem(caption(parent.numbers[key], check, finding))
            item.setCheckState(
                Qt.CheckState.Checked if key in parent.batch_keys else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(location(check, finding) + "\n" + finding["issue"])
            self.items.addItem(item)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("目前查看的問題")
        self.preview.setMaximumHeight(78)
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("本項複核說明")
        self.note.setMaximumHeight(80)
        self.note.setPlaceholderText("本項複核說明（選填）。填寫說明不會自動勾選。")
        self.start = btn("開始逐項複核", self.submit, "primary")
        put(
            col(self, 8, 14),
            put(row(), label("複核版本", "section"), (self.version, 1)),
            label(
                "請勾選至少兩項。按「開始逐項複核」後，每項都會使用訂閱額度。",
                "muted",
                True,
            ),
            put(row(), self.select_all, self.clear_all, None, self.count),
            (self.items, 1),
            self.preview,
            self.note,
            put(row(), None, btn("取消", self.reject, "plain"), self.start),
        )
        self.items.currentItemChanged.connect(self.select)
        self.items.itemChanged.connect(self.update_count)
        self.note.textChanged.connect(self.save_note)
        self.items.setCurrentRow(parent.pick.currentIndex())
        self.update_count()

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

    def set_all(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        with QSignalBlocker(self.items):
            for i in range(self.items.count()):
                self.items.item(i).setCheckState(state)
        self.update_count()

    def update_count(self):
        count = len(self.checked())
        self.count.setText(f"已勾選 {count} / {self.items.count()} 項")
        self.select_all.setEnabled(count < self.items.count())
        self.clear_all.setEnabled(bool(count))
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
        action = RECHECK if self.target == "original" else FIX
        self.dispute = (keys, action, notes, self.target)
        self.accept()

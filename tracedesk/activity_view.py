"""Live, read-only projection of pipeline events. Never infer a goal from a later verdict."""

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from .activity_format import comparison, event_text, position
from .brief import headline
from .disputes import (
    ACTION_STATES,
    ITEMS_DONE,
    WAITING,
    display_state,
    item_level,
    latest_rulings,
    unresolved,
)
from .ui_kit import BLUE, DIM, GOLD, MINT, RED, btn, col, label, put, row, view


def conclusion(run):
    state, r = run["state"], run["result"]
    rd = (r.get("rounds") or [{}])[-1]
    title = headline(run, rd)
    detail = r.get("reason", "")
    if state in ACTION_STATES:
        pending = unresolved(rd)
        latest = latest_rulings(r.get("rulings", []))
        waiting = sum(item_level(*item, latest.get(k)) == WAITING for k, item in pending.items())
        if pending:
            title = f"還有 {len(pending)} 則意見需要處理"
            detail = (
                f"{len(pending) - waiting} 則需修正，{waiting} 則待確認。請到「查看結果」逐項核對。"
            )
        if r.get("missing_pins"):
            title = "缺少鎖定原文，請核對檔案與排除規則"
    elif state in ("失敗", "已停止", "中斷"):
        detail = r.get("error") or detail
        if not r.get("fix_total"):
            title = f"{r.get('stage') or run['mode']}未完成"
    elif state == ITEMS_DONE:
        detail = "點「查看結果」可直接確認結案。"
    elif state == "已結案" and r.get("closure") == "items":
        detail = "專案記憶與待核對提交維持原狀。"
    elif state == "待結案":
        detail = "請查看報告與差異，確認後再結案。"
    elif state == "已核對":
        title = "已記錄本次核對結果。"
    elif state == "已捨棄":
        detail = ""
    elif r.get("remaining"):
        detail = memory_remaining(r)
    return dict(
        title=title,
        detail=detail,
        outcome=display_state(state),
        stamp=run["updated"],
        stage=run["mode"],
    )


def memory_remaining(result):
    files = f"{result['remaining_files']} 個檔案中有 " if result.get("remaining_files") else "還有 "
    scope = (
        "這次變更已分析完。"
        if result.get("incremental", 0) > 0 and result.get("pending_batches") == 0
        else ""
    )
    return f"{scope}{files}{result['remaining']} 批程式內容尚未分析，可到「專案記憶」繼續。"


def phase(event):
    parts = [event.get("role"), event.get("stage")]
    if event.get("part") and event.get("total"):
        parts.append(f"第 {event['part']} 批，共 {event['total']} 批")
    return "  /  ".join(dict.fromkeys(filter(None, parts)))


def status_color(status):
    if status in ("需修正", "失敗", "需處理", "中斷"):
        return RED
    if status in ("待結案", "待確認", "查證受限", "已停止", "已過期"):
        return GOLD
    return MINT


class ShortLine(QLabel):
    """Keep untrusted text plain, and never grow the minimum window width."""

    def __init__(self, style="", middle=False):
        super().__init__()
        self.full = ""
        self.elide = Qt.TextElideMode.ElideMiddle if middle else Qt.TextElideMode.ElideRight
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setStyleSheet(style)

    def show_text(self, text):
        self.full = " ".join(text.split())
        self.setAccessibleName(self.full)
        self.refresh()

    def refresh(self):
        short = self.fontMetrics().elidedText(self.full, self.elide, self.width())
        self.setText(short)
        self.setToolTip("<qt>" + escape(self.full) + "</qt>" if short != self.full else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()


class GoalCard(QFrame):
    def __init__(self, open_details):
        super().__init__()
        self.setObjectName("goal")
        self.setStyleSheet(
            "QFrame#goal {background:#142421;border:1px solid #2d594f;border-radius:9px;}"
        )
        self.status = label("", "mint")
        self.phase = ShortLine("font-size:12px;color:#b3c7c4")
        self.time = label("", "small")
        more = btn("詳情", open_details, "link", "查看本次任務、查證範圍與完整依據")
        more.setStyleSheet("QPushButton#link {padding:0 3px;font-size:13px}")
        self.title = ShortLine("font-size:17px;font-weight:700")
        self.reason = ShortLine("color:#c4d4d1")
        self.position = ShortLine("font-size:13px;color:" + BLUE, middle=True)
        self.focus = ShortLine("font-size:13px")
        put(
            col(self, 5, (13, 8, 12, 10)),
            put(row(), self.status, (self.phase, 1), self.time, more),
            self.title,
            self.reason,
            self.position,
            self.focus,
        )

    def display(self, event, state):
        outcome = event.get("outcome", "")
        current = state or outcome or "目前目標"
        self.status.setText("●  " + current)
        self.status.setStyleSheet("color:" + (GOLD if state else status_color(outcome)))
        prefix = "目前目標  /  " if state == "等待模型回覆" else ""
        self.phase.show_text(prefix + phase(event))
        self.time.setText(event.get("stamp", "")[11:19] + ("" if outcome else " 開始"))
        self.title.show_text(event["title"])
        self.reason.show_text(event.get("result") or event.get("detail", ""))
        path = position(event)
        self.position.show_text("核對位置 · " + path if path else "")
        focus = event.get("focus")
        self.focus.show_text("查證重點 · " + focus if focus else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.time.setVisible(self.width() >= 510)

    def fit(self, space):
        roomy = space >= 210
        self.layout().setSpacing(8 if roomy else 5)
        margins = (15, 12, 14, 14) if roomy else (13, 8, 12, 10)
        self.layout().setContentsMargins(*margins)
        for field in (self.reason, self.position, self.focus):
            show = bool(field.full) and space >= 99
            field.setVisible(show)
            if show:
                space -= 24


class LiveRecord(QWidget):
    """One current goal above a reverse chronological history and optional raw log."""

    def __init__(self, console):
        super().__init__()
        self.console = console
        self.task = ShortLine("color:" + DIM)
        self.toggle = btn("展開技術紀錄", style="plain")
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self.show_log)
        self.goal = GoalCard(self.details)
        self.goal.setMinimumHeight(68)
        self.heading = QWidget()
        put(row(self.heading), label("執行歷程", "section"), None, label("最新在前", "small"))
        self.history = QTreeWidget()
        self.history.setAccessibleName("執行歷程，最新在前，選取一項查看依據")
        self.history.setRootIsDecorated(False)
        self.history.setHeaderHidden(True)
        self.history.setUniformRowHeights(True)
        self.history.setColumnCount(4)
        self.history.header().setStretchLastSection(False)
        self.history.header().setMinimumSectionSize(18)
        self.history.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.history.setColumnWidth(0, 75)
        self.history.setColumnWidth(1, 94)
        self.history.setColumnWidth(3, 20)
        self.history.setStyleSheet(
            "QTreeWidget {background:#181d21;padding:2px;border-color:#303b41}"
            "QTreeWidget::item {height:29px;padding:0 5px}"
        )
        self.history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.history.itemClicked.connect(self.inspect)
        self.history.itemActivated.connect(self.inspect)
        put(col(self, 7), self.goal, self.heading, (self.history, 1), (console, 1))
        self.layout().setAlignment(self.goal, Qt.AlignmentFlag.AlignTop)
        self.setMinimumHeight(76)
        self.reset()

    def reset(self):
        self.events = []
        self.current = {}
        self.rid = None
        self.state = self.context = self.request = ""
        self.waiting = False
        self.task.show_text("")
        self.history.clear()
        self.toggle.setChecked(False)
        self.show_log(False)

    def begin(self, run, mode, project):
        self.reset()
        self.rid = run["id"]
        self.request = run["request"]
        self.name = f"#{run['id']}  {mode}"
        self.project = project
        self.compare({"scope": run["result"].get("scope")})
        self.present(dict(title="準備本次任務", stamp=run["updated"], stage=mode))
        self.show_log(False)

    def compare(self, data):
        scope = data.get("scope")
        short = comparison(scope)
        changes = f"{data['changes']} 個變更" if "changes" in data else ""
        self.task.show_text(" · ".join(filter(None, (self.name, short, changes))))
        self.context = f"{self.name}    {self.project}    {short}"
        if scope:
            self.context += "\n" + " → ".join(
                filter(None, (scope.get("base"), scope.get("end") or scope.get("right")))
            )
        if "changes" in data:
            self.context += f"\n{data['changes']} 個檔案變更，兩版分別有 {data['before']}、{data['after']} 個索引檔案。"

    def show_log(self, checked):
        active = bool(self.current)
        self.toggle.setVisible(active)
        self.toggle.setText("收合技術紀錄" if checked else "展開技術紀錄")
        self.setMinimumHeight(120 if checked else 76)
        self.console.setVisible(not active or checked)
        self.goal.setVisible(active)
        self.fit()

    def fit(self):
        if not self.current:
            self.heading.hide()
            self.history.hide()
            return
        h = self.height()
        raw = self.toggle.isChecked()
        self.goal.fit(h - (44 if h >= 120 or raw else 0))
        self.heading.setVisible(not raw and h >= 224)
        self.history.setVisible(not raw and h >= 120)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def present(self, event):
        self.current = event
        self.refresh()

    def refresh(self):
        if self.current:
            self.goal.display(self.current, self.status())
            self.fit()

    def status(self):
        return self.state or ("等待模型回覆" if self.waiting else "")

    def add_event(self, event):
        self.events.append(event)
        self.present(event)
        bar = self.history.verticalScrollBar()
        offset = bar.value()
        outcome = event.get("outcome")
        text = event.get("result") or event["title"]
        row = QTreeWidgetItem(
            [event["stamp"][11:19], outcome or event["stage"], " ".join(text.split()), "›"]
        )
        row.setForeground(0, QColor(DIM))
        row.setForeground(1, QColor(status_color(outcome) if outcome else BLUE))
        row.setForeground(3, QColor(DIM))
        self.history.insertTopLevelItem(0, row)
        if offset:
            self.history.scrollToItem(
                self.history.topLevelItem(offset + 1), self.history.ScrollHint.PositionAtTop
            )
        else:
            bar.setValue(0)

    def finish(self, run):
        self.waiting = False
        self.state = ""
        if run["id"] == self.rid:
            self.present(conclusion(run))

    def inspect(self, item):
        self.details(self.events[-1 - self.history.indexOfTopLevelItem(item)])

    def details(self, event=None, parent=None):
        event = event or self.current
        dialog = QDialog(parent or self)
        dialog.setWindowTitle("查證詳情  ·  循跡")
        dialog.resize(640, 480)
        whole_run = not event.get("goal") or (event is self.current and self.history.isHidden())
        related = [e for e in self.events if whole_run or e["goal"] == event["goal"]]
        body = "\n\n".join(
            filter(
                None,
                [
                    self.context,
                    event_text(event),
                    "本次需求　" + self.request if self.request else "",
                    *(event_text(e) for e in related if e is not event),
                ],
            )
        )
        put(
            col(dialog, 10, 18),
            label("本次任務與查證依據", "section"),
            (view(body), 1),
            put(row(), None, btn("關閉", dialog.accept)),
        )
        dialog.exec()
        dialog.deleteLater()

    def copy(self):
        text = self.console.toPlainText()
        if self.current and not self.toggle.isChecked():
            text = "\n\n".join(
                filter(
                    None,
                    (
                        self.context,
                        self.request,
                        event_text(self.current),
                        *(event_text(e) for e in reversed(self.events) if e is not self.current),
                    ),
                )
            )
        QApplication.clipboard().setText(text)

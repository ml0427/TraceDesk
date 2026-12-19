"""Main window. A single active job is shared by the dashboard, tray and history."""

from __future__ import annotations

import datetime
import time
from concurrent.futures import Future, TimeoutError
from pathlib import Path

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QWidget,
)

from . import DISPLAY_VERSION
from .activity_view import GoalCard, LiveRecord
from .baseline import branch_sort_key, branches, remote_status, sync
from .bridge import Codex, Control
from .changes import StaleReview
from .comparison import LOADING, Comparison, HeaderChoice, history
from .conversation_summary import summarize
from .dialogs import IntervalDialog, ProjectDialog, Settings
from .disputes import ACTION_STATES, FIX, RECHECK, unresolved
from .engine import (
    LEARN,
    LOCAL,
    RANGE,
    RESOLVE,
    REVIEW_ONLY,
    Pipeline,
    accept,
    check_request,
    stages,
    submit_dispute,
)
from .files import Problem, git_root
from .index_dialog import IndexDialog
from .memory_ui import MemoryNotice
from .panels import History, Memory, ResultDialog, color
from .reports import usage_text
from .requirements import compose_summary
from .rereview import prepare as prepare_rereview
from .store import Store, now
from .threads import LINK, thread_id
from .ui_kit import (
    BLUE,
    DIM,
    GOLD,
    MINT,
    MONO,
    RED,
    SURFACE,
    TEXT,
    Choice,
    Job,
    Timeline,
    btn,
    col,
    confirm,
    dot,
    frame,
    info,
    label,
    line,
    logo,
    put,
    row,
    view,
)
from .update_ui import UpdateController


class BranchArt(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(210, 160)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate((self.width() - 222) / 2, (self.height() - 158) / 2)
        p.setPen(QPen(QColor("#303a3f"), 1.4))
        for x in range(6, 223, 14):
            for y in range(8, 155, 14):
                p.drawPoint(QPointF(x, y))
        p.setPen(QPen(QColor("#397964"), 2.3))
        p.drawLine(QPointF(18, 107), QPointF(203, 107))
        path = QPainterPath(QPointF(47, 107))
        path.cubicTo(77, 107, 68, 51, 97, 51)
        path.lineTo(125, 51)
        path.cubicTo(158, 51, 141, 107, 176, 107)
        p.setPen(QPen(QColor(BLUE), 2.3))
        p.drawPath(path)
        for x, y, c in [
            (20, 107, DIM),
            (47, 107, MINT),
            (96, 51, BLUE),
            (125, 51, BLUE),
            (176, 107, MINT),
            (203, 107, MINT),
        ]:
            p.setPen(QPen(QColor(c), 2))
            p.setBrush(QColor(SURFACE))
            p.drawEllipse(QPointF(x, y), 5, 5)
        p.setFont(QFont(MONO, 10))
        p.setPen(QColor(MINT))
        p.drawText(28, 133, "base")
        p.drawText(154, 133, "verify")
        p.setPen(QColor(BLUE))
        p.drawText(87, 33, "review")
        p.end()


class Welcome(QWidget):
    def __init__(self, owner):
        super().__init__()
        box = col(self, 15, (18, 10, 18, 14))
        main = frame()
        a = col(None, 13)
        self.start = btn("＋  加入專案", owner.add, "primary")
        self.saved = frame()
        self.recent = Choice()
        self.recent.setAccessibleName("已加入的專案")
        self.recent.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.resume = btn("開啟專案", owner.open_saved)
        self.remove = btn(
            "移除專案", lambda: owner.remove_project(self.recent.currentData()), "danger"
        )
        put(
            row(self.saved, 12, 14),
            label("已加入的專案", "muted"),
            (self.recent, 1),
            self.resume,
            self.remove,
        )
        self.saved.hide()
        put(
            a,
            None,
            put(row(), label("TRACEDESK     /     CODE REVIEW", "mint"), None),
            label("選擇要檢查的工作區", "headline"),
            label(
                "選好基準分支，循跡就能比對工作區。\n可手動填寫需求或貼上 Codex 對話連結。",
                "muted",
                True,
            ),
            4,
            put(row(), self.start, None),
            None,
        )
        inner = row(main, 14, 28)
        inner.addLayout(a, 3)
        inner.addWidget(BranchArt(), 2)
        put(box, None, main, self.saved, 6)
        features = row(None, 18)
        for n, title, text in [
            ("01", "追蹤分支", "選本機或遠端追蹤分支，唯讀比對工作區。"),
            ("02", "分開審查", "每一階段各開新對話，共用必要的程式依據。"),
            ("03", "核對結果", "逐項查看證據，遇到誤判可獨立複核。"),
        ]:
            block = col(None, 7)
            put(
                block,
                put(row(), label(n, "mint"), label(title, "section"), None),
                label(text, "muted", True),
                None,
            )
            features.addLayout(block, 1)
        put(
            box,
            features,
            None,
            put(
                row(),
                label("記憶存於本機   /   AI 工作使用 ChatGPT 訂閱", "small"),
                None,
                btn("檢查更新  " + DISPLAY_VERSION, owner.updates.manual, "link"),
                btn("查看使用說明", owner.help, "link"),
            ),
        )


class RequestEdit(QPlainTextEdit):
    link_pasted = Signal()

    def insertFromMimeData(self, source):
        # Only an intentional paste into the editor may start a subscription
        # request. Restoring drafts, opening history and undo never do so.
        if self.isReadOnly():
            return
        super().insertFromMimeData(source)
        text = self.toPlainText().strip()
        if text.startswith(LINK) and text == source.text().strip():
            try:
                thread_id(text)
            except Problem:
                return
            self.link_pasted.emit()


class Dashboard(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        box = col(self, 12)
        composer = frame()
        self.note = label("", "muted")
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.import_btn = btn(
            "匯入對話",
            owner.import_link,
            "link",
            "從剪貼簿取得 Codex 連結，使用訂閱自動整理需求摘要",
        )
        self.imported = None
        self.original = ""

        self.go = btn("開始審查", owner.run_new, "primary", "Ctrl + Enter")
        self.go.setMinimumWidth(108)
        self.preview = btn(
            "盤點差異", lambda: owner.run_new(local=True), tip="只在本機比對所選範圍，不使用訂閱"
        )
        self.prompt = RequestEdit()
        self.prompt.link_pasted.connect(owner.import_link)
        self.prompt.setObjectName("flat")
        self.prompt.setTabChangesFocus(True)
        self.prompt.setMinimumHeight(32)
        self.prompt.setMaximumHeight(58)
        self.expand = btn("展開需求", style="plain")
        self.expand.setCheckable(True)
        self.expand.toggled.connect(self.update_prompt_layout)
        self.prompt.setAccessibleName("本次需求")
        self.prompt.setPlaceholderText(
            "輸入本次需求，或貼上 Codex 對話連結，自動使用訂閱整理需求摘要"
        )
        self.prompt.textChanged.connect(self.update_source)
        put(
            col(composer, 10, (16, 12, 16, 12)),
            self.prompt,
            line(),
            put(row(None, 8), (self.note, 1), self.expand, self.import_btn, self.go, self.preview),
        )
        run = frame()
        self.flow = Timeline()
        self.state = label("就緒", "mint")
        self.elapsed = label("00:00", "muted")
        self.elapsed.setStyleSheet("font-family:Consolas;font-size:14px;color:" + DIM)
        self.activity = QProgressBar()
        self.activity.setTextVisible(False)
        self.activity.setFixedHeight(3)
        self.activity.setRange(0, 1)
        self.activity.setValue(0)
        put(
            col(run, 10, (16, 15, 16, 13)),
            put(row(), label("執行進度", "section"), None, self.elapsed),
            self.activity,
            (self.flow, 1),
            line(),
            self.state,
        )
        run.setMinimumWidth(206)
        run.setMaximumWidth(238)
        terminal = frame("terminal")
        self.console = view()
        self.console.setObjectName("console")
        self.console.setMaximumBlockCount(1300)
        self.console.setMinimumWidth(220)
        self.console.setMinimumHeight(42)
        self.record = LiveRecord(self.console)
        self.usage = label("本機就緒", "small")
        self.pause = btn("暫停", owner.pause, "plain")
        self.halt = btn("停止", owner.stop, "danger")
        self.result = btn("查看結果", owner.result)
        self.result.setEnabled(False)
        self.pause.hide()
        self.halt.hide()
        put(
            col(terminal, 7, (14, 8, 12, 9)),
            put(
                row(None, 9),
                label("執行紀錄", "section"),
                (self.record.task, 1),
                self.record.toggle,
                btn("複製", self.record.copy, "plain", "複製目前顯示的紀錄"),
            ),
            (self.record, 1),
            line(),
            put(row(), (self.usage, 1), self.pause, self.halt, self.result),
        )
        bottom = row(None, 12)
        bottom.addWidget(run)
        bottom.addWidget(terminal, 1)
        self.footer = label("", "small")
        self.footer.setMinimumWidth(0)
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.more = btn("補齊記憶", owner.learn, "link")
        put(box, composer, bottom, put(row(), (self.footer, 1), self.more))
        box.setStretch(1, 2)
        self.update_progress_layout()
        self.reset_progress()

    def update_prompt_layout(self):
        expanded = self.expand.isChecked()
        self.expand.setText("收合需求" if expanded else "展開需求")
        self.prompt.setMaximumHeight(420 if expanded else 58)
        self.layout().setStretch(0, 3 if expanded else 0)
        self.update_progress_layout()

    def update_progress_layout(self):
        # Keep the current status and task controls visible even on short displays.
        detail = self.height() >= (510 if self.expand.isChecked() else 365)
        self.flow.setVisible(detail)
        self.footer.setVisible(detail)
        self.more.setVisible(detail)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_progress_layout()

    def update_source(self):
        text = self.prompt.toPlainText().strip()
        if not text or text.startswith(LINK):
            self.imported = None
            self.original = ""
        self.go.setText("整理摘要" if text.startswith(LINK) else "開始審查")
        self.note.setToolTip("")
        compare = self.owner.compare
        self.note.setText(
            "基準自動鎖定 HEAD"
            if compare.uncommitted
            else "含工作區修改"
            if compare.workspace
            else "只比對提交"
        )
        if self.imported:
            summary = self.imported.get("summary")
            label = (
                "需求摘要"
                if self.imported.get("manual_summary")
                else f"摘要 {summary['total']} 項"
                if summary
                else f"{len(self.imported['ids'])} 則需求"
            )
            self.note.setText(
                f"Codex  ·  {label}"
                + (
                    "（部分內容）"
                    if self.imported.get("manual_summary") and self.imported.get("partial")
                    else ""
                )
                + (
                    "（已編輯）"
                    if self.imported.get("edited") or self.prompt.toPlainText() != self.original
                    else ""
                )
            )
            self.note.setToolTip(LINK + self.imported["thread"])

    def update_prompt_access(self):
        # Keep the viewport and scrollbar usable while the request is locked.
        self.prompt.setReadOnly(self.owner.busy)

    def reset_progress(self):
        self.update_source()
        self.update_prompt_access()
        if not self.owner.busy:
            self.flow.show_steps(stages(REVIEW_ONLY if self.owner.compare.workspace else RANGE))
            self.elapsed.setText("00:00")
            self.set_state("就緒")

    def set_state(self, state):
        self.state.setText(state)
        self.state.setStyleSheet(
            "font-weight:700;color:" + (MINT if state == "就緒" else color(state))
        )

    def append(self, msg, stamp=None, ink=TEXT):
        w = self.console
        bottom = w.verticalScrollBar().value() >= w.verticalScrollBar().maximum() - 6
        cur = QTextCursor(w.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        if not w.document().isEmpty():
            cur.insertBlock()
        fmt.setForeground(QColor("#708189"))
        cur.insertText((stamp or datetime.datetime.now().strftime("%H:%M:%S")) + "  ", fmt)
        fmt.setForeground(QColor(ink))
        cur.insertText(msg, fmt)
        if bottom:
            w.verticalScrollBar().setValue(w.verticalScrollBar().maximum())


class Monitor(QWidget):
    """Read the same goal as the workbench. Never start another task."""

    def __init__(self, owner):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.owner = owner
        self.setWindowTitle("循跡  ·  即時進度")
        self.setObjectName("root")
        self.resize(470, 268)
        self.setMinimumSize(390, 200)
        self.name = label("", "mint")
        self.state = label("")
        self.clock = label("", "muted")
        self.log = view()
        self.log.setObjectName("console")
        self.log.setDocument(owner.dash.console.document())
        self.goal = GoalCard(lambda: owner.dash.record.details(parent=self))
        self.goal.hide()
        self.stop = btn("停止", owner.stop, "danger")
        self.pause = btn("暫停", owner.pause, "plain")
        self.usage = label("", "small")
        self.usage.setMinimumWidth(0)
        put(
            col(self, 7, (14, 10, 14, 10)),
            put(row(), self.name, None, self.state, self.clock),
            line(),
            (self.goal, 1),
            (self.log, 1),
            line(),
            put(row(), (self.usage, 1), self.pause, self.stop, btn("回工作台", owner.restore)),
        )

    def sync(self):
        o = self.owner
        d = o.dash
        self.name.setText(o.projects.currentText().split("   /   ")[0][:12])
        self.state.setText(
            o.stage if o.busy and d.state.text() == "執行中" and o.stage else d.state.text()
        )
        self.clock.setText(d.elapsed.text())
        active = bool(d.record.current)
        self.goal.setVisible(active)
        self.log.setVisible(not active)
        if active:
            self.goal.display(d.record.current, d.record.status())
            self.goal.fit(self.height() - 90)
        self.usage.setText(d.usage.text())
        self.stop.setVisible(o.busy and o.control is not None)
        self.pause.setVisible(o.busy and o.control is not None and not d.pause.isHidden())
        self.pause.setText(d.pause.text())
        self.stop.setEnabled(d.halt.isEnabled())
        self.pause.setEnabled(d.pause.isEnabled())

    def closeEvent(self, event):
        event.ignore()
        self.owner.restore()


class Main(QMainWindow):
    def __init__(self, db=None, check_login=True):
        super().__init__()
        self.db = db or Store()
        self.db.execute("UPDATE runs SET state='中斷' WHERE state='執行中'")
        self.busy = False
        self.pid = None
        self.rid = None
        self.control = None
        self.drafts = {}
        self.watching = False
        self.baseline = None
        self.remote_check = None
        self.remote_key = None
        self.closing = False
        self.rereview_draft = None
        self.stage = ""
        self.active_mode = ""
        self.live_start = 0
        self.setWindowTitle("循跡  ·  TraceDesk")
        area = self.screen().availableGeometry()
        self.resize(min(1020, area.width() - 48), min(790, area.height() - 48))
        self.setMinimumSize(730, 576)
        self.setAcceptDrops(True)
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = col(root, 0)
        head = frame("header")
        logo_w = label("")
        logo_w.setPixmap(logo().pixmap(29, 29))
        self.tabs = QButtonGroup(self)
        self.nav = []
        header = row(head, 7, (21, 12, 18, 12))
        self.home_button = btn("回首頁", self.go_home, "plain", "回到專案首頁  Alt + Home")
        self.suspended = None
        put(header, logo_w, label("循跡", "brand"), 5, self.home_button)
        for index, title in enumerate(("工作台", "專案記憶", "任務紀錄")):
            b = btn(title, None, "nav")
            b.setCheckable(True)
            self.tabs.addButton(b, index)
            self.nav.append(b)
            header.addWidget(b)
        self.tabs.idClicked.connect(self.navigate)
        self.login = btn("檢查登入", self.login_check, "login", "重新檢查 ChatGPT 登入狀態")
        self.login.setIconSize(QSize(13, 13))
        self.login.setIcon(dot(DIM))
        self.about = btn("？", self.help, "plain", "使用說明")
        self.mini = btn("小窗", self.compact, "plain", "置頂進度視窗  Ctrl + M")
        self.monitor = None
        put(header, None, self.login, self.mini, self.about)
        self.central = QStackedWidget()
        self.updates = UpdateController(self)
        self.welcome = Welcome(self)
        self.main = QWidget()
        self.central.addWidget(self.welcome)
        self.central.addWidget(self.main)
        put(layout, head, (self.central, 1))
        body = col(self.main, 8, (20, 8, 20, 10))
        self.projects = HeaderChoice("工作區資料夾", 120)
        self.projects.setObjectName("project")
        self.projects.currentIndexChanged.connect(self.switched)
        self.compare = Comparison()
        self.branch = self.compare.branch
        self.branch.activated.connect(self.change_branch)
        self.compare.changed.connect(self.remember_comparison)
        self.compare.reload.connect(self.reload_target)
        self.remote = label("", "small")
        self.pending_btn = btn("待核對提交", self.pending_review, "link")
        self.pending_btn.hide()
        self.refresh_btn = btn(
            "重新整理",
            lambda: self.watch(force=True, query_remote=True),
            "plain",
            "重新讀取本機分支與提交。若已啟用遠端查詢，會一併查詢 origin。",
        )
        self.config = btn("設定", self.settings, "plain")
        self.openroot = btn("開啟目錄", self.open_root, "plain", "在檔案總管中開啟工作區")
        self.pages = QStackedWidget()
        self.dash = Dashboard(self)
        self.memory = Memory(self)
        self.notice = MemoryNotice(self)
        self.history = History(self)
        for page in [self.dash, self.memory, self.history]:
            self.pages.addWidget(page)
        put(
            body,
            put(
                row(None, 5),
                (self.projects, 1),
                self.remote,
                self.pending_btn,
                self.openroot,
                self.refresh_btn,
                self.config,
            ),
            self.compare,
            self.notice,
            (self.pages, 1),
        )
        self.nav[0].setChecked(True)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.timer)
        self.tick.start(500)
        self.dash.prompt.textChanged.connect(self.schedule_memory)
        self.pages.currentChanged.connect(self.schedule_memory)
        self.shortcuts = [
            QShortcut(QKeySequence(k), self, activated=fn)
            for k, fn in [
                ("Ctrl+Return", self.run_new),
                ("Ctrl+O", self.add),
                ("Ctrl+M", self.compact),
                ("Alt+Home", self.go_home),
                ("F1", self.help),
            ]
        ]
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(logo(), self)
            self.tray.setToolTip("循跡 TraceDesk")
            menu = QMenu(self)
            menu.addAction("開啟循跡", self.restore)
            menu.addAction("隱藏視窗", self.hide)
            menu.addAction("離開", self.close)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(
                lambda reason: (
                    self.restore()
                    if reason
                    in (
                        QSystemTrayIcon.ActivationReason.DoubleClick,
                        QSystemTrayIcon.ActivationReason.Trigger,
                    )
                    else None
                )
            )
            self.tray.messageClicked.connect(self.restore)
            self.tray.show()
        self.refresh(self.db.pref("selected"), home=self.db.pref("home", False))
        if check_login:
            QTimer.singleShot(0, self.login_check)
            self.updates.schedule()

    def login_check(self):
        if not self.login.isEnabled():
            return
        self.login.setEnabled(False)

        def status(msg, ok):
            self.login.setText("ChatGPT 已登入" if ok else "尚未登入")
            self.login.setEnabled(True)
            self.login.setIcon(dot(MINT if ok else GOLD))
            self.login.setToolTip(msg + "  ·  點一下重新檢查")

        Job(self, lambda _: Codex().status(), lambda m: status(m, True), lambda m: status(m, False))

    def navigate(self, index):
        if not self.pid:
            return
        self.nav[index].setChecked(True)
        self.pages.setCurrentIndex(index)
        if index == 1:
            self.memory.load()
        if index == 2:
            self.history.load()

    def show_workspace(self, active):
        self.home_button.setVisible(active)
        self.mini.setVisible(active)
        for b in self.nav:
            b.setVisible(active)
        self.central.setCurrentWidget(self.main if active else self.welcome)

    def go_home(self):
        if self.busy or QApplication.activeModalWidget():
            return
        if self.pid is not None:
            self.save_draft()
            self.suspended = (self.pid, self.rid)
        self.pid = self.rid = None
        recent = self.welcome.recent
        recent.clear()
        for i in range(self.projects.count()):
            if self.projects.itemData(i) is None:
                continue
            recent.addItem(self.projects.itemText(i), self.projects.itemData(i))
            recent.setItemData(
                i,
                self.projects.itemData(i, Qt.ItemDataRole.ToolTipRole),
                Qt.ItemDataRole.ToolTipRole,
            )
        recent.setCurrentIndex(self.projects.currentIndex())
        self.welcome.saved.setVisible(bool(recent.count()))
        self.db.set_pref("home", True)
        self.show_workspace(False)
        (self.welcome.resume if recent.count() else self.welcome.start).setFocus()

    def open_saved(self):
        pid = self.welcome.recent.currentData()
        if not pid or self.busy:
            return
        if self.suspended and self.suspended[0] == pid:
            self.pid, self.rid = self.suspended
            self.suspended = None
            self.db.set_pref("home", False)
            self.show_workspace(True)
            self.navigate(0)
            self.watch()
        else:
            self.refresh(pid)

    def refresh(self, selected=None, home=False):
        self.suspended = None
        self.projects.blockSignals(True)
        self.projects.clear()
        for i, p in enumerate(self.db.projects()):
            name = p["label"]
            self.projects.addItem(name, p["id"])
            self.projects.setItemData(
                i, p["root"] + "\n" + p["created"], Qt.ItemDataRole.ToolTipRole
            )
        if self.projects.count():
            self.projects.addItem("＋  選擇其他資料夾…")
        self.projects.blockSignals(False)
        self.projects.updateGeometry()
        if home or not self.projects.count():
            self.pid = self.rid = None
            self.projects.blockSignals(True)
            self.projects.setCurrentIndex(
                max(0, self.projects.findData(selected)) if selected is not None else 0
            )
            self.projects.blockSignals(False)
            self.go_home()
            return
        self.show_workspace(True)
        self.db.set_pref("home", False)
        i = max(0, self.projects.findData(selected)) if selected is not None else 0
        if self.projects.currentIndex() == i:
            self.switched()
        else:
            self.projects.setCurrentIndex(i)

    def switched(self, *_):
        pid = self.projects.currentData()
        if not pid:
            if self.pid and self.projects.currentIndex() >= 0:
                self.projects.blockSignals(True)
                self.projects.setCurrentIndex(self.projects.findData(self.pid))
                self.projects.blockSignals(False)
                self.add()
            return
        self.save_draft()
        self.pid = pid
        self.db.set_pref("selected", pid)
        p = self.db.project(pid)
        self.projects.setToolTip(p["root"] + "\nCtrl + O  選擇其他資料夾")
        self.baseline = None
        self.clear_remote()
        self.compare.reset(p["ref"])
        self.notice.clear()
        self.pending_btn.hide()
        d = self.dash
        d.prompt.clear()
        if pid in self.drafts:
            text, d.imported, d.original = self.drafts[pid]
            d.prompt.setPlainText(text)
        self.navigate(0)
        self.reload_last_run()
        self.watch()

    def reload_last_run(self):
        d = self.dash
        pid = self.pid
        p = self.db.project(pid)
        d.console.clear()
        d.record.reset()
        d.reset_progress()
        d.append("工作區就緒  ·  " + p["label"], ink=MINT)
        rows = self.db.runs(pid)
        self.rid = rows[0]["id"] if rows else None
        d.result.setEnabled(bool(rows))
        d.usage.setText("本機就緒")
        if rows:
            run = self.db.run(self.rid)
            d.append(
                f"上次任務  #{self.rid}  {run['mode']}  ·  {run['state']}", ink=color(run["state"])
            )
            d.usage.setText(usage_text(run["result"]))
        else:
            d.append("可以先盤點差異，或帶入原始需求開始審查。", ink=DIM)
        self.footer()

    def save_draft(self):
        if self.pid:
            d = self.dash
            self.drafts[self.pid] = (
                d.prompt.toPlainText(),
                d.imported,
                d.original,
            )

    def footer(self):
        p = self.db.project(self.pid)
        opts = p["settings"]
        memory = self.db.memory_version(p)
        cards = self.db.cards(memory)
        covered = bool(self.db.done(memory))
        last = self.db.last_memory(p["id"], p["current"])
        interrupted = last and last["state"] in ("已停止", "中斷", "失敗")
        self.memory_complete = bool(
            memory == p["current"]
            and covered
            and last
            and last["state"] == "完成"
            and last["remaining"] == 0
        )
        branch = self.db.branch(self.pid, p["ref"])
        manual = branch and not opts["auto_memory"]
        text = f"{len(cards)} 筆 AI 記憶"
        if self.memory_complete:
            text += "   /   記憶已同步"
        elif manual:
            text += "   /   手動選版"
        elif branch and branch["anchor"] != branch["tip"]:
            text += "   /   待核對提交"
        self.dash.footer.setText(text)
        self.dash.footer.setToolTip(text)
        if manual:
            action = "選擇版本"
        elif self.memory_complete or (branch and branch["anchor"] != branch["tip"]):
            action = "查看記憶"
        elif covered:
            action = "繼續建立記憶"
        else:
            action = "重新初始化" if interrupted else "建立 AI 記憶"
        self.dash.more.setText(action)
        self.dash.more.setObjectName("primary" if interrupted else "link")
        self.dash.more.style().unpolish(self.dash.more)
        self.dash.more.style().polish(self.dash.more)

    def add(self, path="", previous=None):
        if self.busy:
            return
        if not path:
            path = QFileDialog.getExistingDirectory(
                self, "選擇專案資料夾", str(Path.home() / "Projects")
            )
            if not path:
                return
        saved = next(
            (p for p in self.db.projects() if Path(p["root"]) == Path(path).resolve()), None
        )
        if saved:
            self.refresh(saved["id"])
            return
        dlg = ProjectDialog(self, self.db, path, previous)
        if dlg.exec():
            self.refresh(dlg.pid)
            if dlg.learn.isChecked() and not dlg.snap.rev:
                self.begin(LEARN, "")

    def open_root(self):
        path = self.db.project(self.pid)["root"]
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def remove_project(self, pid):
        if self.busy or not pid:
            return
        p = self.db.project(pid)
        if not confirm(
            self,
            "移除專案？",
            f"{p['label']}\n{p['root']}\n\n將永久移除循跡中此專案所有分支的快照、記憶、設定與任務紀錄。原始資料夾和 Git 分支會保留。",
            "移除專案",
        ):
            return
        self.db.forget(pid)
        self.drafts.pop(pid, None)
        self.refresh(home=True)

    def settings(self, index=0):
        if self.busy or not self.pid:
            return
        dlg = Settings(self, self.db, self.pid)
        dlg.tabs.setCurrentIndex(index)
        if not dlg.exec():
            return
        if dlg.action == "forget":
            self.remove_project(self.pid)
        else:
            self.footer()
            if self.pages.currentIndex() == 1:
                self.memory.load()
            self.dash.append("已更新專案設定。", ink=DIM)
            self.watch(force=True)

    def learn(self):
        if self.busy or not self.pid:
            return
        p = self.db.project(self.pid)
        branch = self.db.branch(self.pid, p["ref"])
        if branch and self.watching:
            return
        if (self.pages.currentIndex() == 0 and self.memory_complete) or (
            branch and (not p["settings"]["auto_memory"] or branch["anchor"] != branch["tip"])
        ):
            self.navigate(1)
            return
        if confirm(
            self,
            "建立 AI 記憶？",
            f"使用 ChatGPT 訂閱分析目前基準尚未讀過的文字區段，這次最多 {p['settings']['batch']} 批。不會改動程式碼。",
            "開始分析",
        ):
            self.begin(LEARN, "", initial={"approved_only": True})

    def set_busy(self, on):
        self.busy = on
        if on:
            self.notice.clear()
        self.home_button.setEnabled(not on)
        self.home_button.setToolTip(
            "請等任務完成或先停止任務" if on else "回到專案首頁  Alt + Home"
        )
        d = self.dash
        for w in (
            self.projects,
            self.config,
            self.compare,
            self.pending_btn,
            self.refresh_btn,
            d.import_btn,
            d.preview,
            d.go,
            d.more,
            self.memory.rules,
            self.memory.shared,
            self.memory.new_files,
            self.memory.pin,
            self.memory.sync,
            self.memory.options,
        ):
            w.setEnabled(not on)
        d.update_prompt_access()
        d.result.setVisible(not on)
        d.pause.setVisible(on and self.control is not None)
        d.halt.setVisible(on and self.control is not None)
        d.pause.setText("暫停")
        d.halt.setEnabled(True)
        d.pause.setEnabled(True)
        if not on:
            self.update_actions()
            self.control = None
            d.activity.setRange(0, 1)
            d.activity.setValue(1 if self.rid else 0)
            self.footer()
            if self.pages.currentIndex() == 1:
                self.memory.load()
            if self.pages.currentIndex() == 2:
                self.history.load()
        else:
            self.live_start = time.monotonic()
            d.activity.setRange(0, 0)

    def update_actions(self):
        enabled = not self.busy and not self.watching
        self.memory.options.setEnabled(enabled and self.baseline is not None)
        self.notice.action.setEnabled(enabled)
        self.compare.setEnabled(enabled)
        self.refresh_btn.setEnabled(enabled)
        self.dash.go.setEnabled(enabled and self.baseline is not None)
        self.dash.preview.setEnabled(enabled and self.baseline is not None)

    def run_new(self, local=False):
        if (
            self.busy
            or not self.pid
            or self.pages.currentIndex() != 0
            or not self.dash.go.isEnabled()
            or QApplication.activeModalWidget()
        ):
            return
        request = "" if local else self.dash.prompt.toPlainText().strip()
        if request.startswith(LINK):
            self.import_link()
            return
        try:
            params = self.compare.parameters()
        except Problem as exc:
            info(self, exc)
            return
        mode = LOCAL if local else RANGE if "interval" in params else REVIEW_ONLY
        self.begin(mode, request, initial=params)

    def import_link(self):
        d = self.dash
        if self.busy or not self.pid or self.closing:
            return False
        d.record.reset()
        draft = d.prompt.toPlainText()
        link = (
            draft.strip()
            if draft.strip().startswith(LINK)
            else QApplication.clipboard().text().strip()
        )
        try:
            if not link.startswith(LINK):
                raise Problem("請在 Codex 按 Ctrl + Alt + L 複製對話連結，貼入需求欄即可自動整理。")
            tid = thread_id(link)
        except Problem as exc:
            d.note.setText("請貼上 Codex 對話連結")
            d.append(str(exc), ink=GOLD)
            d.prompt.setFocus()
            return False
        if not draft.strip():
            d.prompt.setPlainText(link)
            draft = d.prompt.toPlainText()
        pid = self.pid
        settings = self.db.project(pid)["settings"]
        options = {k: settings[k] for k in ("model", "effort", "timeout") if k in settings}
        control = self.control = Control()
        self.set_busy(True)
        d.pause.hide()
        d.usage.setText("Codex  ·  需求摘要")
        d.elapsed.setText("00:00")
        d.set_state("讀取對話")
        d.note.setText("正在整理需求，尚未開始審查")
        d.append("正在讀取本機 Codex 對話…", ink=MINT)

        def execute(emit):
            client = Codex()
            source = client.conversation(tid, control=control)
            control.check()
            emit("summary", len(source["messages"]))
            items = summarize(source, options, control, client=client)
            control.check()
            return compose_summary(source, items, manual=True)

        def progress(_, count):
            if not control.stop.is_set():
                d.set_state("整理摘要")
                d.append(f"讀取 {count} 則使用者訊息，正在使用 Codex 訂閱整理需求摘要。")

        def finish(result=None, error=None):
            self.set_busy(False)
            d.update_source()
            d.set_state("就緒")
            if control.stop.is_set() or self.pid != pid or d.prompt.toPlainText() != draft:
                d.append("已停止整理，保留需求欄內容。", ink=GOLD)
            elif error is not None:
                d.append(
                    "整理摘要失敗　" + error[:420],
                    ink=RED,
                )
                d.set_state("整理失敗")
            else:
                d.original, d.imported = result
                d.prompt.setPlainText(d.original)
                d.expand.setChecked(True)
                if d.imported["partial"]:
                    d.append("部分對話過長、含敏感資料或無法讀取，摘要僅依可用內容整理。", ink=GOLD)
                d.append("已填入需求摘要，可直接編輯。尚未開始審查。", ink=MINT)
            d.prompt.setFocus()

        Job(self, execute, finish, lambda e: finish(error=e), progress)
        return True

    def pending_review(self):
        if self.baseline and self.baseline.get("pending"):
            self.choose_interval(self.baseline["pending"] | {"branch": self.baseline["ref"]})

    def choose_interval(self, pending=None):
        if self.busy or not self.pid:
            return
        p = self.db.project(self.pid)
        root = Path(p["root"])
        if not git_root(root):
            info(self, "此資料夾沒有 Git 提交。請改用工作區審查。")
            return
        dlg = IntervalDialog(self, root, pending)
        if dlg.exec():
            text = self.dash.prompt.toPlainText().strip()
            if text.startswith(LINK) and not dlg.local:
                self.import_link()
                return
            self.begin(
                LOCAL if dlg.local else RANGE,
                "" if dlg.local else text,
                initial={
                    "interval": dlg.interval,
                    "interval_branch": dlg.interval_branch,
                    "interval_target_branch": (pending or {}).get("target_branch")
                    or dlg.interval_branch,
                },
            )

    def begin(self, mode, request, rid=None, initial=None):
        if self.busy:
            return
        try:
            check_request(request)
        except Problem as e:
            info(self, e)
            return
        if (
            mode == RESOLVE
            and rid
            and self.db.run(rid)["result"].get("pending", {}).get("action") == FIX
        ):
            mode = FIX
        self.active_mode = mode
        params = dict(initial or {})
        if (
            mode in (RANGE, REVIEW_ONLY)
            and not rid
            and self.dash.imported
            and not params.get("memory_review")
            and not params.get("prior_review")
        ):
            params["imported"] = self.dash.imported | {
                "edited": bool(self.dash.imported.get("edited")) or request != self.dash.original
            }
        self.rid = rid or self.db.new_run(self.pid, mode, request, params)
        self.control = Control()
        self.navigate(0)
        self.set_busy(True)
        d = self.dash
        if params.get("memory_review"):
            self.notice.running(params["interval_branch"])
        d.console.clear()
        d.record.begin(self.db.run(self.rid), mode, self.db.project(self.pid)["label"])
        d.elapsed.setText("00:00")
        d.usage.setText("本機" if mode == LOCAL else "ChatGPT")
        d.set_state("執行中")
        d.append(
            f"#{self.rid}  {mode}" + ("  ·  重試" if rid and mode not in (RESOLVE, FIX) else ""),
            ink=MINT,
        )
        d.flow.show_steps(stages(mode))
        self.stage = ""
        run_id = self.rid
        control = self.control

        def execute(emit):
            def choose(paths):
                reply = Future()
                emit("index", (paths, reply))
                while True:
                    control.check()
                    try:
                        return reply.result(timeout=0.2)
                    except TimeoutError:
                        continue

            return Pipeline(self.db, run_id, control, emit, choose=choose).execute()

        Job(
            self,
            execute,
            self.done,
            self.failure,
            self.progress,
        )

    def progress(self, kind, msg):
        d = self.dash
        if kind == "activity":
            d.record.add_event(msg)
        if kind == "waiting":
            d.record.waiting = msg
            d.record.refresh()
        if kind == "comparison":
            d.record.compare(msg)
        if kind == "index":
            paths, reply = msg
            answer = None
            try:
                d.record.state = "等待選擇檔案"
                d.record.refresh()
                dialog = IndexDialog(self, paths)
                if dialog.exec():
                    answer = dialog.selected, dialog.dismissed
            finally:
                d.record.state = ""
                d.record.refresh()
                reply.set_result(answer)
            return
        if kind == "log":
            ink = (
                MINT
                if msg.startswith(("通過", "已核對"))
                else GOLD
                if msg.startswith(("需修正", "待確認", "未設定", "有 "))
                else BLUE
                if msg.startswith("獨立對話")
                else TEXT
            )
            d.append(msg, ink=ink)
        if kind == "stage":
            self.stage = msg
            d.flow.show_steps(stages(self.active_mode), msg, "執行中")
        if kind == "checks":
            d.flow.mark_round(msg)
        if kind == "usage":
            d.usage.setText(f"{msg.get('input_tokens', 0) + msg.get('output_tokens', 0):,} tokens")

    def done(self, state, *, update_memory=False):
        d = self.dash
        self.timer()
        self.set_busy(False)
        d.result.setEnabled(True)
        d.set_state(state)
        d.flow.show_steps(stages(self.active_mode), self.stage, state)
        run = self.db.run(self.rid)
        d.record.finish(run)
        r = run["result"]
        if r.get("rounds"):
            d.flow.mark_round(r["rounds"][-1], r.get("rulings", []))
        d.usage.setText(usage_text(r) if self.active_mode != LOCAL else "本機盤點")
        if state in (*ACTION_STATES, "待結案", "已過期", "已略過", "單項複核完成"):
            d.append("點「查看結果」檢視報告與差異。", ink=GOLD)
            if state in ACTION_STATES and r.get("rounds") and unresolved(r["rounds"][-1]):
                d.append("在「查看結果 → 處理爭議」核對問題、補充說明或選擇複核。", ink=BLUE)
        if self.active_mode == LEARN and state == "已停止":
            d.append(f"已停止，可按「{d.more.text()}」處理未讀區段。", ink=GOLD)
        elif self.active_mode == LEARN and r.get("remaining"):
            d.append(f"還有 {r['remaining']} 批未讀，可在「專案記憶」繼續。", ink=GOLD)
        self.restore_draft()
        if self.monitor and self.monitor.isVisible():
            self.monitor.sync()
        if update_memory:
            project = self.db.project(self.pid)
            scope = r["scope"]
            if (
                project["settings"]["auto_memory"]
                and project["ref"] == scope["branch"]
                and project["current"] == run["target"]
                and (previous := self.db.claim_memory(project))
            ):
                self.begin(LEARN, "", initial={"incremental": previous})
                return
        self.watch()
        if self.tray and not self.isActiveWindow():
            self.tray.showMessage(
                "循跡  ·  " + self.active_mode, state, QSystemTrayIcon.MessageIcon.Information, 5000
            )

    def restore_draft(self):
        if not self.rereview_draft:
            return
        d = self.dash
        text, imported, original = self.rereview_draft
        self.rereview_draft = None
        if text:
            d.imported = imported
            d.original = original
            d.prompt.setPlainText(text)
            d.update_prompt_access()
        d.update_source()

    def failure(self, msg):
        self.restore_draft()
        self.set_busy(False)
        self.dash.set_state("失敗")
        self.dash.append(msg, ink=RED)
        if self.rid and self.db.run(self.rid)["state"] == "執行中":
            self.db.update(self.rid, state="失敗")
        if self.rid:
            run = self.db.run(self.rid)
            run["result"]["error"] = msg
            self.dash.record.finish(run | {"state": "失敗"})
        self.dash.result.setEnabled(bool(self.rid))

    def pause(self):
        if self.control is None or self.dash.pause.isHidden():
            return
        d = self.dash
        if self.control.pause.is_set():
            self.control.pause.clear()
            d.pause.setText("暫停")
            d.set_state("執行中")
            d.record.state = ""
            d.append("繼續執行。", ink=DIM)
        else:
            self.control.pause.set()
            d.pause.setText("繼續")
            d.set_state("等待下一步")
            d.record.state = "本步結束後暫停"
            d.append("目前步驟結束後暫停。", ink=GOLD)
        d.record.refresh()

    def stop(self):
        if self.control is None:
            return
        self.control.stop.set()
        self.dash.halt.setEnabled(False)
        self.dash.pause.setEnabled(False)
        self.dash.set_state("停止中")
        self.dash.record.state = "停止中"
        self.dash.record.refresh()

    def timer(self):
        if self.busy:
            if (
                self.control
                and self.control.paused.is_set()
                and self.dash.state.text() == "等待下一步"
            ):
                self.dash.set_state("已暫停")
                self.dash.record.state = "已暫停，按繼續恢復"
                self.dash.record.refresh()
            elapsed = int(time.monotonic() - self.live_start)
            self.dash.elapsed.setText(f"{elapsed // 60:02}:{elapsed % 60:02}")
        if self.monitor and self.monitor.isVisible():
            self.monitor.sync()

    def rereview(self, run, dispute=None):
        if self.busy or self.pid != run["project"]:
            return
        try:
            check_request(run["request"])
            if dispute:
                check_request(dispute[2])
            p = self.db.project(self.pid)
            initial = prepare_rereview(p, run, dispute)
            if (
                not initial.get("workspace_selection", {}).get("pinned")
                and initial["prior_review"]["base"] != self.db.manifest(p["current"])["rev"]
            ):
                raise Problem("原比較基準已更新，請確認基準後另開審查。")
        except Problem as exc:
            info(self, exc)
            return
        d = self.dash
        if d.prompt.toPlainText().strip():
            self.rereview_draft = d.prompt.toPlainText(), d.imported, d.original
        d.imported = initial.get("imported")
        d.original = run["request"]
        d.prompt.setPlainText(run["request"])
        d.update_source()
        self.begin(REVIEW_ONLY, run["request"], initial=initial)

    def stale_prompt(self, run, exc, dispute=None):
        if run["result"].get("scope", {}).get("kind") != "workspace":
            info(self, exc)
            return
        if dispute and dispute[1] == RECHECK:
            if confirm(
                self,
                "工作區已變動",
                "要用最新程式碼和剛才的反證，只複核選取的問題嗎？其他項目會保留原有進度。",
                FIX,
            ):
                try:
                    submit_dispute(self.db, run["id"], dispute[0], FIX, dispute[2])
                except Problem as error:
                    info(self, error)
                    return
                self.begin(RESOLVE, run["request"], run["id"])
            return
        if confirm(
            self,
            "審查結果已過期",
            f"{exc}\n\n沿用任務 #{run['id']} 的需求、比較基準與反證，重新審查最新工作區？原報告會保留。",
            "重新審查",
        ):
            self.rereview(run, dispute)

    def result(self, rid=None):
        rid = rid or self.rid
        if not rid:
            return
        if self.busy and rid == self.dash.record.rid:
            self.navigate(0)
            return
        run = self.db.run(rid)
        dlg = ResultDialog(self, self.db, rid, self.busy)
        if not dlg.exec() or self.busy:
            return
        action = dlg.action
        if action == "rereview":
            self.rereview(run)
            return
        if action == "dismiss":
            self.db.update(rid, state="已捨棄")
            if self.rid == rid:
                self.dash.set_state("已捨棄")
                self.dash.record.finish(self.db.run(rid))
            self.history.load()
            self.schedule_memory()
        if action == "accept":
            update_memory = getattr(dlg, "update_memory", False)
            self.navigate(0)
            if self.rid != rid:
                self.dash.console.clear()
                for e in self.db.events(rid):
                    self.dash.append(e["message"], e["stamp"][11:19])
            self.rid = rid
            self.active_mode = run["mode"]
            self.stage = "整理結果"
            self.set_busy(True)
            self.dash.set_state("結案中")
            if self.dash.record.rid != rid:
                self.dash.record.begin(run, run["mode"], self.db.project(run["project"])["label"])
            self.dash.record.present(
                dict(title="核對審查版本與目前內容", stage="結案中", stamp=now())
            )

            def try_accept(_):
                try:
                    return accept(self.db, rid)
                except StaleReview as exc:
                    return exc

            def accepted(msg):
                if isinstance(msg, StaleReview):
                    self.set_busy(False)
                    self.dash.set_state("已過期")
                    self.dash.record.finish(run | {"state": "已過期"})
                    self.dash.result.setEnabled(True)
                    self.stale_prompt(run, msg)
                    if run["result"].get("memory_review"):
                        self.watch(force=True)
                    return
                self.db.event(rid, msg)
                self.dash.append(msg, ink=MINT)
                self.done(self.db.run(rid)["state"], update_memory=update_memory)

            Job(self, try_accept, accepted, self.failure)
        if action == "dispute":
            try:
                submit_dispute(self.db, rid, *dlg.dispute)
            except StaleReview as exc:
                self.stale_prompt(run, exc, dlg.dispute)
                return
            except Problem as exc:
                info(self, exc)
                return
            self.begin(RESOLVE, run["request"], rid)
        if action == "retry":
            self.begin(
                RESOLVE if run["result"].get("pending") else run["mode"], run["request"], rid
            )
        if action == "review_range":
            self.navigate(0)
            data = run["result"]["scope"]
            self.choose_interval(
                dict(
                    old=run["parent"],
                    new=run["target"],
                    left=data["left"],
                    right=data["right"],
                    start=data["base"],
                    end=data["end"],
                    branch=data["branch"],
                    target_branch=data.get("target_branch"),
                    custom=True,
                )
            )
        if action == "acknowledge":
            try:
                self.db.acknowledge(rid)
            except Problem as exc:
                info(self, exc)
                return
            self.history.load()
            if self.rid == rid:
                self.dash.set_state("已核對")
                self.dash.record.finish(self.db.run(rid))
            self.watch()
        if action == "review":
            self.navigate(0)
            scope = run["result"].get("scope", {})
            prefs = {}
            if scope.get("uncommitted"):
                prefs = self.db.pref(f"comparison:{self.pid}", {})
                prefs.pop("target", None)
                prefs.pop("target_oid", None)
                prefs["uncommitted"] = True
            elif scope.get("kind") == "workspace" and scope.get("pinned"):
                prefs = {"branch": scope["branch"], "base_oid": scope["base"]}
            self.watch(
                None if scope.get("uncommitted") else prefs.get("branch"),
                force=True,
                preference=prefs,
            )
            if run["request"]:
                self.dash.imported = run["result"].get("imported")
                self.dash.original = run["request"]
                self.dash.prompt.setPlainText(run["request"])
            self.dash.prompt.setFocus()
        if action == "memory":
            self.navigate(1)

    def remember_comparison(self):
        if self.pid and self.baseline:
            self.db.set_pref(f"comparison:{self.pid}", self.compare.preference())
            self.dash.update_source()
            self.schedule_memory()

    def reload_target(self, switching):
        self.watch(force=True, preference=self.compare.preference(switching))

    def change_branch(self, index):
        if self.busy or self.watching or not self.pid or index < 0:
            return
        name = self.branch.itemData(index)
        if name and (not self.baseline or name != self.baseline["ref"]):
            self.watch(name, True)

    def watch(self, name=None, force=False, preference=None, *, query_remote=False):
        if self.busy or not self.pid or self.closing or QApplication.activeModalWidget():
            return
        if self.watching or (
            not force
            and self.baseline
            and (self.compare.paging or QApplication.activePopupWidget())
        ):
            return
        pid = self.pid
        root = Path(self.db.project(pid)["root"])
        key = f"comparison:{pid}"
        prefs = self.db.pref(key, {}) if preference is None else preference
        previous = self.baseline
        self.watching = True
        self.update_actions()
        if name:
            self.pending_btn.hide()
            self.compare.base.status(LOADING)
        if preference is not None:
            self.compare.end.status(LOADING)

        def read(_):
            data = sync(self.db, pid, name)
            if prefs.get("branch") != data["ref"]:
                prefs.pop("base_oid", None)
            fields = ("names", "ref", "oid", "head", "tip")
            if previous and not force and all(data.get(k) == previous.get(k) for k in fields):
                return data, None
            return data, history(root, data, prefs)

        def release():
            self.watching = False
            if self.closing:
                return False
            if self.pid != pid:
                QTimer.singleShot(0, self.watch)
                return False
            return True

        def ready(result):
            if not release():
                return
            data, pages = result
            self.baseline = data
            if pages is not None or not data["oid"]:
                self.compare.update_choices(root, data, prefs, pages)
                if (
                    data["oid"]
                    and self.compare.base.currentIndex() >= 0
                    and self.compare.end.currentIndex() >= 0
                ):
                    self.db.set_pref(key, self.compare.preference())
            self.update_actions()
            self.pending_btn.setVisible(bool(data["pending"]) and not self.compare.uncommitted)
            p = self.db.project(pid)
            if not self.busy:
                self.dash.update_source()
            if data["changed"]:
                self.footer()
                if not self.busy:
                    self.dash.append(
                        "基準已同步  ·  " + data["ref"] + "  ·  " + data["title"], ink=MINT
                    )
                if self.pages.currentIndex() == 1:
                    self.memory.load()
            remote_key = (pid, data["ref"], data["oid"])
            allowed = data["oid"] and p["settings"]["remote"] and not self.compare.uncommitted
            if not allowed or self.remote_key != remote_key:
                self.clear_remote()
            if allowed and query_remote:
                self.check_remote(root, remote_key)
            self.schedule_memory()

        def fail(msg):
            if not release():
                return
            self.baseline = None
            self.notice.clear()
            self.clear_remote()
            self.compare.reset(
                "請選分支", "無法同步  ·  " + msg, target_message="讀取失敗，請重新整理"
            )
            self.pending_btn.hide()
            self.update_actions()

            def populate(names):
                if self.pid == pid and not self.baseline:
                    for n in sorted(names, key=branch_sort_key):
                        self.branch.addItem(n, n)
                    self.branch.setEnabled(bool(names))

            Job(self, lambda _: branches(root), populate, lambda _: None)

        Job(self, read, ready, fail)

    def clear_remote(self):
        self.remote_key = self.remote_check = None
        self.remote.clear()
        self.remote.setToolTip("")

    def check_remote(self, root, key):
        if self.remote_check is not None:
            return
        self.remote_key = key
        request = self.remote_check = object()
        self.remote.setText("查詢遠端…")
        self.remote.setToolTip("")

        def finish(msg):
            if self.remote_check is not request:
                return
            self.remote_check = None
            stamp = datetime.datetime.now()
            self.remote.setText(f"{msg}  ·  {stamp:%H:%M}")
            self.remote.setToolTip(
                f"上次查詢 {stamp:%Y-%m-%d %H:%M:%S}。按「重新整理」可再次查詢。\n"
                "比較基準分支尖端與 origin，所選提交仍使用已下載的版本。"
            )

        Job(
            self,
            lambda _: remote_status(root, key[1], key[2]),
            finish,
            lambda _: finish("遠端狀態未知"),
        )

    def schedule_memory(self):
        # Reconsider pending work when the baseline, page or draft changes.
        if self.pages.currentIndex() != 0 or not self.pid or not self.baseline:
            self.notice.clear()
            return
        if not self.dash.prompt.toPlainText().strip():
            QTimer.singleShot(0, self.start_pending_memory)
        elif not self.busy:
            self.notice.clear()

    def start_pending_memory(self):
        if (
            self.busy
            or self.closing
            or self.watching
            or self.compare.paging
            or QApplication.activePopupWidget()
            or QApplication.activeModalWidget()
            or self.updates.downloading
        ):
            return
        if not self.pid or not self.baseline or not self.baseline["oid"]:
            return
        p = self.db.project(self.pid)
        if (
            self.compare.workspace
            and not self.compare.uncommitted
            and self.compare.base.currentIndex() == 0
            and self.pages.currentIndex() == 0
            and (record := self.db.branch(self.pid, p["ref"]))
            and record["tip"] == p["current"]
        ):
            if not p["settings"]["auto_memory"]:
                if record["memory"] != record["tip"]:
                    rev = self.db.manifest(record["memory"])["rev"]
                    self.notice.display(
                        "手動選擇記憶版本",
                        f"目前採用 {rev[:9]} 的記憶。"
                        if self.db.done(record["memory"])
                        else "尚未建立記憶。",
                        "選擇版本",
                    )
                else:
                    self.notice.clear()
                return
            if record["anchor"] != record["tip"]:
                if run := self.db.tracked_review(record):
                    self.notice.review(p, record, run)
                elif not self.dash.prompt.toPlainText().strip():
                    self.begin(
                        RANGE,
                        "",
                        initial={
                            "interval": [record["anchor"], record["tip"]],
                            "interval_branch": p["ref"],
                            "memory_review": True,
                        },
                    )
                return
            self.notice.clear()
            if (
                not self.dash.prompt.toPlainText().strip()
                and record["learn"]
                and (previous := self.db.claim_memory(p))
            ):
                self.begin(LEARN, "", initial={"incremental": previous})
        else:
            self.notice.clear()

    def compact(self):
        if not self.pid:
            return
        if self.monitor is None:
            self.monitor = Monitor(self)
        self.monitor.sync()
        self.monitor.showNormal()
        self.hide()

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.monitor:
            self.monitor.hide()

    def dragEnterEvent(self, event):
        if (
            not self.busy
            and event.mimeData().hasUrls()
            and Path(event.mimeData().urls()[0].toLocalFile()).is_dir()
        ):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if not self.busy:
            path = event.mimeData().urls()[0].toLocalFile()
            if path:
                self.add(path)

    def closeEvent(self, event):
        if self.updates.downloading:
            event.ignore()
            return
        if self.busy:
            event.ignore()
            if self.tray:
                self.hide()
                self.tray.showMessage("循跡", "任務繼續執行，點系統匣圖示即可返回。")
            else:
                self.showMinimized()
            return
        self.closing = True
        if any(j.thread.isRunning() for j in self.findChildren(Job)):
            event.ignore()
            QTimer.singleShot(250, self.close)
            return
        event.accept()
        if self.monitor:
            self.monitor.hide()
        if self.tray:
            self.tray.hide()
        QTimer.singleShot(0, QApplication.quit)

    def help(self):
        import sys

        from PySide6.QtWidgets import QDialog

        d = QDialog(self)
        d.resize(650, 560)
        d.setWindowTitle("使用說明  ·  循跡")
        doc = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1])) / "README.md"
        content = (
            doc.read_text(encoding="utf-8")
            if doc.is_file()
            else "加入專案後可比對工作區與基準分支，獨立審查邏輯和寫法。"
        )
        put(
            col(d, 10, 18),
            put(
                row(),
                label("循跡 TraceDesk  " + DISPLAY_VERSION, "section"),
                None,
                btn("檢查更新", lambda: (d.accept(), self.updates.manual()), "link"),
            ),
            view(content),
            put(
                row(),
                label("Ctrl + O  加入專案     Ctrl + Enter  執行     F1  說明", "small"),
                None,
                btn("關閉", d.accept),
            ),
        )
        d.exec()

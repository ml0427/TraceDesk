"""Main window. A single active job is shared by the dashboard, tray and history."""

from __future__ import annotations

import datetime
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, QUrl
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

from .bridge import Codex, Control
from .changes import project_root, verify
from .dialogs import ProjectDialog, Settings
from .engine import (
    BUILD,
    FIX,
    LEARN,
    LOCAL,
    REVIEW_ONLY,
    WATCH,
    Pipeline,
    accept,
    check_request,
    stages,
)
from .files import Problem, capture, resolve_ref
from .panels import History, Memory, ResultDialog, color
from .reports import usage_text
from .sample import DEMO_REQUEST, create_demo
from .store import Store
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
    combo,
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
        self.demo = btn("試用範例", owner.demo, "plain")
        self.saved = frame()
        self.recent = Choice()
        self.recent.setAccessibleName("已加入的專案")
        self.recent.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.resume = btn("開啟專案", owner.open_saved)
        put(row(self.saved, 12, 14), label("已加入的專案", "muted"), (self.recent, 1), self.resume)
        self.saved.hide()
        put(
            a,
            None,
            put(row(), label("TRACE DESK     /     01", "mint"), None),
            label("先選一個可信任的版本", "headline"),
            label(
                "用 Git 版本或本機資料夾建立基準。\n每次修改後，分開檢查原有邏輯與專案寫法。",
                "muted",
                True,
            ),
            4,
            put(row(), self.start, self.demo, None),
            None,
        )
        inner = row(main, 14, 28)
        inner.addLayout(a, 3)
        inner.addWidget(BranchArt(), 2)
        put(box, None, main, self.saved, 6)
        features = row(None, 18)
        for n, title, text in [
            ("01", "保存基準", "只讀取選定版本，保留原始工作目錄。"),
            ("02", "分開審查", "每一階段各開新對話，共用必要的程式依據。"),
            ("03", "驗收後更新", "比對差異，確認後再更新本機記憶。"),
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
                btn("查看使用說明", owner.help, "link"),
            ),
        )


HINTS = {
    REVIEW_ONLY: "填入原始需求，讓審查者知道哪些行為允許改變。可留空。",
    BUILD: "想改什麼？請描述預期行為、適用範圍或檔案名稱。",
    LOCAL: "比對上次驗收與工作目錄，包含 Git 尚未忽略的新增檔案。",
    FIX: "請確認修正需求。會帶入上一份報告中未通過的項目。",
}
ACTIONS = {REVIEW_ONLY: "開始審查", BUILD: "開始實作", LOCAL: "盤點差異", FIX: "開始修正"}
NOTES = {
    REVIEW_ONLY: "唯讀比較工作目錄  ·  使用訂閱",
    BUILD: "先產生候選差異，確認後才寫入",
    LOCAL: "只在本機執行  ·  不使用訂閱",
    FIX: "修正後重新審查  ·  不直接寫入",
}


class Dashboard(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        box = col(self, 12)
        composer = frame()
        self.mode = combo([REVIEW_ONLY, BUILD, LOCAL])
        self.mode.setFixedWidth(130)
        self.mode.currentTextChanged.connect(self.mode_changed)
        self.note = label("", "muted")
        self.go = btn("開始審查", owner.run_new, "primary", "Ctrl + Enter")
        self.go.setMinimumWidth(108)
        self.prompt = QPlainTextEdit()
        self.prompt.setObjectName("flat")
        self.prompt.setTabChangesFocus(True)
        self.prompt.setFixedHeight(58)
        self.prompt.setAccessibleName("本次需求")
        put(
            col(composer, 10, (16, 12, 16, 12)),
            self.prompt,
            line(),
            put(row(None, 12), self.mode, self.note, None, self.go),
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
        self.console.setMinimumHeight(68)
        self.usage = label("本機就緒", "small")
        self.pause = btn("暫停", owner.pause, "plain")
        self.halt = btn("停止", owner.stop, "danger")
        self.result = btn("查看結果", owner.result)
        self.result.setEnabled(False)
        self.pause.hide()
        self.halt.hide()
        put(
            col(terminal, 9, (16, 11, 12, 10)),
            put(
                row(),
                label(">_", "mint"),
                label("執行紀錄", "section"),
                None,
                btn(
                    "複製",
                    lambda: QApplication.clipboard().setText(self.console.toPlainText()),
                    "plain",
                ),
            ),
            (self.console, 1),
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
        box.setStretch(1, 1)
        self.mode_changed()

    def mode_changed(self, *_):
        m = self.mode.currentText()
        if m not in HINTS:
            return
        self.note.setText(NOTES[m])
        self.go.setText(ACTIONS[m])
        self.prompt.setPlaceholderText(HINTS[m])
        self.prompt.setEnabled(m != LOCAL and not self.owner.busy)
        if not self.owner.busy:
            self.flow.show_steps(stages(m))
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
    """Small monitor shares the console document, not a second task or process."""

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
        self.log.document().contentsChanged.connect(self.tail)
        self.stop = btn("停止", owner.stop, "danger")
        self.pause = btn("暫停", owner.pause, "plain")
        self.usage = label("", "small")
        self.usage.setMinimumWidth(0)
        put(
            col(self, 7, (14, 10, 14, 10)),
            put(row(), self.name, None, self.state, self.clock),
            line(),
            (self.log, 1),
            line(),
            put(row(), (self.usage, 1), self.pause, self.stop, btn("回工作台", owner.restore)),
        )

    def tail(self):
        if self.isVisible():
            QTimer.singleShot(0, self.scroll_bottom)

    def scroll_bottom(self):
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def sync(self):
        o = self.owner
        d = o.dash
        self.name.setText(o.projects.currentText().split("   /   ")[0][:12])
        self.state.setText(
            o.stage if o.busy and d.state.text() == "執行中" and o.stage else d.state.text()
        )
        self.clock.setText(d.elapsed.text())
        self.usage.setText(d.usage.text())
        self.stop.setVisible(o.busy and o.control is not None)
        self.pause.setVisible(o.busy and o.control is not None)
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
        self.feedback = []
        self.watching = False
        self.stage = ""
        self.active_mode = ""
        self.live_start = 0
        self.watch_message = ""
        self.setWindowTitle("循跡  ·  TraceDesk")
        self.resize(850, min(680, self.screen().availableGeometry().height() - 48))
        self.setMinimumSize(720, 525)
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
        self.welcome = Welcome(self)
        self.main = QWidget()
        self.central.addWidget(self.welcome)
        self.central.addWidget(self.main)
        put(layout, head, (self.central, 1))
        body = col(self.main, 12, (20, 12, 20, 11))
        self.projects = Choice()
        self.projects.setObjectName("project")
        self.projects.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.projects.setMinimumWidth(125)
        self.projects.currentIndexChanged.connect(self.switched)
        self.ref = label("", "chip")
        self.add_button = btn("＋  加入", self.add, "plain")
        self.config = btn("設定", self.settings, "plain")
        self.openroot = btn("資料夾", self.open_root, "plain")
        self.pages = QStackedWidget()
        self.dash = Dashboard(self)
        self.memory = Memory(self)
        self.history = History(self)
        for page in [self.dash, self.memory, self.history]:
            self.pages.addWidget(page)
        put(
            body,
            put(
                row(), (self.projects, 1), self.ref, 6, self.openroot, self.add_button, self.config
            ),
            (self.pages, 1),
        )
        self.nav[0].setChecked(True)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.timer)
        self.tick.start(500)
        self.watch_timer = QTimer(self)
        self.watch_timer.timeout.connect(self.watch)
        self.watch_timer.start(20000)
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
            self.suspended = (self.pid, self.rid)
        self.pid = self.rid = None
        recent = self.welcome.recent
        recent.clear()
        for i in range(self.projects.count()):
            recent.addItem(self.projects.itemText(i), self.projects.itemData(i))
            recent.setItemData(
                i,
                self.projects.itemData(i, Qt.ItemDataRole.ToolTipRole),
                Qt.ItemDataRole.ToolTipRole,
            )
        recent.setCurrentIndex(self.projects.currentIndex())
        self.welcome.saved.setVisible(bool(recent.count()))
        self.welcome.demo.setText("建立新範例" if recent.count() else "試用範例")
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
        else:
            self.refresh(pid)

    def refresh(self, selected=None, home=False):
        self.suspended = None
        self.projects.blockSignals(True)
        self.projects.clear()
        for i, p in enumerate(self.db.projects()):
            name = p["label"] + "   /   " + p["ref"][:22]
            self.projects.addItem(name, p["id"])
            self.projects.setItemData(
                i, p["root"] + "\n" + p["created"], Qt.ItemDataRole.ToolTipRole
            )
        self.projects.blockSignals(False)
        if home or not self.projects.count():
            self.pid = self.rid = None
            self.projects.blockSignals(True)
            self.projects.setCurrentIndex(max(0, self.projects.findData(selected)))
            self.projects.blockSignals(False)
            self.go_home()
            return
        self.show_workspace(True)
        self.db.set_pref("home", False)
        i = max(0, self.projects.findData(selected))
        if self.projects.currentIndex() == i:
            self.switched()
        else:
            self.projects.setCurrentIndex(i)

    def switched(self, *_):
        pid = self.projects.currentData()
        if not pid:
            return
        self.pid = pid
        self.db.set_pref("selected", pid)
        p = self.db.project(pid)
        self.projects.setToolTip(p["root"])
        base = self.db.manifest(p["base"])
        self.ref.setText("基準  " + (base["rev"] or base["sig"])[:9])
        self.ref.setToolTip(p["ref"] + "\n" + (base["rev"] or base["sig"]))
        self.watch_message = ""
        d = self.dash
        self.feedback = []
        if d.mode.findText(FIX) >= 0:
            d.mode.removeItem(d.mode.findText(FIX))
        d.mode.setCurrentIndex(0)
        d.mode_changed()
        d.prompt.clear()
        d.console.clear()
        self.navigate(0)
        d.append("專案就緒  ·  " + p["label"], ink=MINT)
        d.append(f"基準 {p['ref']}  ·  {len(base['files']):,} 個檔案")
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
            d.append("選擇「審查變更」檢查現有差異，或用「實作需求」提出修改。", ink=DIM)
        self.footer()

    def footer(self):
        p = self.db.project(self.pid)
        opts = p["settings"]
        cards = self.db.cards(p["current"])
        text = (
            f"{len(cards)} 筆 AI 記憶   /   "
            + ("已設定測試" if opts["tests"] else "未設定測試")
            + ("   /   監看提交中" if opts["watch"] else "")
        )
        if self.watch_message:
            text += "   /   " + self.watch_message
        self.dash.footer.setText(text)
        self.dash.footer.setToolTip(text)
        self.dash.more.setText("查看記憶" if self.db.done(p["current"]) else "建立 AI 記憶")

    def add(self, path="", previous=None):
        if self.busy:
            return
        if not path:
            path = QFileDialog.getExistingDirectory(
                self, "選擇專案資料夾", str(Path.home() / "Projects")
            )
            if not path:
                return
        dlg = ProjectDialog(self, self.db, path, previous)
        if dlg.exec():
            self.refresh(dlg.pid)
            if dlg.learn.isChecked():
                self.begin(LEARN, "")

    def demo(self):
        if self.busy:
            return
        self.refresh(create_demo(self.db))
        self.dash.prompt.setPlainText(DEMO_REQUEST)
        self.dash.mode.setCurrentText(LOCAL)
        self.run_new()

    def open_root(self):
        path = self.db.project(self.pid)["root"]
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def settings(self, index=0):
        if self.busy or not self.pid:
            return
        dlg = Settings(self, self.db, self.pid)
        dlg.tabs.setCurrentIndex(index)
        if not dlg.exec():
            return
        if dlg.action == "forget":
            if confirm(
                self,
                "移除專案？",
                "將刪除此基準下的所有本機快照、記憶與任務紀錄，無法復原。原始專案與檔案備份會保留。",
                "移除",
            ):
                self.db.forget(self.pid)
                self.refresh()
        elif dlg.action == "baseline":
            self.add(dlg.p["root"], dlg.p)
        else:
            self.footer()
            if self.pages.currentIndex() == 1:
                self.memory.load()
            self.dash.append("已更新專案設定。", ink=DIM)

    def learn(self):
        if self.busy or not self.pid:
            return
        if self.pages.currentIndex() == 0 and self.dash.more.text() == "查看記憶":
            self.navigate(1)
            return
        p = self.db.project(self.pid)
        if confirm(
            self,
            "建立 AI 記憶？",
            f"使用 ChatGPT 訂閱分析目前驗收版本尚未讀過的文字區段，這次最多 {p['settings']['batch']} 批。不會改動程式碼。",
            "開始分析",
        ):
            self.begin(LEARN, "")

    def set_busy(self, on):
        self.busy = on
        self.home_button.setEnabled(not on)
        self.home_button.setToolTip(
            "請等任務完成或先停止任務" if on else "回到專案首頁  Alt + Home"
        )
        d = self.dash
        for w in (
            self.projects,
            self.config,
            self.add_button,
            d.mode,
            d.go,
            d.more,
            self.memory.rules,
            self.memory.pin,
            self.memory.sync,
        ):
            w.setEnabled(not on)
        d.prompt.setEnabled(not on and d.mode.currentText() != LOCAL)
        d.result.setVisible(not on)
        d.pause.setVisible(on and self.control is not None)
        d.halt.setVisible(on and self.control is not None)
        d.pause.setText("暫停")
        d.halt.setEnabled(True)
        d.pause.setEnabled(True)
        if not on:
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

    def run_new(self):
        if (
            self.busy
            or not self.pid
            or self.pages.currentIndex() != 0
            or QApplication.activeModalWidget()
        ):
            return
        mode = self.dash.mode.currentText()
        request = self.dash.prompt.toPlainText().strip() if mode != LOCAL else ""
        if mode in (BUILD, FIX) and not request:
            info(self, "請先描述本次需求。")
            self.dash.prompt.setFocus()
            return
        self.begin(mode, request)

    def begin(self, mode, request, rid=None):
        if self.busy:
            return
        try:
            check_request(request)
        except Problem as e:
            info(self, e)
            return
        self.active_mode = mode
        self.rid = rid or self.db.new_run(self.pid, mode, request)
        if not rid and mode == FIX:
            self.db.update(self.rid, result={"feedback": self.feedback})
        self.control = Control()
        self.navigate(0)
        self.set_busy(True)
        d = self.dash
        d.console.clear()
        d.elapsed.setText("00:00")
        d.usage.setText("本機" if mode == LOCAL else "ChatGPT")
        d.set_state("執行中")
        d.append(f"#{self.rid}  {mode}" + ("  ·  重試" if rid else ""), ink=MINT)
        d.flow.show_steps(stages(mode))
        self.stage = ""
        run_id = self.rid
        control = self.control
        Job(
            self,
            lambda emit: Pipeline(self.db, run_id, control, emit).execute(),
            self.done,
            self.failure,
            self.progress,
        )

    def progress(self, kind, msg):
        d = self.dash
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

    def done(self, state):
        d = self.dash
        self.timer()
        self.set_busy(False)
        d.result.setEnabled(True)
        d.set_state(state)
        d.flow.show_steps(stages(self.active_mode), self.stage, state)
        r = self.db.run(self.rid)["result"]
        if r.get("rounds"):
            d.flow.mark_round(r["rounds"][-1])
        d.usage.setText(usage_text(r) if self.active_mode != LOCAL else "本機盤點")
        if state in ("需處理", "待驗收", "待套用"):
            d.append("點「查看結果」檢視報告與差異。", ink=GOLD)
        if self.active_mode == LEARN and r.get("remaining"):
            d.append(f"還有 {r['remaining']} 批未讀，可在「專案記憶」繼續。", ink=GOLD)
        if self.active_mode == LOCAL and self.dash.prompt.toPlainText() == DEMO_REQUEST:
            d.append("範例已就緒。可先看差異，再切換到「審查變更」。", ink=BLUE)
        if state in ("已套用", "已驗收") and self.db.project(self.pid)["settings"]["watch"]:
            if d.prompt.toPlainText().strip() == self.db.run(self.rid)["request"]:
                d.prompt.clear()
        if self.tray and not self.isActiveWindow():
            self.tray.showMessage(
                "循跡  ·  " + self.active_mode, state, QSystemTrayIcon.MessageIcon.Information, 5000
            )

    def failure(self, msg):
        self.set_busy(False)
        self.dash.set_state("失敗")
        self.dash.append(msg, ink=RED)
        if self.rid and self.db.run(self.rid)["state"] == "執行中":
            self.db.update(self.rid, state="失敗")
        self.dash.result.setEnabled(bool(self.rid))

    def pause(self):
        if self.control is None:
            return
        d = self.dash
        if self.control.pause.is_set():
            self.control.pause.clear()
            d.pause.setText("暫停")
            d.set_state("執行中")
            d.append("繼續執行。", ink=DIM)
        else:
            self.control.pause.set()
            d.pause.setText("繼續")
            d.set_state("等待下一步")
            d.append("目前步驟結束後暫停。", ink=GOLD)

    def stop(self):
        if self.control is None:
            return
        self.control.stop.set()
        self.dash.halt.setEnabled(False)
        self.dash.pause.setEnabled(False)
        self.dash.set_state("停止中")

    def timer(self):
        if self.busy:
            elapsed = int(time.monotonic() - self.live_start)
            self.dash.elapsed.setText(f"{elapsed // 60:02}:{elapsed % 60:02}")
        if self.monitor and self.monitor.isVisible():
            self.monitor.sync()

    def result(self, rid=None):
        rid = rid or self.rid
        if not rid:
            return
        run = self.db.run(rid)
        dlg = ResultDialog(self, self.db, rid, self.busy)
        if not dlg.exec() or self.busy:
            return
        action = dlg.action
        if action == "dismiss":
            self.db.update(rid, state="已捨棄")
            if self.rid == rid:
                self.dash.set_state("已捨棄")
            self.history.load()
        if action == "accept":
            self.navigate(0)
            if self.rid != rid:
                self.dash.console.clear()
                for e in self.db.events(rid):
                    self.dash.append(e["message"], e["stamp"][11:19])
            self.rid = rid
            self.active_mode = run["mode"]
            self.stage = "驗收"
            self.set_busy(True)
            self.dash.set_state("驗收中")

            def accepted(msg):
                self.db.event(rid, msg)
                self.dash.append(msg, ink=MINT)
                self.done(self.db.run(rid)["state"])

            Job(self, lambda _: accept(self.db, rid), accepted, self.failure)
        if action == "retry":
            self.begin(run["mode"], run["request"], rid)
        if action in ("fix", "review"):
            self.navigate(0)
            if action == "fix":
                rd = run["result"].get("rounds", [{}])[-1]
                self.feedback = [c for c in rd.get("checks", []) if c["verdict"] != "PASS"]
                if rd.get("test") and rd["test"]["code"]:
                    self.feedback.append({"test": rd["test"]})
                if self.dash.mode.findText(FIX) < 0:
                    self.dash.mode.addItem(FIX)
                self.dash.mode.setCurrentText(FIX)
                self.dash.prompt.setPlainText(
                    run["request"] or "修正報告中指出的問題，保留原有行為與寫法。"
                )
                self.dash.append(
                    f"已帶入 #{rid} 的 {len(self.feedback)} 項審查或測試結果，請確認修正需求。",
                    ink=GOLD,
                )
            else:
                self.dash.mode.setCurrentText(REVIEW_ONLY)
            self.dash.prompt.setFocus()
        if action == "memory":
            self.navigate(1)

    def watch(self):
        if (
            self.busy
            or self.watching
            or not self.pid
            or QApplication.activeModalWidget()
            or self.pages.currentIndex() != 0
            or self.dash.prompt.toPlainText().strip()
        ):
            return
        pid = self.pid
        project = self.db.project(pid)
        opts = project["settings"]
        if not opts["watch"]:
            return
        if self.rid and self.db.run(self.rid)["state"] in ("待套用", "待驗收"):
            return
        self.watching = True

        def check(_):
            root = project_root(project)
            oid = resolve_ref(root, "HEAD")
            if oid == opts["watch_oid"]:
                return None
            verify(
                capture(root, oid, project["patterns"]), capture(root, patterns=project["patterns"])
            )
            return oid

        def ready(oid):
            self.watching = False
            if (
                not oid
                or self.busy
                or pid != self.pid
                or QApplication.activeModalWidget()
                or self.dash.prompt.toPlainText().strip()
                or not self.db.project(pid)["settings"]["watch"]
            ):
                return
            self.watch_message = ""
            self.db.configure(pid, {"watch_oid": oid})
            self.begin(WATCH, "")

        def wait(msg):
            self.watching = False
            if pid == self.pid:
                self.watch_message = "等待乾淨的工作目錄"
                self.footer()
                self.dash.footer.setToolTip(msg)

        Job(self, check, ready, wait)

    def compact(self):
        if not self.pid:
            return
        if self.monitor is None:
            self.monitor = Monitor(self)
        self.monitor.sync()
        self.monitor.showNormal()
        self.monitor.tail()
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
        if self.busy:
            event.ignore()
            if self.tray:
                self.hide()
                self.tray.showMessage("循跡", "任務繼續執行，點系統匣圖示即可返回。")
            else:
                self.showMinimized()
            return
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
            else "加入專案後可建立記憶、執行獨立審查與產生候選修改。"
        )
        put(
            col(d, 10, 18),
            label("循跡 TraceDesk", "section"),
            view(content),
            put(
                row(),
                label("Ctrl + O  加入專案     Ctrl + Enter  執行     F1  說明", "small"),
                None,
                btn("關閉", d.accept),
            ),
        )
        d.exec()

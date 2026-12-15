"""Shared native desktop controls."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QSyntaxHighlighter,
    QTextCharFormat,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import VERSION

BG = "#101316"
SURFACE = "#181d21"
BORDER = "#2b3339"
FAINT = "#414d54"
DIM = "#9aa8b1"
TEXT = "#e4ebe9"
MINT = "#64e3ba"
BLUE = "#86bfff"
GOLD = "#f2c579"
RED = "#ff9588"
MONO = "Consolas"
FONT = "Microsoft JhengHei UI"

STYLE = """
* {font-size:14px; color:#e4ebe9; selection-color:#edfffb; selection-background-color:#285447;}
QWidget#root, QMainWindow, QDialog, QMessageBox {background:#101316;}
QToolTip {background:#232c31; color:#e4ebe9; border:1px solid #3f4b53; padding:6px;}
QLabel, QCheckBox {background:transparent;}
QLabel:disabled, QCheckBox:disabled {color:#728089;}
QFrame#card {background:#181d21; border:1px solid #2b3339; border-radius:12px;}
QFrame#terminal {background:#0b0e10; border:1px solid #2b3339; border-radius:12px;}
QFrame#header {background:#14181c; border-bottom:1px solid #282f34;}
QFrame#line {background:#2b3339; border:0;}
QLabel#section {font-size:16px; font-weight:700;}
QLabel#headline {font-size:26px; font-weight:700;}
QLabel#brand {font-size:18px; font-weight:700;}
QLabel#muted {color:#9aa8b1; font-size:13px;}
QLabel#small {color:#9aa8b1; font-size:12px;}
QLabel#mint {color:#64e3ba; font-weight:600;}
QLabel#chip {color:#76ddbd;background:#1a332e;border:1px solid #285045;border-radius:6px;
              font-size:12px;padding:4px 8px;}
QPushButton {background:#242c31; color:#e4ebe9; border:1px solid #364047; border-radius:7px; padding:7px 13px; font-weight:600; min-height:18px;}
QPushButton:hover {background:#303b41; border-color:#49575e;}
QPushButton:pressed {background:#1f2629;}
QPushButton:focus {border:1px solid #60bea1;}
QPushButton#primary {color:#092820; background:#64e3ba; border-color:#64e3ba; font-weight:700;}
QPushButton#primary:hover {background:#88f4cf;}
QPushButton#primary:pressed {background:#4bc69e;}
QPushButton#danger {background:#382420; color:#ffad9f; border-color:#654138;}
QPushButton#danger:hover {background:#512a25;}
QPushButton#link,QPushButton#plain,QPushButton#nav,QPushButton#login {background:transparent; color:#9aa8b1; border:1px solid transparent; padding:7px 10px;}
QPushButton#link {color:#64e3ba;}
QPushButton#login {font-size:12px; padding:5px 7px; font-weight:400; font-family:Consolas,"Microsoft JhengHei UI";}
QPushButton#nav:checked{background:#203831; color:#74e2c0;}
QPushButton#nav:hover, QPushButton#plain:hover,QPushButton#link:hover,QPushButton#login:hover {background:#263036;color:#e4ebe9;}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#nav:disabled,QPushButton#link:disabled {background:transparent; color:#616d75; border-color:transparent;}
QLineEdit,QComboBox,QPlainTextEdit,QListWidget,QSpinBox,QTreeWidget {background:#111619; border:1px solid #323c42; border-radius:7px; padding:7px 10px;}
QLineEdit,QComboBox,QSpinBox {min-height:20px;}
QLineEdit:focus,QComboBox:focus,QPlainTextEdit:focus,QListWidget:focus,QSpinBox:focus,QTreeWidget:focus {border-color:#4c9e86;}
QPlainTextEdit#console,QPlainTextEdit#flat {background:transparent; border:none; padding:0;}
QPlainTextEdit#console {font-family:Consolas,"Microsoft JhengHei UI"; font-size:14px;}
QPlainTextEdit#code {font-family:Consolas,"Microsoft JhengHei UI";font-size:14px; background:#0c1012;}
QComboBox {padding-right:24px;}
QComboBox#project {font-weight:700;background:transparent;border:1px solid transparent;font-size:16px;padding-left:4px;}
QComboBox#project:hover {background:#1b2126;}
QComboBox::drop-down {border:0;width:22px;}
QComboBox QAbstractItemView,QMenu {background:#1a2125; border:1px solid #414e54; padding:4px; selection-background-color:#28453f;outline:none;}
QMenu::item {padding:7px 22px;}
QMenu::item:selected {background:#27463f;}
QListWidget,QTreeWidget {padding:4px; outline:0;}
QListWidget::item,QTreeWidget::item{padding:8px 7px; border-radius:5px;}
QListWidget::item:hover,QTreeWidget::item:hover{background:#1e282d;}
QListWidget::item:selected,QTreeWidget::item:selected {background:#204139; color:#a1f5d8;}
QHeaderView::section {background:#181d21; border:0; padding:8px 7px; color:#9aa8b1; font-size:13px;}
QScrollBar:vertical {width:10px; margin:0; background:transparent;}
QScrollBar:horizontal {height:10px; margin:0; background:transparent;}
QScrollBar::handle {background:#374349; min-height:24px;min-width:24px;border-radius:4px;}
QScrollBar::add-line,QScrollBar::sub-line {width:0;height:0;}
QScrollBar::add-page,QScrollBar::sub-page {background:none;}
QScrollArea {background:transparent;border:0;}
QSplitter::handle {background:transparent;}
QTabWidget::pane {border:0;}
QTabBar::tab {border:0; color:#9aa8b1; padding:9px 14px; margin-bottom:5px; border-bottom:2px solid #262e34;}
QTabBar::tab:selected {color:#64e3ba;border-bottom-color:#64e3ba;}
QCheckBox {spacing:8px; padding:3px 0;}
QCheckBox::indicator {height:15px;width:15px; border:1px solid #62737a;border-radius:4px;background:#192025;}
QCheckBox::indicator:checked {background:#64e3ba; border-color:#64e3ba;}
QCheckBox::indicator:disabled {border-color:#384349;background:#1b2328;}
QSpinBox::up-button,QSpinBox::down-button {width:24px;border:0;background:transparent;}
QProgressBar {background:#303a40;border:0; border-radius:2px;}
QProgressBar::chunk {background:#64e3ba;border-radius:2px;}
"""


def theme(app):
    app.setStyle("Fusion")
    app.setApplicationName("TraceDesk")
    app.setApplicationVersion(VERSION)
    app.setFont(QFont(FONT, 10))
    palette = app.palette()
    for role, color in [
        ("Window", BG),
        ("WindowText", TEXT),
        ("Button", SURFACE),
        ("Text", TEXT),
        ("Base", BG),
        ("AlternateBase", SURFACE),
        ("Highlight", "#285447"),
        ("PlaceholderText", "#83919a"),
        ("ButtonText", TEXT),
        ("Light", FAINT),
        ("Dark", BORDER),
        ("Mid", FAINT),
        ("HighlightedText", TEXT),
    ]:
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
    app.setWindowIcon(logo())


def logo():
    pix = QPixmap(256, 256)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(8, 8)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(MINT))
    p.drawRoundedRect(QRectF(0, 0, 32, 32), 8, 8)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#0c3028"), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(10, 10), QPointF(10, 22))
    path = QPainterPath(QPointF(10, 22))
    path.cubicTo(10, 14, 22, 21, 22, 11)
    p.drawPath(path)
    p.setBrush(QColor(MINT))
    for x, y in [(10, 8), (22, 9), (10, 24)]:
        p.drawEllipse(QPointF(x, y), 2.6, 2.6)
    p.end()
    return QIcon(pix)


def dot(color):
    pix = QPixmap(24, 24)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(4, 4, 16, 16)
    p.end()
    return QIcon(pix)


def row(parent=None, space=8, margin=0):
    layout = QHBoxLayout(parent)
    layout.setSpacing(space)
    layout.setContentsMargins(*((margin,) * 4 if type(margin) is int else margin))
    return layout


def col(parent=None, space=8, margin=0):
    layout = QVBoxLayout(parent)
    layout.setSpacing(space)
    layout.setContentsMargins(*((margin,) * 4 if type(margin) is int else margin))
    return layout


def put(layout, *items):
    for i in items:
        if i is None:
            layout.addStretch()
        elif type(i) is int:
            layout.addSpacing(i)
        elif isinstance(i, QWidget):
            layout.addWidget(i)
        elif isinstance(i, tuple):
            layout.addWidget(*i)
        else:
            layout.addLayout(i)
    return layout


def label(text, style="", wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    return w


def btn(text, slot=None, style="", tip=None):
    w = QPushButton(text)
    w.setObjectName(style)
    w.setAutoDefault(False)
    if slot:
        w.clicked.connect(lambda checked=False: slot())
    if tip:
        w.setToolTip(tip)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    return w


def frame(style="card"):
    w = QFrame()
    w.setObjectName(style)
    return w


def line():
    w = frame("line")
    w.setFixedHeight(1)
    return w


def view(text="", code=False, *, wrap=True):
    w = QPlainTextEdit()
    if not wrap:
        w.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    w.setReadOnly(True)
    if code:
        w.setObjectName("code")
    w.setPlainText(text)
    return w


def chevron(p, x, y, dy=2):
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(DIM), 1.5))
    p.drawPolyline([QPointF(x - 4, y - dy), QPointF(x, y + dy), QPointF(x + 4, y - dy)])


class Tick(QCheckBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#092820" if self.isEnabled() else DIM), 1.9))
        y = self.height() / 2
        p.drawPolyline([QPointF(4, y), QPointF(7, y + 3), QPointF(13, y - 3)])
        p.end()


class Choice(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        chevron(p, self.width() - 15, self.height() / 2)
        p.end()


class Number(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        chevron(p, self.width() - 14, self.height() * 0.33, -1.6)
        chevron(p, self.width() - 14, self.height() * 0.67, 1.6)
        p.end()


def combo(items):
    w = Choice()
    w.addItems(items)
    return w


def confirm(parent, title, msg, ok="繼續", cancel="取消"):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(msg)
    b = box.addButton(ok, QMessageBox.ButtonRole.AcceptRole)
    back = box.addButton(cancel, QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(back)
    box.exec()
    return box.clickedButton() == b


def info(parent, msg, title="循跡"):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(msg)[:1500])
    box.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
    box.exec()


def save_text(parent, filename, text):
    name, _ = QFileDialog.getSaveFileName(
        parent, "匯出到本機", filename, "文字檔 (*.md *.txt *.diff);;所有檔案 (*)"
    )
    if name:
        try:
            Path(name).write_text(text, encoding="utf-8-sig")
        except OSError as e:
            info(parent, e)


def display_path(p):
    return str(p).replace("\\", "/").rstrip("/").split("/")[-1]


class Worker(QObject):
    success = Signal(object)
    failed = Signal(str)
    event = Signal(str, object)
    ended = Signal()

    def __init__(self, func):
        super().__init__()
        self.func = func

    def run(self):
        try:
            result = self.func(self.event.emit)
        except Exception as exc:
            self.failed.emit(str(exc) or type(exc).__name__)
        else:
            self.success.emit(result)
        finally:
            self.ended.emit()


class Job(QObject):
    """Keep all widget callbacks on the GUI thread."""

    def __init__(self, parent, fn, success, error, progress=None):
        super().__init__(parent)
        self.success = success
        self.error = error
        self.progress = progress
        self.thread = QThread(self)
        self.worker = Worker(fn)
        self.worker.moveToThread(self.thread)
        self.worker.success.connect(self.finished)
        self.worker.failed.connect(self.failed)
        self.worker.event.connect(self.changed)
        self.worker.ended.connect(self.worker.deleteLater)
        self.worker.ended.connect(self.thread.quit, Qt.ConnectionType.DirectConnection)
        self.thread.started.connect(self.worker.run)
        self.thread.finished.connect(self.deleteLater)
        self.thread.start()

    def finished(self, val):
        self.thread.wait()
        self.success(val)

    def failed(self, msg):
        self.thread.wait()
        self.error(msg)

    def changed(self, kind, data):
        if self.progress:
            self.progress(kind, data)


class DiffColors(QSyntaxHighlighter):
    def highlightBlock(self, text):
        color = (
            MINT
            if text.startswith("+")
            else RED
            if text.startswith("-")
            else BLUE
            if text.startswith("@@")
            else None
        )
        if color:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self.setFormat(0, len(text), fmt)


class Timeline(QWidget):
    """Vertical stage indicator. Position describes stages, not a time estimate."""

    def __init__(self):
        super().__init__()
        self.setMinimumWidth(156)
        self.setMinimumHeight(104)
        self.items = []
        self.index = -1
        self.state = ""
        self.marks = {}

    def show_steps(self, items, current="", state=""):
        self.items = items
        self.index = items.index(current) if current in items else -1
        self.state = state
        if not current or current == "讀取快照":
            self.marks = {}
        self.update()

    def mark_round(self, rd):
        self.marks = {}
        for check in rd.get("checks", []):
            role = "寫法審查" if check["role"] == "鎖定原文" else check["role"]
            if check["verdict"] != "PASS" and not check.get("cleared"):
                self.marks[role] = "未通過"
            else:
                self.marks.setdefault(role, "通過")
        if "test" in rd:
            self.marks["執行測試"] = (
                "略過"
                if rd.get("test_skipped")
                else "未設定"
                if rd["test"] is None
                else "未通過"
                if rd["test"]["code"]
                else "通過"
            )
        self.update()

    def paintEvent(self, event):
        if not self.items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = min(39, max(20, (self.height() - 24) / max(1, len(self.items) - 1)))
        done = self.state in (
            "完成",
            "已套用",
            "已驗收",
            "已結案",
            "無差異",
            "已略過",
            "單項複核完成",
        )
        for i, title in enumerate(self.items):
            y = 12 + i * step
            active = i == self.index and not done
            passed = i < self.index or (done and i <= self.index)
            color = MINT if passed or active else FAINT
            if active and self.state in ("需處理", "失敗", "中斷", "已停止"):
                color = RED
            if active and self.state in ("待套用", "待驗收", "待結案", "已過期"):
                color = GOLD
            mark = self.marks.get(title)
            if mark:
                active = False
                passed = mark == "通過"
                color = MINT if passed else RED if mark == "未通過" else DIM
                if mark == "未設定":
                    title = "測試未設定"
                if mark == "略過":
                    title = "未授權自動測試"
            if i < len(self.items) - 1:
                p.setPen(QPen(QColor("#386659" if passed else BORDER), 1.4))
                p.drawLine(QPointF(11, y + 9), QPointF(11, y + step - 9))
            p.setPen(QPen(QColor(color), 1.5))
            p.setBrush(QColor(MINT if passed else SURFACE))
            p.drawEllipse(QPointF(11, y), 7, 7)
            if passed:
                p.setPen(QPen(QColor("#122721"), 1.8))
                p.drawPolyline([QPointF(7, y), QPointF(10, y + 3), QPointF(15, y - 3)])
            elif mark in ("未設定", "略過"):
                p.drawLine(QPointF(8, y), QPointF(14, y))
            elif mark == "未通過":
                p.drawLine(QPointF(8, y - 3), QPointF(14, y + 3))
                p.drawLine(QPointF(8, y + 3), QPointF(14, y - 3))
            elif active:
                p.setBrush(QColor(color))
                p.drawEllipse(QPointF(11, y), 2, 2)
            p.setPen(QColor(color if active or mark == "未通過" else TEXT if passed else DIM))
            p.drawText(
                QRectF(31, y - 12, self.width() - 31, 24), Qt.AlignmentFlag.AlignVCenter, title
            )
        p.end()

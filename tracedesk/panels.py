from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from .engine import BUILD, FIX, LEARN, LOCAL
from .knowledge import delta_text, index_details, order, overview, units
from .reports import report
from .ui_kit import (
    BLUE,
    DIM,
    GOLD,
    MINT,
    RED,
    DiffColors,
    btn,
    col,
    combo,
    confirm,
    info,
    label,
    put,
    row,
    save_text,
    view,
)


def color(state):
    if state in ("需處理", "失敗", "中斷", "已停止"):
        return RED
    if state in ("待套用", "待驗收", "執行中"):
        return GOLD
    if state in ("完成", "已驗收", "已套用"):
        return MINT
    return DIM


class ChangesPanel(QWidget):
    def __init__(self, old, new, parent=None):
        super().__init__(parent)
        self.old = old
        self.new = new
        self.paths = old.delta(new)
        self.files = QListWidget()
        self.files.setMinimumWidth(148)
        self.code = view("", True)
        self.highlighter = DiffColors(self.code.document())
        for name in self.paths:
            status = "＋" if name not in old.files else "－" if name not in new.files else "M"
            item = QListWidgetItem(f"{status}   {name}")
            item.setToolTip(name)
            item.setForeground(QColor(MINT if status == "＋" else RED if status == "－" else BLUE))
            self.files.addItem(item)
        self.files.currentRowChanged.connect(self.show_file)
        split = QSplitter()
        split.addWidget(self.files)
        split.addWidget(self.code)
        split.setHandleWidth(10)
        split.setSizes([205, 540])
        split.setStretchFactor(1, 1)
        put(
            col(self, 8),
            split,
            put(
                row(),
                label(f"{len(self.paths)} 個差異檔案", "muted"),
                None,
                btn("匯出完整差異", self.export, "link"),
            ),
        )
        if self.paths:
            self.files.setCurrentRow(0)
        else:
            self.code.setPlainText("這兩個快照內容相同。")

    def show_file(self, i):
        if i < 0:
            return
        content = delta_text(self.old, self.new, self.paths[i])
        self.code.setPlainText(
            content[:250000] + ("\n… 其餘請匯出完整差異。" if len(content) > 250000 else "")
        )

    def export(self):
        text = "".join(delta_text(self.old, self.new, n) for n in self.paths)
        save_text(self, "changes.diff", text)


class ResultDialog(QDialog):
    def __init__(self, parent, db, rid, busy=False):
        super().__init__(parent)
        self.setWindowTitle("任務結果  ·  循跡")
        self.resize(860, min(680, self.screen().availableGeometry().height() - 48))
        self.db = db
        self.rid = rid
        self.action = ""
        run = db.run(rid)
        state = run["state"]
        mode = run["mode"]
        title = label(state, "section")
        title.setStyleSheet("color:" + color(state))
        tabs = QTabWidget()
        self.tabs = tabs
        self.summary = report(db, rid)
        tabs.addTab(view(self.summary), "報告")
        if run["target"]:
            new = db.snapshot(run["target"])
            if run["source"] and run["source"] != run["target"] and mode in (FIX, BUILD):
                tabs.addTab(ChangesPanel(db.snapshot(run["source"]), new), "候選修改")
                if state == "待套用":
                    tabs.setCurrentIndex(1)
            if mode != LEARN:
                tabs.addTab(ChangesPanel(db.snapshot(run["parent"]), new), "相對上次驗收")
                if mode == LOCAL:
                    tabs.setCurrentIndex(tabs.count() - 1)
            if new.skipped:
                tabs.addTab(
                    view("\n".join(f"{why}   {name}" for name, why in new.skipped.items()), True),
                    "排除範圍",
                )
        log = "\n".join(e["stamp"][11:19] + "   " + e["message"] for e in db.events(rid))
        tabs.addTab(view(log, True), "執行紀錄")
        actions = put(
            row(),
            btn(
                "匯出報告",
                lambda: save_text(
                    self, f"trace-{rid}.md", self.summary + "\n\n## 執行紀錄\n" + log
                ),
                "link",
            ),
            None,
            btn("關閉", self.reject, "plain"),
        )
        if not busy:
            if state in ("待套用", "待驗收"):
                put(
                    actions,
                    btn("捨棄結果", lambda: self.finish("dismiss"), "danger"),
                    btn(
                        "套用並驗收" if state == "待套用" else "驗收記憶",
                        lambda: self.finish("accept"),
                        "primary",
                    ),
                )
            elif state in ("失敗", "中斷", "已停止"):
                put(actions, btn("重試任務", lambda: self.finish("retry"), "primary"))
            elif state == "需處理":
                put(actions, btn("帶入修正需求", lambda: self.finish("fix"), "primary"))
            elif mode == LOCAL and state == "完成":
                put(actions, btn("準備審查", lambda: self.finish("review"), "primary"))
            elif mode == LEARN:
                put(actions, btn("查看記憶", lambda: self.finish("memory"), "primary"))
        put(
            col(self, 12, 18),
            put(row(), label(f"#{rid}   {mode}", "section"), None, title),
            tabs,
            actions,
        )

    def finish(self, action):
        if action == "dismiss" and not confirm(
            self, "捨棄結果", "不會修改專案。這份結果會留在紀錄中，但不能再套用。", "捨棄"
        ):
            return
        if action == "accept":
            run = self.db.run(self.rid)
            if run["state"] == "待套用":
                warning = (
                    "即將寫入下列檔案並更新記憶。套用前會再次比對並備份原檔。\n\n"
                    + "\n".join(run["result"]["proposed"][:15])
                )
                if not run["result"]["rounds"][-1].get("test"):
                    warning += "\n\n未執行測試，請先確認差異。"
                if not confirm(self, "套用候選修改？", warning, "確認套用"):
                    return
        self.action = action
        self.accept()


class History(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.table = QTreeWidget()
        self.table.setHeaderLabels(["時間", "任務", "狀態", "需求"])
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for i, w in enumerate([140, 118, 105]):
            self.table.setColumnWidth(i, w)
        self.table.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(lambda *_: self.open())
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋任務或需求")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        self.rows = []
        put(
            col(self, 12),
            put(row(), label("任務紀錄", "section"), None, self.search),
            self.table,
            put(
                row(),
                label("雙擊查看完整報告、差異與執行紀錄。", "muted"),
                None,
                btn("查看結果", self.open, "primary"),
            ),
        )

    def load(self):
        self.rows = self.owner.db.runs(self.owner.pid)
        self.filter()

    def filter(self, *_):
        self.table.clear()
        q = self.search.text().strip().lower()
        for r in self.rows:
            if q and not any(q in str(r[k]).lower() for k in ("mode", "state", "request", "id")):
                continue
            item = QTreeWidgetItem(
                [
                    r["created"][5:16].replace("T", "  "),
                    r["mode"],
                    r["state"],
                    r["request"].replace("\n", " ") or "—",
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, r["id"])
            item.setToolTip(3, r["request"])
            item.setForeground(2, QColor(color(r["state"])))
            self.table.addTopLevelItem(item)
        if self.table.topLevelItemCount():
            self.table.setCurrentItem(self.table.topLevelItem(0))

    def open(self):
        item = self.table.currentItem()
        if item:
            self.owner.result(item.data(0, Qt.ItemDataRole.UserRole))


class Memory(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.db = owner.db
        self.version = combo(["目前驗收", "最初基準"])
        self.kind = combo(
            ["全部", "AI 記憶", "手動規範", "版本紀錄", "檔案索引", "排除清單", "鎖定原文"]
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋記憶、檔名、程式碼")
        self.search.setClearButtonEnabled(True)
        self.left = QListWidget()
        self.left.setMinimumWidth(190)
        self.right = view("", True)
        split = QSplitter()
        split.addWidget(self.left)
        split.addWidget(self.right)
        split.setSizes([280, 480])
        split.setStretchFactor(1, 1)
        split.setHandleWidth(12)
        self.hint = label("", "muted", True)
        self.sync = btn("補齊記憶", owner.learn, "primary")
        self.rules = btn("編輯手動規範", lambda: owner.settings(1))
        self.pin = btn(
            "鎖定原文", self.toggle_pin, tip="選取檔案索引中的程式文字，或直接鎖定 AI 記憶的原文。"
        )
        self.pin.hide()
        put(
            col(self, 10),
            put(row(), self.version, self.kind, (self.search, 1)),
            self.hint,
            (split, 1),
            put(row(), btn("匯出記憶", self.export, "link"), None, self.pin, self.rules, self.sync),
        )
        self.version.currentIndexChanged.connect(self.load)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.left.currentRowChanged.connect(self.detail)
        self.records = []
        self.displayed = []
        self.snap = None

    def load(self, *_):
        if not self.owner.pid:
            return
        p = self.db.project(self.owner.pid)
        vid = p["base"] if self.version.currentIndex() == 1 else p["current"]
        self.snap = s = self.db.snapshot(vid)
        cards = self.db.cards(vid)
        covered = len(self.db.done(vid))
        total = sum(1 for _ in units(s))
        self.sync.setEnabled(vid == p["current"] and not self.owner.busy and covered < total)
        self.sync.setText("已分析完畢" if covered >= total else "補齊記憶")
        self.rules.setEnabled(not self.owner.busy)
        self.pin.setEnabled(not self.owner.busy)
        self.quotes = {}
        self.pins = p["settings"]["pins"]
        self.hint.setText(
            f"{(s.rev or s.signature())[:10]}   ·   {len(s.files):,} 檔   ·   AI 已讀 {covered:,} / {total:,} 區段   ·   {len(cards):,} 筆引文   ·   {len(s.skipped):,} 項排除"
        )
        self.records = [
            (
                0,
                "專案概覽",
                overview(s)
                + "\n\n專案位置\n"
                + p["root"]
                + "\n\n基準版本\n"
                + p["ref"]
                + "\n\nAI 記憶附有可核對的原文。引文的存在不代表解讀一定正確，可在手動規範補充或更正。",
                "",
            )
        ]
        for pin in self.pins:
            path = pin["path"]
            self.records.append((6, "鎖定  ·  " + path, pin["quote"], path))
        for c in cards:
            text = f"【{c['category']}】{c['title']}\n\n{c['detail']}\n\n來源   {c['path']}:{c['line']}\n\n{c['quote']}\n\n原文前後\n"
            text += "\n".join(
                f"{i + 1:>5}  {t[:600]}"
                for i, t in enumerate(s.files.get(c["path"], "").splitlines())
                if abs(i + 1 - c["line"]) <= 4
            )
            self.quotes[text] = c["quote"]
            self.records.append((1, c["category"] + "  ·  " + c["title"], text, c["path"]))
        self.records.append(
            (
                2,
                "目前手動規範",
                p["settings"]["rules"] or "未設定。你可以補充 AI 必須遵循的規範。",
                "",
            )
        )
        for item in self.db.history(self.owner.pid):
            when = item["stamp"][:16].replace("T", " ")
            self.records.append(
                (
                    3,
                    when + "   " + item["reason"].split("\n")[0][:25],
                    when + "\n\n" + item["reason"] + "\n\n快照編號  " + str(item["version"]),
                    "",
                )
            )
        for n in sorted(s.files, key=order):
            self.records.append((4, n, "", n))
        for n, reason in s.skipped.items():
            self.records.append((5, n, n + "\n\n排除原因  " + reason, n))
        self.refresh()

    def refresh(self, *_):
        q = self.search.text().strip().casefold()
        k = self.kind.currentIndex()
        self.left.clear()
        self.pin.hide()
        self.displayed = []
        for tag, title, text, path in self.records:
            if k and tag != k:
                continue
            if (
                q
                and q not in (title + text + path).casefold()
                and not (tag == 4 and q in self.snap.files[path].casefold())
            ):
                continue
            self.displayed.append((tag, title, text, path))
            item = QListWidgetItem(title)
            item.setToolTip(title)
            self.left.addItem(item)
        if self.displayed:
            self.left.setCurrentRow(0)
        else:
            self.right.setPlainText("這個範圍尚無相符的紀錄。")

    def detail(self, index):
        if index < 0 or index >= len(self.displayed):
            return
        tag, title, text, path = self.displayed[index]
        self.pin.setVisible(tag in (1, 4, 6))
        if tag == 4:
            self.pin.setText("鎖定選取文字")
        elif tag == 6:
            self.pin.setText("解除鎖定")
        elif tag == 1:
            self.pin.setText(
                "解除鎖定" if dict(path=path, quote=self.quotes[text]) in self.pins else "鎖定引文"
            )
        if tag == 4:
            src = self.snap.files[path]
            q = self.search.text().strip()
            loc = src.lower().find(q.lower()) if q else 0
            start = max(0, loc - 4000)
            text = (
                title
                + "\n\n"
                + index_details(path, src)
                + "\n\n原始碼"
                + ("（節錄）" if len(src) > 90000 else "")
                + "\n\n"
                + src[start : start + 90000]
            )
        self.right.setPlainText(text)
        if self.search.text().strip():
            self.right.find(self.search.text().strip())

    def toggle_pin(self):
        idx = self.left.currentRow()
        if self.owner.busy or idx < 0:
            return
        tag, title, text, path = self.displayed[idx]
        if tag == 1:
            quote = self.quotes[text]
        elif tag == 6:
            quote = text
        elif tag == 4:
            quote = self.right.textCursor().selectedText().replace("\u2029", "\n").strip()
            if len(quote) < 3 or len(quote) > 4000 or quote not in self.snap.files[path]:
                info(self, "請在右側原始碼中選取 3 至 4,000 字的連續文字。")
                return
        else:
            return
        pin = dict(path=path, quote=quote)
        if pin in self.pins:
            if not confirm(
                self,
                "解除鎖定？",
                "解除後，這段文字不再是驗收的必要條件。\n\n" + path + "\n" + quote[:300],
                "解除",
            ):
                return
            pins = [p for p in self.pins if p != pin]
        else:
            if not confirm(
                self,
                "鎖定原文？",
                "後續驗收會檢查同一檔案中是否保留這段原文。即使只改格式也可能被擋下。這項檢查不能取代行為測試。\n\n"
                + path
                + "\n"
                + quote[:300],
                "鎖定",
            ):
                return
            pins = self.pins + [pin]
        try:
            self.db.configure(self.owner.pid, {"pins": pins})
        except Exception as e:
            info(self, e)
            return
        self.search.clear()
        self.load()
        self.kind.setCurrentIndex(6 if pins else 0)

    def export(self):
        text = "\n\n".join(
            "## " + title + "\n\n" + body
            for tag, title, body, path in self.records
            if tag < 4 or tag == 6
        )
        save_text(self, "project-memory.md", text)

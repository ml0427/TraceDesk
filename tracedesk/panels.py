from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from .baseline import candidates
from .brief import business_report, summarize_legacy
from .display_order import excluded_text, path_key
from .disputes import (
    DISMISS,
    FIX,
    RECHECK,
    REMEMBER,
    RISK,
    SKIP,
    describe,
    matches,
    review_complete,
    unresolved,
)
from .engine import LEARN, LOCAL, MODES, REVIEW_ONLY, check_request
from .files import Problem, reason, toggle_exclusion
from .index_dialog import IndexDialog
from .knowledge import delta_text, index_details, overview, units
from .memory_tree import KINDS, SORTS, MemoryEntry, MemoryTree, ordered
from .reports import report
from .ui_kit import (
    BLUE,
    DIM,
    GOLD,
    MINT,
    RED,
    DiffColors,
    Job,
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
    if state in ("待套用", "待驗收", "執行中", "待結案", "排隊中", "已過期", "已略過"):
        return GOLD
    if state in ("完成", "已驗收", "已套用", "已結案"):
        return MINT
    return DIM


class ChangesPanel(QWidget):
    def __init__(self, old, new, parent=None, scope=None):
        super().__init__(parent)
        self.old = old
        self.new = new
        self.paths = sorted(old.delta(new), key=path_key)
        self.files = QListWidget()
        self.files.setMinimumWidth(148)
        self.code = view("", True)
        self.highlighter = DiffColors(self.code.document())
        scope = scope or {}
        upstream, both = set(scope.get("upstream", [])), set(scope.get("both", []))
        for name in self.paths:
            status = "＋" if name not in old.files else "－" if name not in new.files else "M"
            category = "僅基準  " if name in upstream else "雙方  " if name in both else ""
            item = QListWidgetItem(f"{status}   {category}{name}")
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


class DisputePanel(QWidget):
    def __init__(self, dialog, rd, result):
        super().__init__()
        self.dialog = dialog
        self.options = unresolved(rd)
        self.rulings = result.get("rulings", [])
        scope = result.get("scope", {})
        self.workspace = scope.get("kind") == "workspace"
        self.git_workspace = self.workspace and bool(scope.get("base") and scope.get("tip"))
        self.remember = btn(REMEMBER, lambda: self.send(REMEMBER))
        self.remember.setToolTip(
            "之後僅在相同檔案仍是同一份本機未暫存修改時，自動略過該檔案的 AI 審查。"
        )
        self.drafts = {}
        self.current = None
        self.pick = combo([])
        self.pick.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pick.setMinimumContentsLength(12)
        self.pick.setAccessibleName("選擇審查意見")
        for idx, (key, (check, f)) in enumerate(self.options.items(), 1):
            location = f"{f['path']}:{f['line']}" if f["path"] else f"第 {check['part']} 批摘要"
            self.pick.addItem(f"{idx}   {check['role']}   ·   {location}   {f['issue'][:45]}", key)
        self.detail = view("")
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("反證或裁決理由")
        self.note.setPlaceholderText(
            "貼上檔案路徑、程式碼、測試結果，或說明人工裁決的理由。請勿包含密鑰。"
        )
        self.note.setMaximumHeight(126)
        self.note.setMinimumHeight(72)
        self.pick.currentIndexChanged.connect(self.select)
        self.select()
        selection = put(row(), (self.pick, 1))
        if self.workspace:
            put(
                selection,
                btn(
                    FIX,
                    lambda: self.send(FIX),
                    "primary",
                    "用最新工作區檢查選取的問題，保留其他項目的審查結果。反證可留空。",
                ),
            )
        put(
            col(self, 9, (2, 10, 2, 0)),
            selection,
            (self.detail, 2),
            put(
                row(),
                label("反證或裁決理由", "section"),
                None,
                btn("複製意見", self.copy_finding, "link"),
            ),
            (self.note, 1),
            label(
                "修正後可按「只複核這一項」檢查最新工作區，反證可留空。略過不會送交 AI 複核。"
                if self.workspace
                else "略過可不填理由，不會送交 AI 複核。",
                "muted",
                True,
            ),
            put(
                row(),
                btn(SKIP, lambda: self.send(SKIP)),
                self.remember,
                None,
                btn(RISK, lambda: self.send(RISK), "danger"),
                btn(DISMISS, lambda: self.send(DISMISS)),
                btn("送出反證並獨立複核", lambda: self.send(RECHECK), "primary"),
            ),
        )

    def select(self):
        if self.current:
            self.drafts[self.current] = self.note.toPlainText()
        key = self.current = self.pick.currentData()
        check, f = self.options[key]
        self.remember.setVisible(self.git_workspace and bool(f["path"]))
        text = [f["issue"]]
        if f["evidence"]:
            text += ["依據  " + f["evidence"], "建議  " + f["fix"]]
        else:
            text += ["這項意見來自批次摘要。複核會依原批次和提及的方法查找相關檔案。"]
        for ruling in reversed(self.rulings):
            if ruling["key"] == key:
                text.append("上次裁決  " + ruling["outcome"] + "\n" + ruling["reason"])
                if ruling.get("git_evidence"):
                    text.append(ruling["git_evidence"])
                if ruling["note"]:
                    text.append("先前反證\n" + ruling["note"])
        self.detail.setPlainText("\n\n".join(text))
        self.note.setPlainText(self.drafts.get(key, ""))

    def copy_finding(self):
        check, f = self.options[self.current]
        QApplication.clipboard().setText(
            f"{check['role']}  {f['path']}:{f['line']}\n" + self.detail.toPlainText()
        )

    def send(self, action):
        if action == FIX and not self.workspace:
            return
        note = self.note.toPlainText().strip()
        if not note and action not in (SKIP, REMEMBER, FIX):
            info(self, "請先填寫反證或裁決理由。")
            self.note.setFocus()
            return
        try:
            check_request(note)
        except Problem as exc:
            info(self, exc)
            return
        if action not in (RECHECK, FIX):
            path = self.options[self.current][1]["path"]
            detail = {
                SKIP: "只略過本次選取的意見。下次審查仍會檢查相同改動。",
                REMEMBER: (
                    f"{path}\n\n本次只解除選取的意見。之後在同一專案和基準分支，"
                    "若此路徑的修改前後內容都相同，且是 Git 已追蹤、僅在本機未暫存的修改，"
                    "AI 會略過整個檔案。暫存、提交或內容改變後會重新審查。"
                ),
                DISMISS: "將此項記為誤判，結案後可供日後審查參考。",
                RISK: "保留原審查意見，記錄你決定承擔的風險。這次例外不會成為日後的豁免。",
            }[action]
            if not confirm(self, action + "？", detail + "\n\n不會修改原始專案。", action):
                return
        self.dialog.dispute = (self.current, action, note)
        self.dialog.finish("dispute")


def brief_html(brief, state):
    """Only our template is markup. Every project or model string is escaped."""
    out = [
        f'<div style="font-size:20px;font-weight:bold">{escape(brief.title)}</div>',
        f'<p style="color:{DIM};margin:5px 0 14px">{escape(brief.meta)}</p>',
        f'<p style="font-size:16px;font-weight:bold;color:{color(state)}">{escape(brief.conclusion)}</p>',
    ]
    for heading, entries in brief.sections:
        ink = GOLD if heading in ("需要處理的問題", "需要確認") else MINT
        out.append(
            f'<p style="font-size:15px;font-weight:bold;color:{ink};margin:16px 0 5px">{escape(heading)}</p>'
        )
        if isinstance(entries[0], tuple):
            out.append('<table width="100%" cellspacing="0" cellpadding="7">')
            for i, (name, detail) in enumerate(entries):
                bg = "#20292e" if i % 2 == 0 else "#192025"
                out.append(
                    f'<tr bgcolor="{bg}"><td width="26%"><b>{escape(name)}</b></td><td>{escape(detail)}</td></tr>'
                )
            out.append("</table>")
        else:
            for text in entries:
                out.append(
                    '<p style="margin:4px 0">'
                    + ("•　" if len(entries) > 1 else "")
                    + escape(text)
                    + "</p>"
                )
    return "".join(out)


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
        self.formatting = False
        self.reader = QTextBrowser()
        self.reader.setAccessibleName("白話報告")
        self.reader.setOpenLinks(False)
        self.reader.setStyleSheet(
            "QTextBrowser {background:#12181c;border:1px solid #29353b;border-radius:8px;padding:8px 13px;}"
        )
        page = QWidget()
        self.rewrite = btn("整理舊報告為白話版（使用訂閱）", self.summarize, "link")
        put(col(page, 4), (self.reader, 1), self.rewrite)
        self.show_brief()
        if busy:
            self.rewrite.setEnabled(False)
        tabs.addTab(page, "報告")
        self.technical = view(report(db, rid))
        tabs.addTab(self.technical, "技術詳情")
        r = run["result"]
        rd = (r.get("rounds") or [{}])[-1]
        retry_dispute = (
            state in ("失敗", "已停止", "中斷")
            and r.get("pending")
            and not r["pending"].get("recorded")
        )
        if (
            not busy
            and (r.get("scope") or (mode == REVIEW_ONLY and r.get("policy")))
            and (state == "需處理" or retry_dispute)
            and review_complete(rd)
            and unresolved(rd)
        ):
            self.disputes = DisputePanel(self, rd, r)
            heading = "處理爭議／單項複核" if self.disputes.workspace else "處理爭議"
            tabs.addTab(self.disputes, f"{heading}（{len(self.disputes.options)}）")
        if run["target"]:
            new = db.snapshot(run["target"])
            if run["source"] and run["source"] != run["target"] and not r.get("scope"):
                tabs.addTab(ChangesPanel(db.snapshot(run["source"]), new), "舊版提案")
            if mode != LEARN:
                tabs.addTab(
                    ChangesPanel(db.snapshot(run["parent"]), new, scope=r.get("scope")), "檔案差異"
                )
                if mode == LOCAL:
                    tabs.setCurrentIndex(tabs.count() - 1)
            if new.skipped:
                tabs.addTab(
                    view(excluded_text(new.skipped), True, wrap=False),
                    "排除範圍",
                )
        log = "\n".join(e["stamp"][11:19] + "   " + e["message"] for e in db.events(rid))
        tabs.addTab(view(log, True), "執行紀錄")
        export = btn("匯出報告", self.export_report, "link")
        copy = btn(
            "複製報告", lambda: QApplication.clipboard().setText(self.report_text()), "plain"
        )

        def labels(_):
            details = tabs.currentWidget() is self.technical
            export.setText("匯出技術詳情" if details else "匯出報告")
            copy.setText("複製技術詳情" if details else "複製報告")

        tabs.currentChanged.connect(labels)
        self.log_text = log
        actions = put(row(), export, None, copy, btn("關閉", self.reject, "plain"))
        if not busy:
            scope = r.get("scope", {})
            workspace = mode == REVIEW_ONLY and scope.get("kind") == "workspace"
            if workspace and state not in ("排隊中", "執行中"):
                put(
                    actions,
                    btn(
                        "整份重新審查",
                        lambda: self.finish("rereview"),
                        tip="沿用原需求、比較基準和反證，立即審查最新工作區。",
                    ),
                )
            branch = (
                db.branch(run["project"], scope["branch"]) if scope.get("kind") == "range" else None
            )
            if (
                state == "無差異"
                and branch
                and branch["anchor"] == run["parent"]
                and branch["tip"] == run["target"]
            ):
                put(actions, btn("確認無文字差異", lambda: self.finish("acknowledge"), "primary"))
            elif state == "完成" and mode == LOCAL and scope.get("kind") == "range":
                put(actions, btn("準備審查提交", lambda: self.finish("review_range"), "primary"))
            elif state == "待結案":
                put(
                    actions,
                    btn("捨棄結果", lambda: self.finish("dismiss"), "danger"),
                    btn("確認結案", lambda: self.finish("accept"), "primary"),
                )
            elif (
                mode in MODES
                and state in ("失敗", "中斷", "已停止")
                and (r.get("scope") or not run["source"])
            ):
                if mode != LEARN and not workspace:
                    put(actions, btn("重審工作區", lambda: self.finish("review")))
                put(actions, btn("重試任務", lambda: self.finish("retry"), "primary"))
            elif hasattr(self, "disputes"):
                open_panel = btn(
                    "提出反證", lambda: tabs.setCurrentWidget(self.disputes), "primary"
                )
                if not workspace:
                    put(actions, btn("重審工作區", lambda: self.finish("review")))
                put(actions, open_panel)
                tabs.currentChanged.connect(
                    lambda: open_panel.setVisible(tabs.currentWidget() != self.disputes)
                )
            elif mode == LEARN:
                put(actions, btn("查看記憶", lambda: self.finish("memory"), "primary"))
            elif not workspace and state not in ("排隊中", "執行中"):
                put(
                    actions,
                    btn(
                        "準備審查" if mode == LOCAL else "重新審查工作區",
                        lambda: self.finish("review"),
                        "primary",
                    ),
                )
        put(
            col(self, 12, 18),
            put(row(), label(f"#{rid}   {mode}", "section"), None, title),
            tabs,
            actions,
        )

    def show_brief(self):
        brief = business_report(self.db, self.rid)
        self.summary = brief.text()
        self.reader.setHtml(brief_html(brief, self.db.run(self.rid)["state"]))
        self.rewrite.setVisible(brief.can_summarize)

    def report_text(self):
        if self.tabs.currentWidget() is self.technical:
            return self.technical.toPlainText()
        return self.summary

    def export_report(self):
        if self.tabs.currentWidget() is self.technical:
            save_text(
                self,
                f"trace-{self.rid}-details.md",
                self.report_text() + "\n\n## 執行紀錄\n" + self.log_text,
            )
        else:
            save_text(self, f"trace-{self.rid}.txt", self.summary)

    def summarize(self):
        if self.formatting or not confirm(
            self,
            "整理舊報告？",
            "將使用一次 ChatGPT 訂閱，把這份報告的需求與審查摘要整理成白話說明。原判定與原始報告會保留。",
            "整理摘要",
        ):
            return
        self.formatting = True
        self.rewrite.setText("正在整理舊報告…")
        self.setEnabled(False)

        def done(error=None):
            self.formatting = False
            self.setEnabled(True)
            self.rewrite.setText("整理舊報告為白話版（使用訂閱）")
            if error:
                info(self, error)
            else:
                self.show_brief()

        Job(self, lambda _: summarize_legacy(self.db, self.rid), done, done)

    def reject(self):
        if not self.formatting:
            super().reject()

    def finish(self, action):
        if action == "dismiss" and not confirm(
            self, "捨棄結果", "不會修改專案。這份結果會留在紀錄中，但不能再結案。", "捨棄"
        ):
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
        self.delete_btn = btn("刪除", self.delete_selected, "danger")
        self.delete_btn.setEnabled(False)
        self.table.itemSelectionChanged.connect(self.update_delete)
        self.rows = []
        put(
            col(self, 12),
            put(row(), label("任務紀錄", "section"), None, self.search),
            self.table,
            put(
                row(),
                label("雙擊查看完整報告、差異與執行紀錄。", "muted"),
                None,
                self.delete_btn,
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
        self.update_delete()

    def update_delete(self):
        selected = self.table.selectedItems()
        self.delete_btn.setEnabled(
            not self.owner.busy
            and bool(selected)
            and selected[0].text(2) not in ("執行中", "排隊中")
        )

    def delete_selected(self):
        owner = self.owner
        selected = self.table.selectedItems()
        if owner.busy or not selected or not self.delete_btn.isEnabled():
            return
        item = selected[0]
        pid = owner.pid
        rid = item.data(0, Qt.ItemDataRole.UserRole)
        index = self.table.indexOfTopLevelItem(item)
        if not confirm(
            self,
            "刪除任務紀錄",
            f"確定刪除任務 #{rid}  {item.text(1)}  ·  {item.text(0)}？\n\n"
            "這筆報告、執行紀錄與相關裁決將永久刪除。專案檔案、快照、AI 記憶與記住的略過規則會保留。",
            "刪除",
        ):
            return
        if owner.busy or owner.pid != pid:
            return
        try:
            owner.db.delete_run(pid, rid)
        except Problem as exc:
            info(self, exc)
            self.load()
            return
        if owner.rid == rid:
            owner.reload_last_run()
        else:
            owner.footer()
        self.load()
        if self.table.topLevelItemCount():
            index = min(index, self.table.topLevelItemCount() - 1)
            self.table.setCurrentItem(self.table.topLevelItem(index))

    def open(self):
        item = self.table.currentItem()
        if item:
            self.owner.result(item.data(0, Qt.ItemDataRole.UserRole))


class Memory(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.db = owner.db
        self.version = combo(["目前基準", "加入時的版本"])
        self.kind = combo(KINDS)
        self.sort = combo(SORTS)
        self.sort.setAccessibleName("AI 記憶排序")
        self.sort.setToolTip("AI 記憶排序方式")
        self.sort.setCurrentText(self.db.pref("memory_sort", SORTS[0]))
        self.toggle = btn("全部展開", self.toggle_groups, "link")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋記憶、檔名、程式碼")
        self.search.setClearButtonEnabled(True)
        self.left = MemoryTree()
        self.left.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.left.customContextMenuRequested.connect(self.file_menu)
        self.path_menu = QMenu(self.left)
        self.right = view("", True)
        split = QSplitter()
        split.addWidget(self.left)
        split.addWidget(self.right)
        split.setSizes([320, 480])
        split.setCollapsible(0, False)
        split.setCollapsible(1, False)
        split.setStretchFactor(1, 1)
        split.setHandleWidth(12)
        self.hint = label("", "muted", True)
        self.sync = btn("補齊記憶", owner.learn, "primary")
        self.new_files = btn("確認新增檔案", self.confirm_files, "link")
        self.rules = btn("編輯手動規範", lambda: owner.settings(1))
        self.pin = btn(
            "鎖定原文", self.toggle_pin, tip="選取檔案索引中的程式文字，或直接鎖定 AI 記憶的原文。"
        )
        self.pin.hide()
        put(
            col(self, 10),
            put(row(), self.version, self.kind, self.sort, (self.search, 1)),
            put(row(), (self.hint, 1), self.toggle),
            (split, 1),
            put(
                row(),
                btn("匯出記憶", self.export, "link"),
                self.new_files,
                None,
                self.pin,
                self.rules,
                self.sync,
            ),
        )
        self.version.currentIndexChanged.connect(self.load)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.sort.currentTextChanged.connect(self.change_sort)
        self.left.currentItemChanged.connect(self.detail)
        self.left.itemExpanded.connect(self.adjust_toggle)
        self.left.itemCollapsed.connect(self.adjust_toggle)
        self.records = []
        self.summary = ""
        self.snap = None

    def load(self, *_):
        if not self.owner.pid:
            return
        p = self.db.project(self.owner.pid)
        vid = p["base"] if self.version.currentIndex() == 1 else p["current"]
        self.loaded_project = p["id"], vid
        self.snap = s = self.db.snapshot(vid)
        cards = self.db.cards(vid)
        covered = len(self.db.done(vid))
        total = sum(1 for _ in units(s))
        self.sync.setEnabled(vid == p["current"] and not self.owner.busy and covered < total)
        self.sync.setText("已分析完畢" if covered >= total else "補齊記憶")
        self.rules.setEnabled(not self.owner.busy)
        self.pin.setEnabled(not self.owner.busy)
        self.pins = p["settings"]["pins"]
        self.summary = f"{p['ref'] if vid == p['current'] else '加入時'}   ·   {len(s.files):,} 檔   ·   AI 已讀 {covered:,} / {total:,} 區段   ·   {len(cards):,} 筆引文   ·   {len(s.skipped):,} 項排除"
        self.records = [
            MemoryEntry(
                0,
                "專案概覽",
                overview(s, display=True)
                + "\n\n專案位置\n"
                + p["root"]
                + "\n\n基準版本\n"
                + (p["ref"] if vid == p["current"] else "加入時的版本")
                + "\n"
                + (s.rev or s.signature())
                + "\n\nAI 記憶附有可核對的原文。引文的存在不代表解讀一定正確，可在手動規範補充或更正。",
                "",
            )
        ]
        for pin in self.pins:
            path = pin["path"]
            self.records.append(MemoryEntry(6, path, pin["quote"], path))
        source_lines = {}
        for c in cards:
            text = f"【{c['category']}】{c['title']}\n\n{c['detail']}\n\n來源   {c['path']}:{c['line']}\n\n{c['quote']}\n\n原文前後\n"
            path, line = c["path"], c["line"]
            if path not in source_lines:
                source_lines[path] = s.files.get(path, "").splitlines()
            lines = source_lines[path]
            text += "\n".join(
                f"{i + 1:>5}  {lines[i][:600]}"
                for i in range(max(0, line - 5), min(len(lines), line + 4))
            )
            self.records.append(
                MemoryEntry(1, c["title"], text, c["path"], c["category"], c["line"], c["quote"])
            )
        self.records.append(
            MemoryEntry(
                2,
                "目前手動規範",
                p["settings"]["rules"] or "未設定。你可以補充 AI 必須遵循的規範。",
                "",
            )
        )
        for rule in self.db.rulings(self.owner.pid):
            status = (
                "僅限當次"
                if rule["outcome"] in (RISK, SKIP)
                else "原文相符"
                if matches(rule, s)
                else "原文已變更"
            )
            if rule["outcome"] == REMEMBER:
                status = "已記錄略過條件"
            if rule["outcome"] in ("原判成立", "證據不足"):
                status = "歷史紀錄"
            self.records.append(
                MemoryEntry(
                    7,
                    f"#{rule['task']}  {rule['outcome']}  ·  {rule['file']}",
                    status + "\n\n" + describe(rule),
                    rule["file"],
                )
            )
        for item in self.db.history(self.owner.pid):
            when = item["stamp"][:16].replace("T", " ")
            self.records.append(
                MemoryEntry(
                    3,
                    when + "   " + item["reason"].split("\n")[0][:25],
                    when + "\n\n" + item["reason"] + "\n\n快照編號  " + str(item["version"]),
                    "",
                )
            )
        self.new_files.setVisible(self.version.currentIndex() == 0)
        extra = set()
        skipped = dict(s.skipped)
        if self.version.currentIndex() == 0:
            for n in set(p["settings"]["file_index"]) - s.files.keys() - s.skipped.keys():
                why = reason(n, p["patterns"])
                if why:
                    skipped[n] = why
                else:
                    extra.add(n)
        for n in s.files.keys() | extra:
            self.records.append(MemoryEntry(4, n, "", n))
        for n, why in skipped.items():
            self.records.append(MemoryEntry(5, n, n + "\n\n排除原因  " + why, n))
        self.records = ordered(self.records, self.sort.currentText())
        self.refresh()

    def confirm_files(self):
        if self.owner.busy or not self.owner.pid:
            return
        p = self.db.project(self.owner.pid)
        self.owner.set_busy(True)

        def failed(message):
            self.owner.set_busy(False)
            info(self, message)

        def done(_):
            self.owner.set_busy(False)
            self.owner.watch()

        def choose(paths):
            if not paths:
                failed("目前沒有索引以外的新增檔案。")
                return
            dlg = IndexDialog(self, paths)
            if not dlg.exec():
                self.owner.set_busy(False)
                return
            Job(self, lambda _: self.db.decide_index(p, dlg.selected, dlg.dismissed), done, failed)

        Job(self, lambda _: candidates(self.db, p), choose, failed)

    def file_menu(self, pos):
        item = self.left.itemAt(pos)
        if not item or item.childCount():
            return
        self.left.setCurrentItem(item)
        entry = self.left.current_entry()
        if not entry or entry.kind not in (4, 5):
            return
        path = entry.path
        exclude = entry.kind == 4
        title = "加入排除" if exclude else "取消排除"
        menu = self.path_menu
        menu.clear()
        disabled = ""
        if self.version.currentIndex() != 0:
            disabled = "請切換到目前基準"
        elif self.owner.busy:
            disabled = "任務執行中"
        elif not exclude and path.endswith("/"):
            disabled = "目錄規則請至設定 → 排除管理"
        elif not exclude and self.snap.skipped.get(path, "自訂排除") != "自訂排除":
            disabled = self.snap.skipped.get(path, "非自訂排除")
        elif not exclude and reason(path):
            disabled = reason(path)
        elif exclude and path.split("/")[-1].casefold() in ("agents.md", "agents.override.md"):
            disabled = "專案規範不可排除"
        elif exclude and any(pin["path"] == path for pin in self.pins):
            disabled = "請先解除原文鎖定"
        if disabled:
            menu.addAction(f"{title}（{disabled}）").setEnabled(False)
        else:
            target = self.loaded_project
            menu.addAction(title).triggered.connect(
                lambda: self.change_exclusion(target, path, exclude, title)
            )
        menu.popup(self.left.viewport().mapToGlobal(pos))

    def change_exclusion(self, target, path, exclude, title):
        if self.owner.busy or self.owner.pid != target[0]:
            return
        p = self.db.project(self.owner.pid)
        if target != (p["id"], p["current"]) or self.version.currentIndex() != 0:
            info(self, "基準已變更，請重新選取檔案。")
            return
        try:
            patterns = toggle_exclusion(p["patterns"], path, exclude)
            check_request(patterns)
        except Problem as exc:
            info(self, exc)
            return
        if not confirm(
            self,
            title + "？",
            f"{path}\n\n只變更此路徑，適用於專案所有分支。儲存後會更新基準，舊任務需重新審查。原始檔案會保留。",
            title,
        ):
            return
        self.owner.set_busy(True)
        self.hint.setText("正在更新排除範圍…")

        def done(_):
            self.owner.set_busy(False)
            self.hint.setText(f"已{title}  ·  {path}")
            self.owner.watch()

        def failed(message):
            self.owner.set_busy(False)
            info(self, message)

        Job(self, lambda _: self.db.configure(p["id"], {}, patterns=patterns), done, failed)

    def change_sort(self, sort):
        self.db.set_pref("memory_sort", sort)
        self.records = ordered(self.records, sort)
        self.refresh()

    def toggle_groups(self):
        if all(g.isExpanded() for g in self.left.groups.values()):
            current = self.left.currentItem()
            if current and current.parent():
                self.left.setCurrentItem(current.parent())
            self.left.collapseAll()
        else:
            self.left.expandAll()
        self.adjust_toggle()

    def adjust_toggle(self, *_):
        groups = self.left.groups.values()
        self.toggle.setVisible(bool(groups))
        self.toggle.setText("全部收合" if all(g.isExpanded() for g in groups) else "全部展開")

    def refresh(self, *_):
        q = self.search.text().strip().casefold()
        k = self.kind.currentIndex()
        self.sort.setVisible(k in (0, 1))
        entries = [e for e in self.records if (not k or e.kind == k) and e.matches(q, self.snap)]
        self.hint.setText(f"找到 {len(entries):,} 筆符合的紀錄" if q else self.summary)
        context = (self.owner.pid, self.version.currentIndex(), k, self.sort.currentText())
        self.left.populate(entries, context, q)
        self.adjust_toggle()
        self.detail()

    def detail(self, *_):
        self.pin.hide()
        entry = self.left.current_entry()
        self.right.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.NoWrap
            if self.left.needs_horizontal_scroll()
            else QPlainTextEdit.LineWrapMode.WidgetWidth
        )
        if entry is None:
            group = self.left.currentItem()
            if group:
                lines = [group.text(0), ""] + [
                    group.child(i).text(0) for i in range(group.childCount())
                ]
                self.right.setPlainText("\n".join(lines))
            else:
                self.right.setPlainText("這個範圍尚無相符的紀錄。")
            return
        tag, title, text, path = entry.kind, entry.full_title, entry.text, entry.path
        self.pin.setVisible(tag in (1, 4, 6))
        if tag == 4:
            self.pin.setText("鎖定選取文字")
        elif tag == 6:
            self.pin.setText("解除鎖定")
        elif tag == 1:
            self.pin.setText(
                "解除鎖定" if dict(path=path, quote=entry.quote) in self.pins else "鎖定引文"
            )
        if tag == 4 and path not in self.snap.files:
            self.pin.hide()
            text = title + "\n\n已納入檔案索引，目前基準沒有此檔案。"
        elif tag == 4:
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
        entry = self.left.current_entry()
        if self.owner.busy or entry is None:
            return
        tag, text, path = entry.kind, entry.text, entry.path
        if tag == 1:
            quote = entry.quote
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
                "解除後，這段文字不再是結案的必要條件。\n\n" + path + "\n" + quote[:300],
                "解除",
            ):
                return
            pins = [p for p in self.pins if p != pin]
        else:
            if not confirm(
                self,
                "鎖定原文？",
                "後續審查會檢查同一檔案中是否保留這段原文。即使只改格式也可能被擋下。這項檢查不能取代行為測試。\n\n"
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
            "## "
            + ("鎖定  ·  " if entry.kind == 6 else "")
            + entry.full_title
            + "\n\n"
            + entry.text
            for entry in self.records
            if entry.kind < 4 or entry.kind == 6
        )
        save_text(self, "project-memory.md", text)

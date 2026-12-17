from __future__ import annotations

import queue
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTabWidget,
    QWidget,
)

from . import VERSION
from .baseline import FIXED, REMOTE, branch_ref, branch_sort_key, branches, default_branch, head
from .bridge import Codex, cli_version
from .display_order import path_key
from .engine import check_request
from .files import Problem, capture, commit_page, git_root, root_of
from .handoff import install
from .knowledge import batches
from .rule_library import RuleLibrary
from .scope_dialog import ScopeDialog
from .ui_kit import (
    Choice,
    Job,
    Number,
    Tick,
    btn,
    col,
    combo,
    info,
    label,
    line,
    put,
    row,
)
from .waivers import forget_rules, remembered


class ProjectDialog(QDialog):
    def __init__(self, parent, store, initial="", previous=None):
        super().__init__(parent)
        self.db = store
        self.working = False
        self.pid = None
        self.snap = None
        self.setWindowTitle("加入專案  ·  循跡")
        self.resize(630, min(600, self.screen().availableGeometry().height() - 48))
        box = col(self, 9, 17)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("選擇 Git 根目錄或一般資料夾")
        self.browse = btn("瀏覽…", self.choose)
        self.ref = Choice()
        self.ref.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.name = QLineEdit()
        self.name.setMaxLength(70)
        self.patterns = QPlainTextEdit()
        self.patterns.setFixedHeight(65)
        self.patterns.setPlaceholderText("每行一個規則，例如 docs/private 或 *.csv")
        self.learn = Tick("使用 ChatGPT 訂閱建立記憶，分支更新時補入新內容")
        self.learn.setChecked(True)
        self.hint = label("先掃描本機範圍，再決定是否加入。", "muted", True)
        self.showfiles = btn("檢視清單", self.filelist, "link")
        self.showfiles.setEnabled(False)
        self.cont = btn("掃描範圍", self.scan, "primary")
        self.cancel = btn("取消", self.reject, "plain")
        self.options = QWidget()
        area = col(self.options, 6)
        put(
            area,
            label("專案位置", "muted"),
            put(row(), (self.path, 1), self.browse),
            label("顯示名稱", "muted"),
            self.name,
            label("基準分支", "muted"),
            self.ref,
            label("額外排除項目", "muted"),
            self.patterns,
        )
        put(
            box,
            label("加入工作區", "headline"),
            label(
                "可選本機或遠端追蹤分支。遠端使用已下載的版本，請先用 Git fetch 更新。切換基準不會切換工作分支。",
                "muted",
                True,
            ),
            self.options,
            self.learn,
            label(
                "本機會保存文字快照。AI 分析會分批傳送納入的程式碼到 Codex，首次最多 6 批。請先確認檔案範圍。",
                "small",
                True,
            ),
            line(),
            put(row(), (self.hint, 1), self.showfiles),
            None,
            put(row(), None, self.cancel, self.cont),
        )
        self.ref.currentIndexChanged.connect(self.reset)
        self.patterns.textChanged.connect(self.reset)
        if previous:
            self.patterns.setPlainText(previous["patterns"])
            self.learn.setChecked(False)
        if initial:
            QTimer.singleShot(0, lambda: self.load(initial))

    def reset(self, *_):
        if self.working:
            return
        self.snap = None
        self.cont.setText("掃描範圍")
        self.showfiles.setEnabled(False)
        self.hint.setText("已預設略過常見密鑰、連結、二進位檔及大型檔案。")

    def busy(self, on):
        self.working = on
        self.options.setEnabled(not on)
        self.cont.setEnabled(not on)
        self.cancel.setEnabled(not on)
        self.learn.setEnabled(not on)
        self.showfiles.setEnabled(not on and self.snap is not None)

    def reject(self):
        if not self.working:
            super().reject()

    def choose(self):
        path = QFileDialog.getExistingDirectory(
            self, "選擇專案資料夾", self.path.text() or str(Path.home() / "Projects")
        )
        if path:
            self.load(path)

    def fail(self, e):
        self.busy(False)
        self.hint.setText(str(e)[:350])

    def load(self, path):
        try:
            root = root_of(path)
        except Exception as e:
            self.fail(e)
            return
        self.reset()
        self.busy(True)
        self.root = root
        self.path.setText(str(root))
        self.path.setToolTip(str(root))
        self.name.setText(root.name)
        self.ref.clear()
        self.hint.setText("正在讀取 Git 版本…")

        def ready(result):
            names, preferred = result
            for ref in sorted(names, key=branch_sort_key):
                self.ref.addItem(ref, ref)
            if names:
                self.ref.setCurrentText(preferred)
            else:
                self.ref.addItem("初始快照（此資料夾尚無可選分支）", "")
            self.busy(False)
            self.reset()
            if not git_root(root):
                self.hint.setText("一般資料夾會以加入時的快照為基準，請仔細核對清單。")

        def options(_):
            names = branches(root)
            return names, default_branch(root, names)

        Job(self, options, ready, self.fail)

    def scan(self):
        if not self.path.text():
            self.choose()
            return
        if not self.name.text().strip():
            self.hint.setText("請填寫專案名稱。")
            return
        patterns = self.patterns.toPlainText()
        if self.snap is not None:
            self.busy(True)
            self.hint.setText("正在建立本機索引…")
            label_text = self.name.text().strip()
            settings = dict(auto_memory=self.learn.isChecked())

            def saved(pid):
                self.busy(False)
                self.pid = pid
                self.accept()

            Job(
                self,
                lambda _: self.db.add(
                    self.root, label_text, self.ref_name, patterns, self.snap, settings
                ),
                saved,
                self.fail,
            )
            return
        ref = self.ref.currentData()
        if ref is None:
            self.load(self.path.text())
            return
        self.ref_name = ref or FIXED
        if ref:
            ref = branch_ref(ref)
        self.busy(True)
        self.hint.setText("正在掃描專案，尚未傳送內容…")

        Job(self, lambda _: capture(self.root, ref, patterns), self.scanned, self.fail)

    def scanned(self, s):
        if not s.files:
            self.fail("沒有可分析的文字檔，請調整範圍。")
            return
        self.snap = s
        self.busy(False)
        self.hint.setText(
            f"納入 {len(s.files):,} 個文字檔  ·  {s.size / 1048576:.2f} MiB  ·  排除 {len(s.skipped):,} 個項目\n基準  {self.ref_name}  ·  AI 分析共 {sum(1 for _ in batches(s))} 批"
        )
        self.cont.setText("加入專案")

    def filelist(self):
        d = ScopeDialog(self, self.root, self.snap, self.patterns.toPlainText())
        if d.exec():
            self.patterns.setPlainText(d.patterns)
            self.scanned(d.snap)
        d.deleteLater()


def spin(value, low, high):
    w = Number()
    w.setRange(low, high)
    w.setValue(value)
    return w


class Settings(QDialog):
    def __init__(self, parent, db, pid):
        super().__init__(parent)
        self.db = db
        self.pid = pid
        self.p = db.project(pid)
        self.setWindowTitle("專案設定  ·  循跡")
        self.resize(645, 550)
        self.action = ""
        opts = self.p["settings"]
        self.tabs = QTabWidget()
        self.model = combo([])
        self.model.setAccessibleName("模型")
        self.model.addItem("自動（CLI 預設）", "")
        if opts["model"]:
            self.model.addItem(opts["model"], opts["model"])
            self.model.setCurrentIndex(1)
        self.model_list = {}
        self.model_status = label("", "muted", True)
        self.refresh_models = btn("重新整理", self.load_models)
        self.poll_models = QTimer(self)
        self.poll_models.timeout.connect(self.receive_models)
        self.finished.connect(lambda: self.poll_models.stop())
        self.model.currentIndexChanged.connect(self.update_efforts)
        self.effort = combo(list(dict.fromkeys(["low", "medium", "high", "xhigh", opts["effort"]])))
        self.effort.setCurrentText(opts["effort"])
        self.batch = spin(opts["batch"], 1, 100)
        self.timeout = spin(opts["timeout"], 60, 3600)
        self.timeout.setSuffix(" 秒")
        self.rules = QPlainTextEdit()
        self.rules.setPlainText(opts["rules"])
        self.rules.setPlaceholderText("例：標籤一律經由共用解析器處理，禁止另寫第二套解析邏輯。")
        self.auto_memory = Tick("基準更新時自動用訂閱補齊記憶")
        self.remote = Tick("唯讀查詢 origin 的同名分支")
        self.handoff = Tick("允許此工作區接收 Codex 交接")
        for key in ("auto_memory", "remote", "handoff"):
            getattr(self, key).setChecked(opts[key])
        self.remote.setEnabled(git_root(Path(self.p["root"])))
        self.connect_btn = btn("連接 Codex", lambda: self.change_mcp(True))
        self.remove_btn = btn("移除連接", lambda: self.change_mcp(False), "plain")
        self.mcp_status = label("連接後，在 Codex 新對話中說「交給循跡檢查」即可。", "muted", True)
        self.connecting = False
        self.checked_mcp = False
        self.saving = False
        model = QWidget()
        form = QFormLayout()
        form.setSpacing(11)
        for title, w in [
            ("模型", put(row(), (self.model, 1), self.refresh_models)),
            ("推理強度", self.effort),
            ("每階段批次上限", self.batch),
            ("每次對話逾時", self.timeout),
        ]:
            form.addRow(title, w)
        put(
            col(model, 14, (2, 10, 2, 0)),
            label("ChatGPT 訂閱  ·  Codex CLI", "section"),
            label(
                "每一批與每一輪各使用全新對話。批次越多，消耗的訂閱用量越高。",
                "muted",
                True,
            ),
            form,
            self.model_status,
            label(
                "記憶可分多次補齊。審查若超過批次上限會停止，避免只檢查部分差異。", "muted", True
            ),
            None,
        )
        rules = QWidget()
        self.shared = btn("共用規範庫", lambda: RuleLibrary(self, db, pid).exec(), "link")
        put(
            col(rules, 10, (2, 10, 2, 0)),
            put(row(), label("手動規範", "section"), None, self.shared),
            label(
                "下方規範只供此專案使用，最多 6,000 字，請勿放入金鑰。多個專案共用的規範請到規範庫另行確認與儲存。",
                "muted",
                True,
            ),
            self.rules,
        )
        sync = QWidget()
        put(
            col(sync, 10, (2, 10, 2, 0)),
            self.auto_memory,
            self.remote,
            label(
                "每 20 秒檢查本機基準，遠端約每 5 分鐘查詢一次。只顯示同步狀態，不執行 fetch 或 pull。",
                "muted",
                True,
            ),
            None,
        )
        mcp = QWidget()
        put(
            col(mcp, 12, (2, 10, 2, 0)),
            label("Codex 單向交接", "section"),
            label(
                "Codex 送出工作區路徑和需求摘要。循跡收到後會獨立開啟，使用 ChatGPT 訂閱檢查當下的快照。",
                "muted",
                True,
            ),
            self.handoff,
            label(
                "循跡從本機對話核對使用者引文。舊版交接只取最近 8 則可用訊息。原對話只收到收件編號。",
                "muted",
                True,
            ),
            line(),
            label("此電腦的 Codex 連接", "section"),
            put(row(), self.connect_btn, self.remove_btn, None),
            self.mcp_status,
            label(
                "連接與移除會立即更新此帳號的 Codex MCP 設定。工作區選項須按儲存才會生效。",
                "small",
                True,
            ),
            None,
        )
        exclusions = QWidget()
        self.patterns = QPlainTextEdit()
        self.patterns.setAccessibleName("專案永久排除")
        self.patterns.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.patterns.setPlainText(self.p["patterns"])
        self.patterns.setPlaceholderText(
            "每行一個相對路徑、資料夾或萬用字元，例如 docs/private 或 *.csv"
        )
        self.waivers = QListWidget()
        self.waivers.setAccessibleName("記住並略過的變更")
        for rule in sorted(remembered(db, pid), key=lambda r: (r["branch"], path_key(r["path"]))):
            item = QListWidgetItem(f"{rule['path']}  ·  {rule['branch']}  ·  #{rule['run']}")
            item.setToolTip(item.text())
            item.setData(Qt.ItemDataRole.UserRole, rule)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.waivers.addItem(item)
        put(
            col(exclusions, 8, (2, 10, 2, 0)),
            label("專案永久排除", "section"),
            label(
                "每行一條規則，適用於所有分支。/路徑 只排除該檔案，!/路徑 則單獨納入。儲存後會重算基準，請重新審查；歷史快照仍保留。",
                "muted",
                True,
            ),
            (self.patterns, 1),
            label("記住並略過的變更", "section"),
            label(
                "勾選要解除的項目，再按「儲存設定」。"
                if self.waivers.count()
                else "目前沒有記住的變更。",
                "muted",
                True,
            ),
            (self.waivers, 1),
        )
        storage = QWidget()
        self.delete_btn = btn("移除此專案紀錄", lambda: self.finish("forget"), "danger")
        put(
            col(storage, 12, (2, 10, 2, 0)),
            label("原始資料夾", "section"),
            label(self.p["root"], "muted", True),
            label("記憶資料夾", "section"),
            label(str(db.folder), "muted", True),
            label(
                "SQLite 儲存版本內容、記憶、需求與審查結果，沒有額外加密。移除專案紀錄不會刪除原始專案。",
                "muted",
                True,
            ),
            put(
                row(),
                btn(
                    "開啟資料夾",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(db.folder))),
                ),
                None,
            ),
            None,
            put(row(), label("TraceDesk  " + VERSION, "small"), None, self.delete_btn),
        )
        for w, title in [
            (model, "執行方式"),
            (rules, "手動規範"),
            (sync, "同步設定"),
            (mcp, "MCP 交接"),
            (storage, "資料管理"),
            (exclusions, "排除管理"),
        ]:
            self.tabs.addTab(w, title)
        put(
            col(self, 12, 20),
            label(self.p["label"], "section"),
            self.tabs,
            put(
                row(),
                None,
                btn("取消", self.reject, "plain"),
                btn("儲存設定", self.save, "primary"),
            ),
        )

        self.tabs.currentChanged.connect(self.show_mcp)
        self.load_models()

    def show_mcp(self, index):
        if index != 3 or self.checked_mcp:
            return
        self.checked_mcp = True
        self.change_mcp(None)

    def load_models(self):
        if self.poll_models.isActive():
            return
        self.model_status.setText("正在向 Codex CLI 取得可用模型…")
        self.refresh_models.setEnabled(False)
        mailbox = self.mailbox = queue.SimpleQueue()

        def fetch():
            try:
                client = Codex()
                data = client.models()
                mailbox.put((data, cli_version(client.exe)))
            except Exception as exc:
                mailbox.put(str(exc) if isinstance(exc, Problem) else "讀取模型清單失敗。")

        QThreadPool.globalInstance().start(fetch)
        self.poll_models.start(65)

    def receive_models(self):
        try:
            result = self.mailbox.get_nowait()
        except queue.Empty:
            return
        self.poll_models.stop()
        self.refresh_models.setEnabled(True)
        if isinstance(result, str):
            self.model_status.setText(result + " 已保留目前選項，可重新整理。")
            return
        result, version = result
        self.cli_label = "Codex CLI" + (" " + ".".join(map(str, version)) if version else "")
        selected = self.model.currentData()
        self.model_list = result
        self.model.blockSignals(True)
        self.model.clear()
        default = next((item["title"] for item in result.values() if item["default"]), "CLI 預設")
        self.model.addItem(f"自動（{default}）", "")
        for model, item in result.items():
            self.model.addItem(item["title"], model)
            self.model.setItemData(self.model.count() - 1, model, Qt.ItemDataRole.ToolTipRole)
        if selected and selected not in result:
            self.model.addItem(f"{selected}（未列出）", selected)
        self.model.setCurrentIndex(max(0, self.model.findData(selected)))
        self.model.blockSignals(False)
        self.update_efforts()

    def update_efforts(self):
        model = self.model.currentData()
        item = (
            self.model_list.get(model)
            if model
            else next((m for m in self.model_list.values() if m["default"]), None)
        )
        if self.model_list:
            message = (
                f"{self.cli_label}  ·  {len(self.model_list)} 個模型。自動選項會跟隨 CLI 預設。"
            )
            if model and not item:
                message = "已保留先前模型，但目前清單未列出。可改選自動或其他可用模型。"
            self.model_status.setText(message)
        old = self.effort.currentText()
        options = (item or {}).get("efforts") or list(
            dict.fromkeys(["low", "medium", "high", "xhigh", old])
        )
        self.effort.clear()
        self.effort.addItems(options)
        preferred = (item or {}).get("preferred")
        self.effort.setCurrentText(
            old if old in options else preferred if preferred in options else options[0]
        )

    def change_mcp(self, on):
        if self.connecting:
            return
        self.connecting = True
        self.connect_btn.setEnabled(False)
        self.remove_btn.setEnabled(False)
        self.mcp_status.setText("正在檢查連接…" if on is None else "正在更新 Codex 連接…")

        def finish(message):
            self.connecting = False
            self.mcp_status.setText(str(message))
            self.connect_btn.setEnabled(True)
            self.remove_btn.setEnabled(True)

        def ready(result):
            if result == "legacy":
                finish(
                    "目前為舊版連接。按「連接 Codex」切換到新版，重新連線後即可在待機時更新循跡。"
                )
                return
            enabled = result if on is None else on
            finish(
                "已連接 Codex。開新對話後可說「交給循跡檢查」。"
                if enabled
                else "尚未連接。按「連接 Codex」即可啟用。"
            )
            self.connect_btn.setEnabled(not enabled)
            self.remove_btn.setEnabled(enabled)

        Job(self, lambda _: install(on), ready, finish)

    def reject(self):
        if not self.connecting and not self.saving:
            super().reject()

    def finish(self, action):
        if self.connecting:
            return
        self.action = action
        self.accept()

    def save(self):
        if self.connecting or self.saving:
            return
        rules = self.rules.toPlainText().strip()
        try:
            check_request(rules)
            opts = dict(
                model=self.model.currentData(),
                effort=self.effort.currentText(),
                batch=self.batch.value(),
                timeout=self.timeout.value(),
                rules=rules,
                auto_memory=self.auto_memory.isChecked(),
                remote=self.remote.isChecked(),
                handoff=self.handoff.isChecked(),
            )
            patterns = self.patterns.toPlainText().strip()
            remove = [
                item.data(Qt.ItemDataRole.UserRole)
                for i in range(self.waivers.count())
                if (item := self.waivers.item(i)).checkState() == Qt.CheckState.Checked
            ]
            if patterns != self.p["patterns"]:
                check_request(patterns)
                self.saving = True
                self.setEnabled(False)
                self.setWindowTitle("正在更新排除範圍…")

                def done(_):
                    self.saving = False
                    self.setEnabled(True)
                    self.finish("save")

                def failed(message):
                    self.saving = False
                    self.setEnabled(True)
                    self.setWindowTitle("專案設定  ·  循跡")
                    info(self, message)

                def apply_changes(_):
                    self.db.configure(self.pid, opts, patterns=patterns)
                    if remove:
                        forget_rules(self.db, self.pid, remove)

                Job(self, apply_changes, done, failed)
                return
            self.db.configure(self.pid, opts)
            if remove:
                forget_rules(self.db, self.pid, remove)
        except Exception as exc:
            info(self, exc)
            return
        self.finish("save")


class IntervalDialog(QDialog):
    def __init__(self, parent, root, pending=None):
        super().__init__(parent)
        self.setWindowTitle("審查提交範圍  ·  循跡")
        self.resize(760, 408)
        self.root = root
        self.working = False
        self.interval = []
        self.interval_branch = ""
        self.next_oid = ""
        self.saved = pending
        self.branch, self.first, self.last = Choice(), Choice(), Choice()
        self.picks = (self.first, self.last)
        for pick, title in zip((self.branch, *self.picks), ("分支", "起點", "終點")):
            pick.setEnabled(False)
            pick.setAccessibleName(title)
            pick.setPlaceholderText("請選擇" + title)
            pick.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
        self.status = label("正在讀取分支…", "muted", True)
        self.more = btn("載入更早的提交", self.load_page, "plain")
        self.more.hide()
        self.start = btn("審查提交", self.submit, "primary")
        self.preview_btn = btn("本機盤點", lambda: self.submit(True))
        self.start.setEnabled(False)
        self.preview_btn.setEnabled(False)
        put(
            col(self, 10, 18),
            label("比較同一分支的兩個提交" if not pending else "確認已記錄的提交範圍", "section"),
            label(
                "只比較兩次提交之間的淨差異，不含未提交的修改。遠端分支使用本機已下載的紀錄。"
                if not pending
                else "沿用原來的起點和終點。要選擇其他範圍，請回工作台調整比較基準與審查目標。",
                "muted",
                True,
            ),
            label("分支", "muted"),
            self.branch,
            label("起點（較舊）" if not pending else "起點", "muted"),
            self.first,
            label("終點（較新）" if not pending else "終點", "muted"),
            self.last,
            put(row(), (self.status, 1), self.more),
            None,
            put(row(), None, btn("取消", self.reject, "plain"), self.preview_btn, self.start),
        )
        if pending:
            self.interval_branch = pending.get("branch", "")
            origin = "歷史盤點" if pending.get("custom") else "待核對提交"
            direction = self.interval_branch
            if pending.get("target_branch") and pending["target_branch"] != direction:
                direction += "  →  " + pending["target_branch"]
            self.branch.addItem(origin + "  ·  " + direction)
            for pick, pos, title, key in [
                (self.first, "start", "left", "old"),
                (self.last, "end", "right", "new"),
            ]:
                pick.addItem(pending[pos][:10] + "  ·  " + pending[title], pending[key])
                pick.setCurrentIndex(0)
                pick.setToolTip(pending[pos])
            self.branch.setCurrentIndex(0)
            self.changed()
            return
        for pick in self.picks:
            pick.currentIndexChanged.connect(self.changed)
        self.working = True
        Job(
            self,
            lambda _: (head(root), sorted(branches(root), key=branch_sort_key)),
            self.ready,
            self.fail,
        )

    def ready(self, result):
        (current, oid), names = result
        self.working = False
        if current == "分離 HEAD":
            self.branch.addItem(f"分離 HEAD  ·  {oid[:10]}", current)
        for name in names:
            self.branch.addItem(name if name.startswith(REMOTE) else "本機 · " + name, name)
        if not self.branch.count():
            self.status.setText("此專案尚無可比較的提交。")
            return
        self.branch.setCurrentIndex(max(0, self.branch.findData(current)))
        self.branch.currentIndexChanged.connect(self.change_branch)
        self.change_branch()

    def change_branch(self):
        self.interval_branch = self.branch.currentData()
        self.next_oid = ""
        for pick in self.picks:
            pick.clear()
        self.load_page()

    def load_page(self):
        rev = self.next_oid or (
            "HEAD" if self.interval_branch == "分離 HEAD" else branch_ref(self.interval_branch)
        )
        self.working = True
        self.branch.setEnabled(False)
        self.more.setEnabled(False)
        for pick in self.picks:
            pick.setEnabled(False)
        self.changed()
        Job(self, lambda _: commit_page(self.root, rev), self.loaded, self.fail)

    def loaded(self, page):
        rows, self.next_oid = page
        for pick in self.picks:
            index = pick.currentIndex()
            pick.blockSignals(True)
            for title, oid in rows:
                pick.addItem(title, oid)
                pick.setItemData(pick.count() - 1, title + "\n" + oid, Qt.ItemDataRole.ToolTipRole)
            pick.setCurrentIndex(index)
            pick.blockSignals(False)
        self.finish_loading()

    def fail(self, message):
        self.finish_loading()
        self.status.setText(str(message))

    def finish_loading(self):
        self.working = False
        self.branch.setEnabled(self.branch.count() > 0)
        self.more.setVisible(bool(self.next_oid))
        self.more.setEnabled(True)
        for pick in self.picks:
            pick.setEnabled(pick.count() > 1)
        self.changed()

    def changed(self):
        self.start.setEnabled(False)
        self.preview_btn.setEnabled(False)
        if self.working:
            self.status.setText("正在讀取提交紀錄…")
            return
        if self.saved:
            start, end = self.saved["start"], self.saved["end"]
        else:
            start, end = (pick.currentData() for pick in self.picks)
            for pick in self.picks:
                pick.setToolTip(pick.currentData(Qt.ItemDataRole.ToolTipRole) or "")
            if self.first.count() < 2:
                self.status.setText("此分支的主線不足兩筆提交，請選擇其他分支。")
                return
            if not start or not end:
                self.status.setText(
                    f"已列出 {self.first.count()} 筆主線提交，最新在前。請選擇起點和終點。"
                )
                return
            if self.first.currentIndex() < self.last.currentIndex():
                self.status.setText("起點要比終點早，請交換兩筆提交。")
                return
        if start == end:
            self.status.setText("起點和終點指向同一個提交，請選擇不同版本。")
            return
        self.status.setText(f"比較範圍  {start[:10]} → {end[:10]}    ·    審查提交會使用訂閱")
        self.start.setEnabled(True)
        self.preview_btn.setEnabled(True)

    def submit(self, local=False):
        if self.working or not self.start.isEnabled():
            return
        self.interval = [pick.currentData() for pick in self.picks]
        self.local = local
        self.accept()

    def reject(self):
        if not self.working:
            super().reject()

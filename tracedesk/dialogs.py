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
from .baseline import FIXED, branch_ref, branch_sort_key, branches, default_branch
from .bridge import Codex, cli_version
from .changes import parse_tests
from .display_order import path_key
from .engine import check_request
from .files import Problem, capture, git_root, refs, root_of
from .handoff import install
from .knowledge import batches
from .scope_dialog import ScopeDialog
from .threads import LINK, compose, message_label, thread_id
from .ui_kit import (
    Choice,
    Job,
    Number,
    Tick,
    btn,
    col,
    combo,
    confirm,
    info,
    label,
    line,
    put,
    row,
    view,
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
        self.cmd = QLineEdit(opts["tests"])
        self.cmd.setPlaceholderText("例如 python -m unittest discover -v")
        self.rules = QPlainTextEdit()
        self.rules.setPlainText(opts["rules"])
        self.rules.setPlaceholderText("例：標籤一律經由共用解析器處理，禁止另寫第二套解析邏輯。")
        self.auto_memory = Tick("基準更新時自動用訂閱補齊記憶")
        self.remote = Tick("唯讀查詢 origin 的同名分支")
        self.handoff = Tick("允許此工作區接收 Codex 交接")
        self.handoff_tests = Tick("交接後也允許執行下方指定的測試")
        for key in ("auto_memory", "remote", "handoff", "handoff_tests"):
            getattr(self, key).setChecked(opts[key])
        self.remote.setEnabled(git_root(Path(self.p["root"])))
        self.handoff_tests.setEnabled(self.handoff.isChecked())
        self.handoff.toggled.connect(self.handoff_tests.setEnabled)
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
            ("每次對話或測試逾時", self.timeout),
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
        put(
            col(rules, 10, (2, 10, 2, 0)),
            label("手動規範", "section"),
            label(
                "只有你可以在這裡修改。每次審查都會帶入，並記下修訂歷史。最多 6,000 字，請勿放入金鑰。",
                "muted",
                True,
            ),
            self.rules,
        )
        tests = QWidget()
        put(
            col(tests, 10, (2, 10, 2, 0)),
            label("測試指令（選填）", "section"),
            self.handoff_tests,
            self.cmd,
            label(
                "在只含納入文字檔的暫存副本執行，不會複製相依套件或自動安裝。請使用單一執行檔與參數。",
                "muted",
                True,
            ),
            label(
                "僅限可信任的專案。測試會以目前使用者權限執行，暫存副本並非安全沙盒。測試輸出可能提供給爭議複核。",
                "muted",
                True,
            ),
            line(),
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
                "Codex 只負責送出工作區路徑。循跡收到後會獨立開啟，使用 ChatGPT 訂閱檢查當下的快照。",
                "muted",
                True,
            ),
            self.handoff,
            label(
                "取用交接前最多 8 則使用者文字。原對話只會收到收件編號，審查與結案結果請在循跡查看。",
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
            (tests, "測試與同步"),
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
        cmd = self.cmd.text().strip()
        old = self.p["settings"]
        try:
            check_request(rules)
            check_request(cmd)
            if cmd:
                parse_tests(cmd)
            if self.handoff_tests.isChecked() and not cmd:
                raise Problem("請先填入交接時要執行的測試指令。")
            if cmd and (
                cmd != old["tests"] or (self.handoff_tests.isChecked() and not old["handoff_tests"])
            ):
                if not confirm(
                    self,
                    "允許執行專案測試？",
                    "測試程式能以你的帳號權限執行。請確認信任專案內容與這項指令。\n\n" + cmd,
                    "允許測試",
                ):
                    return
            opts = dict(
                model=self.model.currentData(),
                effort=self.effort.currentText(),
                batch=self.batch.value(),
                timeout=self.timeout.value(),
                rules=rules,
                tests=cmd,
                auto_memory=self.auto_memory.isChecked(),
                remote=self.remote.isChecked(),
                handoff=self.handoff.isChecked(),
                handoff_tests=self.handoff_tests.isChecked(),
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


class ImportDialog(QDialog):
    def __init__(self, parent, link=""):
        super().__init__(parent)
        self.setWindowTitle("從 Codex 讀取需求  ·  循跡")
        self.resize(680, min(595, self.screen().availableGeometry().height() - 48))
        self.working = False
        self.data = None
        self.link = QLineEdit(link)
        self.link.setPlaceholderText(LINK + "…")
        self.load_btn = btn("讀取對話", self.load)
        self.ok = btn("帶入需求", self.save, "primary")
        self.ok.setEnabled(False)
        self.list = QListWidget()
        self.list.setAccessibleName("使用者訊息")
        self.detail = view()
        self.detail.setMinimumHeight(90)
        self.status = label("在 Codex 使用 Ctrl + Alt + L 複製對話連結。", "muted", True)
        put(
            col(self, 10, 18),
            label("選擇要核對的需求", "section"),
            label(
                "讀取本機對話的使用者文字，最新訊息在上方。帶入後可編輯，開始審查才會送出。",
                "muted",
                True,
            ),
            put(row(), (self.link, 1), self.load_btn),
            self.status,
            (self.list, 3),
            (self.detail, 2),
            put(row(), None, btn("取消", self.reject, "plain"), self.ok),
        )
        self.link.textChanged.connect(self.clear)
        self.link.returnPressed.connect(self.load)
        self.list.currentRowChanged.connect(self.preview)
        if link:
            QTimer.singleShot(0, self.load)

    def clear(self, *_):
        self.data = None
        self.list.clear()
        self.detail.clear()
        self.ok.setEnabled(False)

    def preview(self, index):
        if self.data and index >= 0:
            self.detail.setPlainText(self.data["messages"][index]["text"])

    def load(self):
        if self.working:
            return
        self.clear()
        try:
            tid = thread_id(self.link.text())
        except Problem as exc:
            self.status.setText(str(exc))
            return
        self.working = True
        self.link.setEnabled(False)
        self.load_btn.setEnabled(False)
        self.status.setText("正在讀取原始使用者訊息…")

        def finish(message):
            self.link.setEnabled(True)
            self.load_btn.setEnabled(True)
            self.working = False
            self.status.setText(message)

        def ready(data):
            self.data = data
            picked = set(compose(data)[1]["ids"])
            for item in data["messages"]:
                line = " ".join(item["text"].split())
                row = QListWidgetItem(message_label(item) + "     " + line[:110])
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(
                    Qt.CheckState.Checked if item["id"] in picked else Qt.CheckState.Unchecked
                )
                self.list.addItem(row)
            self.list.setCurrentRow(0)
            self.ok.setEnabled(True)
            finish(
                f"讀取 {self.list.count()} 則，已預選最近 {len(picked)} 則。"
                + ("部分訊息因長度、敏感內容或只有附件已略過。" if data["omitted"] else "")
            )

        Job(self, lambda _: Codex().messages(tid), ready, finish)

    def save(self):
        selected = {
            m["id"]
            for index, m in enumerate(self.data["messages"])
            if self.list.item(index).checkState() == Qt.CheckState.Checked
        }
        try:
            self.request, self.metadata = compose(self.data, selected)
        except Problem as exc:
            self.status.setText(str(exc))
            return
        self.accept()

    def reject(self):
        if not self.working:
            super().reject()


class IntervalDialog(QDialog):
    def __init__(self, parent, root, pending=None):
        super().__init__(parent)
        self.setWindowTitle("審查提交範圍  ·  循跡")
        self.resize(640, 320)
        self.working = True
        self.first, self.last = Choice(), Choice()
        for pick, title in [(self.first, "起點"), (self.last, "終點")]:
            pick.setEditable(True)
            pick.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            pick.setAccessibleName(title)
            pick.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
        self.status = label("讀取版本清單…", "muted", True)
        self.start = btn("審查提交", self.submit, "primary")
        self.preview_btn = btn("本機盤點", lambda: self.submit(True))
        self.start.setEnabled(False)
        self.preview_btn.setEnabled(False)
        put(
            col(self, 10, 18),
            label("比較兩個提交", "section"),
            label(
                "只讀兩個提交之間的淨差異，未提交的修改不會納入。也可以輸入標籤、分支或提交編號。",
                "muted",
                True,
            ),
            label("起點", "muted"),
            self.first,
            label("終點", "muted"),
            self.last,
            self.status,
            None,
            put(row(), None, btn("取消", self.reject, "plain"), self.preview_btn, self.start),
        )

        def ready(options):
            self.working = False
            for pick in (self.first, self.last):
                if pending:
                    pick.addItem(pending["left"], pending["old"])
                    pick.addItem(pending["right"], pending["new"])
                for title, value in options:
                    pick.addItem(title, value)
                    pick.setItemData(pick.count() - 1, value, Qt.ItemDataRole.ToolTipRole)
            if pending:
                self.last.setCurrentIndex(1)
            else:
                commits = [i for i, (name, _) in enumerate(options) if name.startswith("提交")]
                if len(commits) > 1:
                    self.first.setCurrentIndex(commits[1])
            self.start.setEnabled(bool(options or pending))
            self.preview_btn.setEnabled(bool(options or pending))
            self.status.setText(
                "已選取分支同步後尚未核對的範圍。"
                if pending and not pending.get("custom")
                else "不會改變工作區的基準分支。"
            )

        def fail(msg):
            self.working = False
            self.status.setText(msg)

        Job(self, lambda _: refs(root), ready, fail)

    def submit(self, local=False):
        self.interval = []
        for pick in (self.first, self.last):
            text = pick.currentText().strip()
            if not text:
                self.status.setText("請填寫兩端的版本。")
                return
            self.interval.append(
                pick.currentData()
                if pick.currentIndex() >= 0 and text == pick.itemText(pick.currentIndex())
                else text
            )
        if self.interval[0] == self.interval[1]:
            self.status.setText("請選擇不同的版本。")
            return
        self.local = local
        self.accept()

    def reject(self):
        if not self.working:
            super().reject()

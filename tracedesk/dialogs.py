from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QPlainTextEdit,
    QTabWidget,
    QWidget,
)

from . import VERSION
from .changes import parse_tests
from .engine import check_request
from .files import Problem, capture, git_root, refs, resolve_ref, root_of
from .knowledge import batches, overview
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
        self.other = QLineEdit()
        self.other.setPlaceholderText("輸入 Commit SHA、分支或 Tag")
        self.other.hide()
        self.name = QLineEdit()
        self.name.setMaxLength(70)
        self.patterns = QPlainTextEdit()
        self.patterns.setFixedHeight(65)
        self.patterns.setPlaceholderText("每行一個規則，例如 docs/private 或 *.csv")
        self.learn = Tick("加入後使用 ChatGPT 訂閱建立 AI 記憶")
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
            label("信任基準", "muted"),
            self.ref,
            self.other,
            label("額外排除項目", "muted"),
            self.patterns,
        )
        put(
            box,
            label("選擇起始版本", "headline"),
            label("基準會固定保存。讀取 Git 版本不會切換分支或改動原始檔。", "muted", True),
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
        self.other.textChanged.connect(self.reset)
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
        self.other.setVisible(self.ref.currentData() == "::other")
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

        def ready(versions):
            for title, ref in versions:
                self.ref.addItem(title, ref)
            self.ref.addItem("目前工作目錄快照（含未提交的修改）", "")
            if git_root(root):
                self.ref.addItem("手動輸入版本…", "::other")
            self.busy(False)
            self.reset()
            if not git_root(root):
                self.hint.setText("一般資料夾不會套用 .gitignore，請仔細核對清單。")

        Job(self, lambda _: refs(root), ready, self.fail)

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

            def saved(pid):
                self.busy(False)
                self.pid = pid
                self.accept()

            Job(
                self,
                lambda _: self.db.add(self.root, label_text, self.ref_name, patterns, self.snap),
                saved,
                self.fail,
            )
            return
        ref = self.ref.currentData()
        if ref is None:
            self.load(self.path.text())
            return
        if ref == "::other":
            ref = self.other.text().strip()
            if not ref:
                self.fail("請輸入基準版本。")
                return
        self.ref_name = ref.removeprefix("refs/tags/").removeprefix("refs/heads/") or "工作目錄"
        self.busy(True)
        self.hint.setText("正在掃描專案，尚未傳送內容…")

        def done(s):
            if not s.files:
                self.fail("沒有可分析的文字檔，請調整範圍。")
                return
            self.snap = s
            self.busy(False)
            self.hint.setText(
                f"納入 {len(s.files):,} 個文字檔  ·  {s.size / 1048576:.2f} MiB  ·  排除 {len(s.skipped):,} 個項目\n固定版本  {(s.rev or s.signature())[:12]}  ·  AI 分析共 {sum(1 for _ in batches(s))} 批"
            )
            self.cont.setText("加入專案")

        Job(self, lambda _: capture(self.root, ref, patterns), done, self.fail)

    def filelist(self):
        d = QDialog(self)
        d.setWindowTitle("本次掃描範圍")
        d.resize(620, 520)
        tabs = QTabWidget()
        tabs.addTab(
            view(overview(self.snap) + "\n\n" + "\n".join(sorted(self.snap.files)), True), "納入"
        )
        tabs.addTab(
            view("\n".join(f"{v}   {k}" for k, v in self.snap.skipped.items()) or "無", True),
            "排除",
        )
        put(col(d, 10, 16), tabs, put(row(), None, btn("關閉", d.accept)))
        d.exec()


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
        self.model = QLineEdit(opts["model"])
        self.model.setPlaceholderText("留空使用 Codex CLI 預設模型")
        self.effort = combo(["low", "medium", "high", "xhigh"])
        self.effort.setCurrentText(opts["effort"])
        self.fixes = spin(opts["fixes"], 0, 3)
        self.batch = spin(opts["batch"], 1, 100)
        self.timeout = spin(opts["timeout"], 60, 3600)
        self.timeout.setSuffix(" 秒")
        self.cmd = QLineEdit(opts["tests"])
        self.cmd.setPlaceholderText("例如 python -m unittest discover -v")
        self.rules = QPlainTextEdit()
        self.rules.setPlainText(opts["rules"])
        self.rules.setPlaceholderText("例：標籤一律經由共用解析器處理，禁止另寫第二套解析邏輯。")
        self.watch = Tick("工具開啟時，偵測此專案的新提交並自動審查")
        self.watch.setChecked(opts["watch"])
        self.watch.setEnabled(git_root(Path(self.p["root"])))
        self.auto = Tick("有填需求、兩項審查與指定測試都通過時，自動驗收唯讀審查")
        self.auto.setChecked(opts["autoaccept"])
        model = QWidget()
        form = QFormLayout()
        form.setSpacing(11)
        for title, w in [
            ("模型名稱", self.model),
            ("推理強度", self.effort),
            ("實作後修正次數上限", self.fixes),
            ("每階段批次上限", self.batch),
            ("每次對話或測試逾時", self.timeout),
        ]:
            form.addRow(title, w)
        put(
            col(model, 14, (2, 10, 2, 0)),
            label("ChatGPT 訂閱  ·  Codex CLI", "section"),
            label(
                "每一批與每一輪各使用全新對話。批次越多，消耗的訂閱用量越高。留空模型名稱時使用 CLI 預設值。",
                "muted",
                True,
            ),
            form,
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
                "只有你可以在這裡修改。每次實作與審查都會帶入，並記下修訂歷史。最多 6,000 字，請勿放入金鑰。",
                "muted",
                True,
            ),
            self.rules,
        )
        tests = QWidget()
        put(
            col(tests, 10, (2, 10, 2, 0)),
            label("測試指令（選填）", "section"),
            self.cmd,
            label(
                "在只含納入文字檔的暫存副本執行，不會複製相依套件或自動安裝。請使用單一執行檔與參數。",
                "muted",
                True,
            ),
            label(
                "僅限可信任的專案。測試會以目前使用者權限執行，暫存副本並非安全沙盒。失敗輸出可能提供給修正對話。",
                "muted",
                True,
            ),
            line(),
            self.watch,
            label(
                "每 20 秒確認目前專案的 HEAD。僅在工作目錄與提交的納入內容相符時啟動，會使用訂閱。切換專案或離開程式即停止。",
                "muted",
                True,
            ),
            self.auto,
            label("自動驗收只更新本機記憶。任何候選檔案都需你按下套用。", "muted", True),
            None,
        )
        storage = QWidget()
        self.reset_btn = btn("建立另一個基準", lambda: self.finish("baseline"))
        self.delete_btn = btn("移除此專案紀錄", lambda: self.finish("forget"), "danger")
        put(
            col(storage, 12, (2, 10, 2, 0)),
            label("原始資料夾", "section"),
            label(self.p["root"], "muted", True),
            label("記憶資料夾", "section"),
            label(str(db.folder), "muted", True),
            label(
                "SQLite 儲存版本內容、記憶、需求與審查結果，沒有額外加密。移除專案紀錄不會刪除原始專案或套用備份。",
                "muted",
                True,
            ),
            put(
                row(),
                btn(
                    "開啟資料夾",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(db.folder))),
                ),
                self.reset_btn,
                None,
            ),
            None,
            put(row(), label("TraceDesk  " + VERSION, "small"), None, self.delete_btn),
        )
        for w, title in [
            (model, "執行方式"),
            (rules, "手動規範"),
            (tests, "測試與觸發"),
            (storage, "資料管理"),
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

    def finish(self, action):
        self.action = action
        self.accept()

    def save(self):
        rules = self.rules.toPlainText().strip()
        cmd = self.cmd.text().strip()
        old = self.p["settings"]
        try:
            check_request(rules)
            check_request(cmd)
            if cmd:
                parse_tests(cmd)
            if self.auto.isChecked() and not cmd:
                raise Problem("自動驗收須先設定測試。")
            if cmd and cmd != old["tests"]:
                if not confirm(
                    self,
                    "允許執行專案測試？",
                    "測試程式能以你的帳號權限執行。請確認信任專案內容與這項指令。\n\n" + cmd,
                    "允許測試",
                ):
                    return
            watch = self.watch.isChecked()
            if (
                watch
                and not old["watch"]
                and not confirm(
                    self,
                    "啟用提交審查？",
                    "偵測到新的 Git 提交後，會使用 ChatGPT 訂閱審查，並執行已指定的測試。",
                    "啟用",
                )
            ):
                return
            oid = (
                resolve_ref(Path(self.p["root"]), "HEAD")
                if watch and not old["watch"]
                else old["watch_oid"]
            )
            self.db.configure(
                self.pid,
                dict(
                    model=self.model.text().strip(),
                    effort=self.effort.currentText(),
                    fixes=self.fixes.value(),
                    batch=self.batch.value(),
                    timeout=self.timeout.value(),
                    rules=rules,
                    tests=cmd,
                    watch=watch,
                    watch_oid=oid,
                    autoaccept=self.auto.isChecked(),
                ),
            )
        except Exception as exc:
            info(self, exc)
            return
        self.finish("save")

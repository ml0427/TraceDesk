"""One branch update notice on the dashboard, version selection on the memory page."""

from pathlib import Path

from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget

from .comparison import CommitChoice
from .engine import LEARN, relevant_settings
from .files import commit_page
from .ui_kit import BLUE, GOLD, MINT, Job, btn, col, combo, confirm, info, label, put, row


class MemoryNotice(QFrame):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setObjectName("memoryNotice")
        self.heading = label("", "section")
        self.detail = label("", "muted")
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.action = btn("", self.activate, "primary")
        self.rid = None
        put(
            row(self, 12, (16, 9, 14, 9)), put(col(None, 2), self.heading, self.detail), self.action
        )
        self.layout().setStretch(0, 1)
        self.hide()

    def display(self, title, detail, caption="", rid=None, color=MINT):
        self.rid = rid
        self.heading.setText(title)
        self.detail.setText(detail)
        self.detail.setToolTip(detail)
        self.action.setText(caption)
        self.action.setVisible(bool(caption))
        self.setStyleSheet(
            f"QFrame#memoryNotice {{background:#151f20;border:1px solid #304541;"
            f"border-left:3px solid {color};border-radius:8px;}}"
        )
        self.show()
        self.owner.dash.result.setVisible(
            not self.owner.busy and (not rid or rid != self.owner.rid)
        )

    def clear(self):
        self.hide()
        self.owner.dash.result.setVisible(not self.owner.busy)

    def activate(self):
        if self.owner.busy or self.owner.watching:
            return
        if self.rid:
            self.owner.result(self.rid)
        else:
            self.owner.navigate(1)

    def review(self, project, branch, run):
        state = run["state"]
        rid = run["id"]
        if run["policy"] and run["policy"] != relevant_settings(project["settings"]):
            self.display("設定已變更，請重新審查", "目前記憶維持原版本。", "查看紀錄", rid, GOLD)
        elif state == "待結案":
            old = self.owner.db.manifest(branch["memory"])["files"]
            new = self.owner.db.manifest(branch["tip"])["files"]
            keep = sum(old.get(n) == h for n, h in new.items())
            changed = len(new) - keep
            removed = len(old.keys() - new.keys())
            text = f"確認後更新索引內 {changed} 個檔案的記憶"
            if removed:
                text += f"，移除 {removed} 個已刪檔案的記憶"
            self.display("審查通過，等你確認", text + f"，其餘 {keep} 個沿用。", "查看結果", rid)
        elif state == "無差異":
            self.display("索引內沒有文字差異", "確認後沿用原有記憶。", "查看結果", rid)
        elif state in ("需處理", "待確認"):
            self.display(
                "有待處理的問題，記憶暫不更新", "請先核對審查意見與原文。", "查看問題", rid, GOLD
            )
        else:
            self.display(
                f"提交審查 · {state}", "保留原有記憶，可從任務紀錄查看詳情。", "查看紀錄", rid, GOLD
            )

    def running(self, branch):
        self.display(
            "正在審查新提交", f"核對 {branch} 的累積差異，確認結案後才會更新記憶。", color=BLUE
        )


class MemoryOptions(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.key = None
        self.current = label("", "mint")
        self.mode = combo(["自動審查，確認後更新", "手動選擇版本"])
        self.mode.setAccessibleName("記憶更新方式")
        self.mode.setToolTip("自動模式會使用 ChatGPT 訂閱審查新提交。確認結案後才補齊記憶。")
        self.mode.activated.connect(self.change)
        self.pick = CommitChoice("建立記憶的提交")
        self.build = btn("建立記憶", self.choose, "primary")
        put(
            row(self),
            self.current,
            label("更新方式", "muted"),
            self.mode,
            (self.pick, 1),
            self.build,
        )
        self.layout().addStretch()
        self.hide()

    def change(self, index):
        w = self.owner
        if w.busy or w.watching or not w.pid:
            w.memory.load()
            return
        w.db.configure(w.pid, {"auto_memory": index == 0})
        w.footer()
        w.memory.load()
        w.schedule_memory()

    def load(self, project, memory):
        w = self.owner
        tracked = w.db.branch(project["id"], project["ref"])
        self.setVisible(bool(tracked))
        if not tracked:
            self.key = None
            return
        oid = w.db.manifest(memory)["rev"]
        self.current.setText("目前記憶  " + (oid[:9] if w.db.done(memory) else "尚未建立"))
        self.current.setToolTip(project["ref"] + "  ·  " + oid)
        manual = not project["settings"]["auto_memory"]
        self.mode.setCurrentIndex(int(manual))
        self.pick.setVisible(manual)
        self.build.setVisible(manual)
        self.layout().setStretch(5, 0 if manual else 1)
        self.setEnabled(not w.busy and not w.watching)
        key = (project["id"], project["ref"], project["current"])
        if not manual or key == self.key:
            return
        self.key = key
        root = Path(project["root"])
        tip = w.db.manifest(project["current"])["rev"]
        self.pick.status("正在讀取提交紀錄…")
        self.build.setEnabled(False)

        def loaded(page):
            if self.key == key:
                self.pick.fill(root, page, tip)
                self.build.setEnabled(True)

        def failed(message):
            if self.key == key:
                self.key = None
                self.pick.status("讀取失敗，請重新整理")
                self.pick.setToolTip(message)

        Job(self, lambda _: commit_page(root, tip), loaded, failed)

    def choose(self):
        w = self.owner
        oid = self.pick.currentData()
        if w.busy or w.watching or not oid or self.pick.loading or not w.pid:
            return
        p = w.db.project(w.pid)
        if self.key != (w.pid, p["ref"], p["current"]) or p["settings"]["auto_memory"]:
            info(self, "專案或分支已變更，請重新選擇版本。")
            return
        if confirm(
            self,
            "建立指定版本的記憶？",
            f"{p['ref']}  ·  {oid[:10]}\n\n使用訂閱分析核准索引內尚未讀過的區段，沿用未變動的記憶。"
            "不切換 Git 分支，也不會將提交標為審查通過。",
            "建立記憶",
        ):
            w.begin(LEARN, "", initial={"memory_choice": {"branch": p["ref"], "oid": oid}})

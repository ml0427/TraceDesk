"""One branch update notice on the dashboard, baseline coverage on the memory page."""

from pathlib import Path

from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget

from .comparison import CommitChoice
from .disputes import ITEMS_DONE
from .engine import LEARN, relevant_settings
from .files import commit_page
from .ui_kit import BLUE, GOLD, MINT, Job, btn, col, confirm, info, label, put, row


class MemoryNotice(QFrame):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setObjectName("memoryNotice")
        self.heading = label("", "section")
        self.detail = label("", "muted")
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.action = btn("", self.activate, "primary")
        self.later = btn("暫不審查", self.defer, "plain")
        self.deferred = set()
        self.dismiss_key = None
        self.offer_key = None
        self.rid = None
        put(
            row(self, 12, (16, 9, 14, 9)),
            put(col(None, 2), self.heading, self.detail),
            self.later,
            self.action,
        )
        self.layout().setStretch(0, 1)
        self.hide()

    def display(self, title, detail, caption="", rid=None, color=MINT, *, offer=None):
        key = offer if offer is not None else (rid, title, detail)
        if key in self.deferred:
            self.clear()
            return
        self.dismiss_key = key if caption else None
        self.offer_key = offer
        self.later.setVisible(bool(caption))
        self.later.setText("暫不審查" if offer is not None else "先收起")
        self.later.setToolTip("保留目前記憶與任務紀錄，顯示需求輸入區。")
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
        self.owner.dash.composer.hide()
        self.show()
        self.owner.dash.result.setVisible(
            not self.owner.busy and (not rid or rid != self.owner.rid)
        )

    def clear(self):
        self.offer_key = self.dismiss_key = self.rid = None
        self.hide()
        self.owner.dash.composer.show()
        self.owner.dash.result.setVisible(not self.owner.busy)

    def reset(self):
        self.deferred.clear()
        self.clear()

    def defer(self):
        if self.dismiss_key is not None:
            self.deferred.add(self.dismiss_key)
            self.clear()

    def activate(self):
        if self.owner.busy or self.owner.watching or not self.isVisible():
            return
        if self.offer_key is not None:
            self.owner.start_pending_memory(approved=self.offer_key)
        elif self.rid:
            self.owner.result(self.rid)
        else:
            self.owner.navigate(1)

    def review(self, project, branch, run):
        state = run["state"]
        rid = run["id"]
        if state == ITEMS_DONE:
            self.display(
                "逐項複核完成，等你確認結案", "結案會保留原有記憶與待核對提交。", "查看結果", rid
            )
        elif run["policy"] and run["policy"] != relevant_settings(project["settings"]):
            self.display("設定已變更，請重新審查", "目前記憶維持原版本。", "查看紀錄", rid, GOLD)
        elif state in ("待結案", "無差異") and not self.owner.db.can_update_memory(project, branch):
            title = "審查通過，等你確認" if state == "待結案" else "索引內沒有文字差異"
            self.display(title, "確認後只記錄核對結果，不會建立或更新記憶。", "查看結果", rid)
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
            self.display("有待處理的問題", "請先核對審查意見與原文。", "查看問題", rid, GOLD)
        else:
            self.display(
                f"提交審查 · {state}", "保留原有記憶，可從任務紀錄查看詳情。", "查看紀錄", rid, GOLD
            )

    def running(self, branch):
        self.display(
            "正在審查新提交", f"核對 {branch} 的累積差異，審查完成後由你確認結案。", color=BLUE
        )


class MemoryOptions(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.key = None
        self.current = label("", "mint")
        self.review = btn("核對提交", owner.pending_review, "link")
        self.pick = CommitChoice("建立記憶的提交")
        self.pick.selected.connect(self.update_button)
        self.build = btn("建立記憶", self.choose, "primary")
        self.settings = btn("同步設定", lambda: owner.settings(2), "link")
        put(
            row(self),
            self.current,
            (self.pick, 1),
            self.review,
            self.build,
            self.settings,
        )
        self.hide()

    def update_button(self):
        if self.partial and self.pick.currentData() == self.partial:
            self.build.setText("補齊記憶")
        else:
            self.build.setText("更新記憶" if self.ready else "建立記憶")

    def load(self, project, state):
        w = self.owner
        ref = project["ref"]
        tracked = w.db.branch(project["id"], ref)
        self.setVisible(bool(tracked))
        if not tracked:
            self.key = None
            return
        self.review.setVisible(tracked["anchor"] != tracked["tip"] and w.has_pending_commits)
        memory = state.source
        oid = w.db.manifest(memory)["rev"]
        self.ready = bool(tracked["memory_ready"])
        self.partial = (
            oid
            if w.db.done(memory)
            and (not self.ready or (state.pending and memory == project["current"]))
            else None
        )
        status = (
            "記憶 " + oid[:9] if self.ready else "記憶尚未完成" if self.partial else "尚未建立記憶"
        )
        self.current.setText(f"{ref[:18]}  ·  {status}")
        self.current.setToolTip(
            f"追蹤分支  {ref}  ·  {state.pending} 個基準檔案待分析。可到「同步設定」變更追蹤分支。"
        )
        self.update_button()
        self.setEnabled(not w.busy and not w.watching and w.baseline is not None)
        key = (project["id"], project["ref"], project["current"])
        if key == self.key:
            return
        self.key = key
        root = Path(project["root"])
        tip = w.db.manifest(project["current"])["rev"]
        self.pick.status("正在讀取提交紀錄…")
        self.build.setEnabled(False)

        def loaded(page):
            if self.key == key:
                self.pick.fill(root, page, tip)
                self.update_button()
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
        if self.key != (w.pid, p["ref"], p["current"]):
            info(self, "專案或分支已變更，請重新選擇版本。")
            return
        if confirm(
            self,
            f"要{self.build.text()}嗎？",
            f"{p['ref']}  ·  {oid[:10]}\n\n使用訂閱分析核准索引內尚未讀過的區段，沿用未變動的記憶。"
            "不切換 Git 分支，也不會將提交標為審查通過。",
            self.build.text(),
        ):
            w.begin(LEARN, "", initial={"memory_choice": {"branch": p["ref"], "oid": oid}})

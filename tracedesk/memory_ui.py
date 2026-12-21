"""One branch update notice on the dashboard, baseline coverage on the memory page."""

from PySide6.QtWidgets import QFrame, QSizePolicy, QWidget

from .disputes import ITEMS_DONE
from .engine import LEARN, relevant_settings
from .ui_kit import BLUE, GOLD, MINT, btn, col, combo, confirm, info, label, put, row


class MemoryNotice(QFrame):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setObjectName("memoryNotice")
        self.heading = label("", "section")
        self.detail = label("", "muted")
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.action = btn("", self.activate, "primary")
        self.later = btn("暫不更新", self.defer, "plain")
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
        self.later.setText("暫不更新" if offer is not None else "先收起")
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

    def offer_memory(self, key, *, initial):
        self.display(
            "要建立專案記憶嗎？" if initial else "要更新專案記憶嗎？",
            "使用 ChatGPT 訂閱分析索引內尚未讀取的內容。",
            "建立記憶" if initial else "更新記憶",
            offer=key,
        )

    def review(self, project, branch, run):
        state = run["state"]
        rid = run["id"]
        if state == ITEMS_DONE:
            self.display(
                "逐項複核完成，等你確認結案", "結案會保留原有記憶與待核對提交。", "查看結果", rid
            )
        elif run["policy"] and run["policy"] != relevant_settings(project["settings"]):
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
    """One project baseline, regardless of the workbench endpoints."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.key = None
        self.current = label("", "mint", True)
        self.status = label("", "muted")
        self.mode = combo(["更新前先詢問", "手動更新"])
        self.mode.setAccessibleName("記憶更新方式")
        self.mode.setToolTip("新提交可先詢問是否審查，也可以在這裡手動更新記憶。")
        self.mode.activated.connect(self.change)
        self.build = btn("更新記憶", self.choose, "primary")
        self.review = btn("核對提交", owner.pending_review, "link")
        put(row(self), (self.current, 1), self.status, self.mode, self.review, self.build)

    def change(self, index):
        w = self.owner
        if w.busy or w.watching or not w.pid:
            w.memory.load()
            return
        w.db.configure(w.pid, {"auto_memory": index == 0})
        w.footer()
        w.memory.load()
        w.schedule_memory()

    def load(self, project, state):
        w = self.owner
        ref = project["ref"]
        tracked = w.db.branch(project["id"], ref)
        vid = project["current"]
        self.key = (project["id"], ref, vid)
        oid = w.db.manifest(vid)["rev"]
        self.current.setText(f"專案基準  {ref}  ·  {oid[:9]}" if oid else "專案基準  ·  本機快照")
        self.current.setToolTip(
            f"{ref}  {oid}\n工作台的比較不會改變專案記憶。可在「設定 → 同步設定」更改追蹤分支。"
            if oid
            else "一般資料夾以加入時的快照為基準。"
        )
        self.status.setText(
            f"{state.pending} 個檔案待分析"
            if state.pending
            else "已分析完畢"
            if state.total
            else "尚無可分析的檔案"
        )
        self.status.setToolTip("只沿用檔案路徑與內容都符合專案基準的記憶。")
        manual = bool(tracked and not project["settings"]["auto_memory"])
        self.mode.setVisible(bool(tracked))
        self.mode.setCurrentIndex(int(manual))
        self.review.setVisible(bool(tracked and tracked["anchor"] != tracked["tip"]))
        self.build.setVisible(manual)
        self.build.setEnabled(bool(state.pending or (state.total and state.source != vid)))
        self.setEnabled(not w.busy and not w.watching)

    def choose(self):
        w = self.owner
        if w.busy or w.watching or not w.pid:
            return
        p = w.db.project(w.pid)
        if self.key != (w.pid, p["ref"], p["current"]) or p["settings"]["auto_memory"]:
            info(self, "專案基準已變更，請重新整理後再試。")
            return
        oid = w.db.manifest(p["current"])["rev"]
        if oid and confirm(
            self,
            "更新專案記憶？",
            f"{p['ref']}  ·  {oid[:10]}\n\n使用訂閱分析檔案索引內尚未讀過的區段，沿用未變動的記憶。"
            "此操作不會將提交標為審查通過。",
            "更新記憶",
        ):
            w.begin(LEARN, "", initial={"memory_choice": {"branch": p["ref"], "oid": oid}})

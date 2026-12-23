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

from .activity import compact
from .activity_history import ActivityHistory
from .activity_view import ShortLine
from .baseline import candidates
from .brief import business_report, selected_comparison, summarize_legacy
from .display_order import excluded_text, path_key
from .dispute_ui import (
    BatchReviewDialog,
    FindingDetail,
    ReviewProgress,
    ReviewTargets,
    caption,
    location,
)
from .disputes import (
    ACTION_STATES,
    CONFIRM,
    DISMISS,
    FIX,
    ITEMS_DONE,
    RECHECK,
    REMEMBER,
    RISK,
    SKIP,
    WAITING,
    can_close_items,
    describe,
    display_state,
    item_level,
    item_numbers,
    matches,
    review_complete,
    unresolved,
)
from .engine import LEARN, LOCAL, MODES, REVIEW_ONLY, check_request
from .files import Problem, reason, toggle_exclusion
from .index_dialog import IndexDialog
from .knowledge import delta_text, index_details, overview
from .memory_state import memory_state
from .memory_tree import KINDS, SORTS, MemoryEntry, MemoryTree, ordered
from .memory_ui import MemoryOptions
from .reports import report
from .rule_editor import RuleEditor
from .rule_library import RuleLibrary
from .scope_report import GROUPS, ScopeReport, recorded_scope
from .store import needs_manual_import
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
    state = display_state(state)
    if state in ("需處理", "失敗", "中斷", "已停止"):
        return RED
    if state in ("待確認", "待套用", "待驗收", "執行中", "待結案", "排隊中", "已過期", "已略過"):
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
    def __init__(self, dialog, rd, result, *, run=None):
        super().__init__()
        self.dialog = dialog
        self.options = unresolved(rd)
        self.numbers = item_numbers(rd)
        self.rulings = result.get("rulings", [])
        scope = result.get("scope", {})
        self.scope = scope
        self.workspace = scope.get("kind") == "workspace"
        self.git_workspace = self.workspace and bool(scope.get("base") and scope.get("tip"))
        self.confirm_requirement = btn(CONFIRM, lambda: self.send(CONFIRM))
        self.remember = btn(REMEMBER, lambda: self.send(REMEMBER))
        self.remember.setToolTip(
            "之後僅在相同檔案仍是同一份本機未暫存修改時，自動略過該檔案的 AI 審查。"
        )
        self.queued = [result["pending"], *result["fix_queue"]] if result.get("fix_queue") else []
        self.review_retry = result.get("pending", {}).get("action") in (FIX, RECHECK)
        self.drafts = {item["key"]: item["note"] for item in self.queued}
        self.current = None
        self.pick = combo([])
        self.pick.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.pick.setMinimumContentsLength(12)
        self.pick.setAccessibleName("選擇審查意見")
        for idx, (key, (check, f)) in enumerate(self.options.items(), 1):
            self.pick.addItem(caption(self.numbers[key], check, f), key)
            self.pick.setItemData(idx - 1, location(check, f), Qt.ItemDataRole.ToolTipRole)
        self.detail = FindingDetail()
        self.expand = btn("展開技術依據與歷次裁決", style="link")
        self.expand.setCheckable(True)
        self.expand.toggled.connect(self.toggle_detail)
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("複核說明或裁決理由")
        self.note.setPlaceholderText(
            "複核可留空，循跡會自行查找相關程式。人工裁決請填理由，略過可留空。請勿包含密鑰。"
        )
        self.note.setMaximumHeight(98)
        self.note.setMinimumHeight(65)
        self.pick.currentIndexChanged.connect(self.select)
        self.select()
        selection = put(row(), (self.pick, 1))
        self.batch_keys = set()
        self.batch = None
        if scope.get("kind") in ("workspace", "range") and len(self.options) > 1:
            self.batch = btn(
                "多項複核／全選",
                self.choose_batch,
                tip="使用下方選定的複核版本。勾選多項或全部問題後，再決定是否開始。",
            )
            put(selection, self.batch)
        self.controls = QWidget()
        self.status = ShortLine()
        self.status.hide()
        put(
            col(self, 7, (2, 10, 2, 0)),
            selection,
            (self.detail, 3),
            self.status,
            self.controls,
        )
        layout = put(
            col(self.controls, 7),
            put(
                row(),
                label("本項說明", "section"),
                None,
                self.expand,
                btn("複製意見", self.copy_finding, "link"),
            ),
            (self.note, 1),
        )
        self.targets = None
        if run is not None:
            self.targets = ReviewTargets(dialog.db, run)
            self.targets.chosen.connect(self.start_review)
            put(layout, self.targets)
        put(
            layout,
            put(
                row(),
                label("人工處理", "muted"),
                self.confirm_requirement,
                btn(SKIP, lambda: self.send(SKIP)),
                self.remember,
                btn(RISK, lambda: self.send(RISK), "danger"),
                btn(DISMISS, lambda: self.send(DISMISS)),
                None,
            ),
        )

    def select(self):
        if self.current:
            self.drafts[self.current] = self.note.toPlainText()
        key = self.current = self.pick.currentData()
        check, f = self.options[key]
        self.remember.setVisible(
            self.git_workspace and not self.scope.get("first_review") and bool(f["path"])
        )
        self.expand.setChecked(False)
        history = [r for r in reversed(self.rulings) if r.get("key") == key]
        waiting = item_level(check, f, history[0] if history else None) == WAITING
        self.confirm_requirement.setVisible(waiting)
        self.detail.load(check, f, history)
        self.expand.setEnabled(bool(self.detail.technical))
        self.note.setPlainText(self.drafts.get(key, ""))

    def start_progress(self, result, dispute):
        if dispute:
            keys, _, _, version = dispute
            keys = [keys] if isinstance(keys, str) else keys
            key, total, completed = keys[0], len(keys), 0
        else:
            pending = result["pending"]
            key = pending["key"]
            version = pending.get(
                "fix_target", "original" if pending["action"] == RECHECK else "workspace"
            )
            total = result.get("fix_total", 1)
            completed = total - 1 - len(result.get("fix_queue", []))
        self.drafts[self.current] = self.note.toPlainText()
        self.pick.setEnabled(False)
        if self.batch:
            self.batch.hide()
        self.controls.hide()
        self.status.hide()
        self.progress = ReviewProgress(self.dialog, version, total, completed)
        self.layout().addWidget(self.progress)
        self.follow_item(key)

    def follow_item(self, key):
        if key in self.options and key != self.current:
            self.pick.setCurrentIndex(self.pick.findData(key))

    def restore(self, previous, run, error):
        result = run["result"]
        pending = result.get("pending", {})
        self.targets.preferred = previous.progress.version
        drafts = previous.drafts.copy()
        recent = self.rulings[len(previous.rulings) :]
        for ruling in recent:
            drafts.pop(ruling["key"], None)
        self.drafts.update({k: v for k, v in drafts.items() if k in self.options})
        key = pending.get("key", previous.current)
        idx = self.pick.findData(key)
        if idx < 0:
            idx = min(previous.pick.currentIndex(), self.pick.count() - 1)
        self.current = None
        if idx == self.pick.currentIndex():
            self.select()
        else:
            self.pick.setCurrentIndex(idx)
        if run["state"] in ("失敗", "已停止", "中斷") or error:
            self.status.setStyleSheet("color:" + GOLD)
            self.status.show_text(
                "複核已停止，按「重試任務」可接續未完成的項目。"
                if run["state"] == "已停止"
                else error or result.get("error") or "複核未完成，可重試任務。"
            )
        else:
            message = "複核完成"
            if len(recent) == 1:
                last = recent[0]
                message = f"第 {previous.numbers[last['key']]} 項　{last['outcome']}"
            self.status.setStyleSheet("color:" + (GOLD if key in self.options else MINT))
            self.status.show_text(f"{message}　·　還有 {len(self.options)} 項待處理")
        self.status.show()

    def toggle_detail(self, expanded):
        self.expand.setText("收合技術依據與歷次裁決" if expanded else "展開技術依據與歷次裁決")
        self.detail.show_details(expanded)

    def copy_finding(self):
        QApplication.clipboard().setText(self.detail.full_text())

    def choose_batch(self):
        if self.batch is None:
            return
        if self.targets is not None:
            pick = self.targets.pick
            if not pick.isEnabled():
                return
            target, title = pick.currentData(), pick.currentText()
            if not target:
                self.targets.status.setText("請先選擇複核版本，再按「多項複核／全選」。")
                pick.setFocus()
                return
        elif self.workspace:
            target, title = "workspace", "目前工作區（含未提交修改）"
        else:
            target, title = "original", "原審查版本"
        self.drafts[self.current] = self.note.toPlainText()
        dialog = BatchReviewDialog(self, target, title)
        accepted = dialog.exec()
        self.batch_keys = set(dialog.checked())
        self.note.setPlainText(self.drafts[self.current])
        if accepted and self.replace_queue():
            self.dialog.dispute = dialog.dispute
            self.dialog.finish("dispute")
        dialog.deleteLater()

    def replace_queue(self):
        return not self.queued or confirm(
            self,
            "改送這次選擇的問題？",
            f"還有 {len(self.queued)} 項複核未完成。按「重試任務」可接續原本的順序和說明。"
            "改送後會取消尚未完成的排程，已保存的裁決會保留。",
            "改送本次選擇",
        )

    def start_review(self, target):
        self.send(RECHECK if target == "original" else FIX, target)

    def send(self, action, target=None):
        if action in (RECHECK, FIX) and not target:
            return
        note = self.note.toPlainText().strip()
        if not note and action not in (SKIP, REMEMBER, FIX, RECHECK):
            info(
                self,
                "請填寫已確認的需求或依據。" if action == CONFIRM else "請先填寫裁決理由。",
            )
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
                CONFIRM: "本次已確認這項行為符合需求。只解除這一項，不會自動結案或建立略過規則。",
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
        if not self.replace_queue():
            return
        self.dialog.dispute = (self.current, action, note)
        if target:
            self.dialog.dispute += (target,)
        self.dialog.finish("dispute")


def brief_html(brief, state):
    """Only our template is markup. Every project or model string is escaped."""
    out = [
        f'<div style="font-size:20px;font-weight:bold">{escape(brief.title)}</div>',
        f'<p style="color:{DIM};margin:5px 0 14px">{escape(brief.meta)}</p>',
        f'<p style="font-size:16px;font-weight:bold;color:{color(state)}">{escape(brief.conclusion)}</p>',
    ]
    for heading, entries in brief.sections:
        ink = {"需要處理的問題": RED, "待確認的問題": GOLD, "需要確認": GOLD, "其他建議": BLUE}.get(
            heading, MINT
        )
        out.append(
            f'<p style="font-size:15px;font-weight:bold;color:{ink};margin:16px 0 5px">{escape(heading)}</p>'
        )
        if heading == "本次比對範圍":
            links = [
                f'<a href="scope:{key}" style="color:{BLUE}">{escape(text)}</a>'
                for key, text in brief.scope_counts.items()
            ]
            out.append('<p style="margin:4px 0">' + " &nbsp;·&nbsp; ".join(links) + "</p>")
        elif isinstance(entries[0], tuple):
            out.append('<table width="100%" cellspacing="0" cellpadding="7">')
            for i, (name, detail) in enumerate(entries):
                bg = "#20292e" if i % 2 == 0 else "#192025"
                out.append(
                    f'<tr bgcolor="{bg}"><td width="26%"><b>{escape(name)}</b></td><td>{escape(detail)}</td></tr>'
                )
            out.append("</table>")
        else:
            for text in entries:
                numbered = heading in ("待確認的問題", "需要處理的問題")
                out.append(
                    ('<p style="margin:9px 0">' if numbered else '<p style="margin:4px 0">')
                    + ("•　" if len(entries) > 1 and not numbered else "")
                    + escape(text).replace("\n", "<br>")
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
        self.reviewing = False
        self.reviewed = False
        self.run_review = None
        run = db.run(rid)
        mode = run["mode"]
        self.title = label("", "section")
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
        if busy:
            self.rewrite.setEnabled(False)
        tabs.addTab(page, "報告")
        self.technical = view("")
        tabs.addTab(self.technical, "技術詳情")
        r = run["result"]
        scope = r.get("scope", {})
        if run["target"]:
            new = db.snapshot(run["target"])
            if run["source"] and run["source"] != run["target"] and not r.get("scope"):
                tabs.addTab(ChangesPanel(db.snapshot(run["source"]), new), "舊版提案")
            if mode != LEARN:
                self.changes = ChangesPanel(db.snapshot(run["parent"]), new, scope=r.get("scope"))
                tabs.addTab(self.changes, "檔案差異")
                if mode == LOCAL:
                    tabs.setCurrentIndex(tabs.count() - 1)
            if coverage := recorded_scope(db, run):
                self.scope_report = ScopeReport(coverage)
                tabs.addTab(self.scope_report, "比對範圍")
                self.reader.anchorClicked.connect(self.open_scope)
            elif new.skipped:
                tabs.addTab(
                    view(excluded_text(new.skipped), True, wrap=False),
                    "排除範圍",
                )
        project = db.project(run["project"])["label"]
        direction = ShortLine(middle=True)
        direction.setObjectName("muted")
        direction.show_text(
            selected_comparison(scope, commits=False)
            or scope.get("head")
            or scope.get("branch", "")
        )
        header = put(
            row(),
            label(f"#{rid}   {mode}", "section"),
            12,
            label(compact(project, 24), "muted"),
            8,
            (direction, 1),
            self.title,
        )
        export = btn("匯出報告", self.export_report, "link")
        copy = btn(
            "複製報告", lambda: QApplication.clipboard().setText(self.report_text()), "plain"
        )

        def labels(_):
            name = {self.technical: "技術詳情", self.activity: "執行紀錄"}.get(
                tabs.currentWidget(), "報告"
            )
            export.setText("匯出" + name)
            copy.setText("複製" + name)
            if self.open_panel:
                self.open_panel.setVisible(tabs.currentWidget() != self.disputes)

        self.footer = QWidget()
        self.actions = put(row(self.footer), export, None, copy, btn("關閉", self.reject, "plain"))
        self.fixed_actions = self.actions.count()
        put(col(self, 12, 18), header, tabs, self.footer)
        self.load_result(run, busy)
        tabs.currentChanged.connect(labels)

    def load_result(self, run, busy=False):
        db, rid, tabs = self.db, self.rid, self.tabs
        state, mode, r = run["state"], run["mode"], run["result"]
        self.title.setText(display_state(state))
        self.title.setStyleSheet("color:" + color(state))
        self.show_brief()
        self.technical.setPlainText(report(db, rid))
        self.open_panel = None
        scope = r.get("scope", {})
        cross_branch = scope.get("target_branch") and scope["target_branch"] != scope.get("branch")
        rd = (r.get("rounds") or [{}])[-1]
        retry_dispute = (
            state in ("失敗", "已停止", "中斷")
            and r.get("pending")
            and not r["pending"].get("recorded")
        )
        if (
            not busy
            and (r.get("scope") or (mode == REVIEW_ONLY and r.get("policy")))
            and (state in ACTION_STATES or retry_dispute)
            and review_complete(rd)
            and unresolved(rd)
        ):
            self.disputes = DisputePanel(self, rd, r, run=run)
            heading = "處理爭議／單項複核" if self.disputes.workspace else "處理爭議"
            tabs.insertTab(2, self.disputes, f"{heading}（{len(self.disputes.options)}）")
        log = "\n".join(e["stamp"][11:19] + "   " + e["message"] for e in db.events(rid))
        self.activity = ActivityHistory(self, run, log)
        tabs.addTab(self.activity, "執行紀錄")
        self.log_text = log
        actions = self.actions
        if not busy and not (state in ("失敗", "中斷", "已停止") and needs_manual_import(run)):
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
                db.branch(run["project"], scope["branch"])
                if scope.get("kind") == "range" and not cross_branch
                else None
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
            elif can_close_items(run):
                put(
                    actions,
                    btn(
                        "確認結案",
                        lambda: self.finish("close_items"),
                        "primary",
                        "依逐項複核結果結案。保留專案記憶與待核對提交，不會重新審查。",
                    ),
                )
            elif state == "待結案":
                project = db.project(run["project"])
                self.update_memory = (
                    branch
                    and branch["anchor"] == run["parent"]
                    and branch["tip"] == run["target"]
                    and project["ref"] == branch["ref"]
                    and db.can_update_memory(project, branch)
                )
                put(
                    actions,
                    btn("捨棄結果", lambda: self.finish("dismiss"), "danger"),
                    btn(
                        "確認結案並更新記憶" if self.update_memory else "確認結案",
                        lambda: self.finish("accept"),
                        "primary",
                        "只更新循跡的記憶，不會提交程式碼。" if self.update_memory else None,
                    ),
                )
            elif (
                mode in MODES
                and state in ("失敗", "中斷", "已停止")
                and (r.get("scope") or not run["source"])
            ):
                if mode != LEARN and not workspace:
                    put(actions, btn("重審工作區", lambda: self.finish("review")))
                retry = btn("重試任務", lambda: self.finish("retry"), "primary")
                if r.get("fix_total"):
                    left = len(r.get("fix_queue", [])) + int(not r["pending"].get("recorded"))
                    retry.setToolTip(f"繼續剩餘 {left} 項複核，已完成的項目不會重跑。")
                put(actions, retry)
            elif hasattr(self, "disputes"):
                self.open_panel = btn(
                    "查看待確認事項" if state == WAITING else "提出反證",
                    lambda: tabs.setCurrentWidget(self.disputes),
                    "primary",
                )
                if not workspace:
                    put(actions, btn("重審工作區", lambda: self.finish("review")))
                put(actions, self.open_panel)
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

    def start_progress(self, run, dispute=None):
        self.reviewing = True
        self.tabs.setCurrentWidget(self.disputes)
        for i in range(self.tabs.count()):
            self.tabs.setTabEnabled(i, self.tabs.widget(i) is self.disputes)
        self.footer.hide()
        self.title.setText("複核中")
        self.title.setStyleSheet("color:" + MINT)
        self.disputes.start_progress(run["result"], dispute)

    def finish_progress(self, run, error=""):
        # Keep the same window and immutable comparison tabs. Rebuild only the
        # views whose contents or available actions changed during this run.
        previous = self.disputes
        for i in range(self.tabs.count()):
            self.tabs.setTabEnabled(i, True)
        self.tabs.setCurrentIndex(0)
        for page in (previous, self.activity):
            self.tabs.removeTab(self.tabs.indexOf(page))
            page.deleteLater()
        del self.disputes
        while self.actions.count() > self.fixed_actions:
            button = self.actions.takeAt(self.fixed_actions).widget()
            button.hide()
            button.deleteLater()
        self.load_result(run)
        if hasattr(self, "disputes"):
            self.disputes.restore(previous, run, error)
            self.tabs.setCurrentWidget(self.disputes)
        self.footer.show()
        self.reviewing = False
        self.reviewed = True

    def open_scope(self, url):
        if url.scheme() == "scope" and url.path() in GROUPS:
            self.tabs.setCurrentWidget(self.scope_report)
            self.scope_report.categories.setCurrentRow(tuple(GROUPS).index(url.path()))

    def show_brief(self):
        brief = business_report(self.db, self.rid)
        self.summary = brief.text()
        self.reader.setHtml(brief_html(brief, self.db.run(self.rid)["state"]))
        self.rewrite.setVisible(brief.can_summarize)

    def report_text(self):
        if self.tabs.currentWidget() is self.activity:
            return self.activity.full_text()
        if self.tabs.currentWidget() is self.technical:
            return self.technical.toPlainText()
        return self.summary

    def export_report(self):
        if self.tabs.currentWidget() is self.activity:
            save_text(self, f"trace-{self.rid}-activity.txt", self.report_text())
        elif self.tabs.currentWidget() is self.technical:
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
        if self.reviewing:
            return
        if self.run_review and hasattr(self, "disputes"):
            if action == "dispute" and self.dispute[1] in (RECHECK, FIX):
                self.run_review(self, self.dispute)
                return
            if action == "retry" and self.disputes.review_retry:
                self.run_review(self, None)
                return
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
            status = display_state(r["state"])
            if (
                q
                and q not in status
                and not any(q in str(r[k]).lower() for k in ("mode", "state", "request", "id"))
            ):
                continue
            item = QTreeWidgetItem(
                [
                    r["created"][5:16].replace("T", "  "),
                    r["mode"],
                    status,
                    r["request"].replace("\n", " ") or "—",
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, r["id"])
            if r["state"] == ITEMS_DONE:
                item.setToolTip(2, "逐項複核完成，可查看結果並確認結案。")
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
        self.options = MemoryOptions(owner)
        self.loaded_project = None
        self.ref = ""
        self.paths_key = None
        self.paths_job = None
        self.pending_paths = set()
        self.kind = combo(KINDS)
        self.kind.setAccessibleName("記憶與審查範圍篩選")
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
        self.left.itemDoubleClicked.connect(self.open_pending)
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
        self.new_files = btn("確認新增檔案", lambda: self.confirm_files(), "link")
        self.rules = btn("編輯手動規範", lambda: owner.settings(1))
        self.shared = btn("共用規範庫", self.open_library, "link")
        self.pin = btn(
            "鎖定原文", self.toggle_pin, tip="選取檔案索引中的程式文字，或直接鎖定 AI 記憶的原文。"
        )
        self.pin.hide()
        put(
            col(self, 10),
            self.options,
            put(row(), self.kind, self.sort, (self.search, 1)),
            put(row(), (self.hint, 1), self.shared, self.toggle),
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
        self.kind.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.sort.currentTextChanged.connect(self.change_sort)
        self.left.currentItemChanged.connect(self.detail)
        self.left.itemExpanded.connect(self.adjust_toggle)
        self.left.itemCollapsed.connect(self.adjust_toggle)
        self.records = []
        self.summary = ""
        self.snap = None

    def load(self, *_, refresh_paths=False):
        if not self.owner.pid:
            return
        p = self.db.project(self.owner.pid)
        vid = p["current"]
        self.loaded_project = p["id"], vid
        self.snap = s = self.db.snapshot(vid)
        state = memory_state(self.db, p, s)
        self.options.load(p, state)
        cards, covered, total = state.cards, state.done, state.total
        branch = self.db.branch(p["id"], p["ref"])
        self.sync.setVisible(not branch)
        update = state.source != vid
        self.sync.setEnabled(not self.owner.busy and (state.pending > 0 or update))
        self.sync.setText(
            "建立記憶" if not covered else "補齊記憶" if state.pending else "已分析完畢"
        )
        self.rules.setEnabled(not self.owner.busy)
        self.shared.setEnabled(not self.owner.busy)
        self.pin.setEnabled(not self.owner.busy)
        self.pins = p["settings"]["pins"]
        self.ref = p["ref"]
        self.records = [
            MemoryEntry(
                0,
                "專案概覽",
                overview(s, display=True)
                + "\n\n專案位置\n"
                + p["root"]
                + "\n\n基準版本\n"
                + self.ref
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
        skipped = dict(s.skipped)
        indexed = set(p["settings"]["file_index"]) | s.files.keys()
        for n in indexed - s.files.keys() - skipped.keys():
            if why := reason(n, p["patterns"]):
                skipped[n] = why
        indexed -= skipped.keys()
        self.summary = (
            f"檔案索引 {len(indexed):,}   ·   排除 {len(skipped):,}"
            f"   ·   AI 已讀 {covered:,} / {total:,} 區段   ·   {len(cards):,} 筆引文"
        )
        for n in indexed:
            self.records.append(MemoryEntry(4, n, "", n))
        for n, why in skipped.items():
            self.records.append(MemoryEntry(5, n, n + "\n\n排除原因  " + why, n))
        key = self.scope_key(p)
        if key != self.paths_key:
            self.paths_key = key
            self.pending_paths = set()
            self.paths_job = None
            refresh_paths = True
        if refresh_paths and self.owner.pages.currentWidget() is self:
            self.read_paths(p)
        self.show_paths()

    @staticmethod
    def scope_key(project):
        return (
            project["id"],
            project["ref"],
            project["current"],
            project["patterns"],
            tuple(project["settings"]["file_index"]),
        )

    def show_paths(self, *, preserve_detail=False):
        self.records = [entry for entry in self.records if entry.kind != 3]
        self.records.extend(MemoryEntry(3, n, "", n) for n in self.pending_paths)
        self.records = ordered(self.records, self.sort.currentText())
        self.refresh(preserve_detail=preserve_detail)

    def read_paths(self, p, *, confirm_selection=False, focus=None):
        # Use the exact baseline being displayed, not a branch that may have moved.
        refs = [self.snap.rev, ""] if self.snap.rev else [""]
        request = self.paths_job = dict(confirm=confirm_selection, focus=focus)
        key = self.paths_key
        self.left.set_pending_status("讀取中")
        self.new_files.setText("確認新增檔案  (…)")
        self.new_files.setToolTip("正在比對工作區與基準的檔名，不讀取待納入檔案的內容。")
        if confirm_selection:
            self.owner.set_busy(True)

        def finish(paths=None, error=None):
            if self.owner.closing:
                return
            confirm = request["confirm"]
            active = self.paths_job is request
            if active:
                self.paths_job = None
            if (
                not active
                or self.owner.pid != p["id"]
                or self.owner.pages.currentWidget() is not self
                or key != self.scope_key(self.db.project(p["id"]))
            ):
                if confirm:
                    self.owner.set_busy(False)
                return
            if error:
                self.left.set_pending_status("讀取失敗")
                self.new_files.setText("確認新增檔案  (重試)")
                self.new_files.setToolTip(error)
                if self.viewing_pending():
                    self.detail()
                if confirm:
                    self.owner.set_busy(False)
                    info(self, error)
                return
            self.left.set_pending_status("")
            self.new_files.setText(f"確認新增檔案  ({len(paths):,})")
            self.new_files.setToolTip(
                "重新比對工作區與基準，可補選上次未勾選或設為不再提醒的檔案。"
            )
            if paths != self.pending_paths:
                self.pending_paths = paths
                self.show_paths(preserve_detail=True)
            elif self.viewing_pending():
                self.detail()
            if confirm:
                self.choose_files(p, paths, request["focus"])

        Job(self, lambda _: candidates(self.db, p, refs), finish, lambda msg: finish(error=msg))

    def confirm_files(self, focus=None):
        if self.owner.busy or not self.owner.pid or self.owner.pages.currentWidget() is not self:
            return
        p = self.db.project(self.owner.pid)
        if self.scope_key(p) != self.paths_key:
            self.load(refresh_paths=True)
            return
        if self.paths_job:
            self.paths_job.update(confirm=True, focus=focus)
            self.owner.set_busy(True)
        else:
            self.read_paths(p, confirm_selection=True, focus=focus)

    def choose_files(self, p, paths, focus):
        if not paths or (focus is not None and focus not in paths):
            self.owner.set_busy(False)
            info(self, "檔案已不在待納入清單。" if focus else "目前沒有待納入檔案。")
            return
        dlg = IndexDialog(self, paths)
        if focus:
            item = dlg.files.findItems(focus, Qt.MatchFlag.MatchExactly)[0]
            item.setCheckState(Qt.CheckState.Checked)
            dlg.files.setCurrentItem(item)
        if not dlg.exec():
            self.owner.set_busy(False)
            return

        def failed(message):
            self.owner.set_busy(False)
            info(self, message)

        def done(_):
            # Keep the unselected rows while set_busy reloads the index, so the
            # current sibling and scroll position survive the background refresh.
            current = self.db.project(p["id"])
            self.paths_key = self.scope_key(current)
            self.pending_paths = paths - selected
            self.owner.set_busy(False)
            if self.owner.pid == p["id"] and self.owner.pages.currentWidget() is self:
                self.read_paths(current)
            self.owner.watch()

        selected, dismissed = dlg.selected, dlg.dismissed
        Job(self, lambda _: self.db.decide_index(p, selected, dismissed), done, failed)

    def open_pending(self, item, *_):
        if self.left.is_pending(item):
            entry = self.left.current_entry()
            self.confirm_files(entry.path if entry else None)

    def open_library(self):
        if self.owner.pid and not self.owner.busy:
            RuleLibrary(self, self.db, self.owner.pid).exec()

    def propose_rule(self, target, entry):
        if (
            self.owner.busy
            or not self.owner.pid
            or target != self.loaded_project
            or target[0] != self.owner.pid
        ):
            return
        # Let the user inspect the summary before sending it. Skip surrounding
        # source, transient repository state and evidence quotations by default.
        if entry.kind == 1:
            text = entry.text.partition("\n\n來源   ")[0]
        else:
            text = entry.text.partition("\n複核時的 Git 狀態\n")[0].partition("\n引文  ")[0]
        editor = RuleEditor(self, self.db, self.owner.pid, case=text)
        if editor.exec():
            info(self, "已加入共用規範庫。勾選的專案將從下次審查起套用。")

    def file_menu(self, pos):
        item = self.left.itemAt(pos)
        if not item:
            return
        if self.left.is_pending(item):
            self.left.setCurrentItem(item)
            entry = self.left.current_entry()
            path = entry.path if entry else None
            key = self.paths_key
            menu = self.path_menu
            menu.clear()
            action = menu.addAction("確認納入此檔案…" if path else "確認新增檔案…")
            action.setEnabled(not self.owner.busy)
            action.triggered.connect(
                lambda: self.confirm_files(path) if key == self.paths_key else None
            )
            menu.popup(self.left.viewport().mapToGlobal(pos))
            return
        if item.childCount():
            return
        self.left.setCurrentItem(item)
        entry = self.left.current_entry()
        if entry and entry.kind in (1, 7):
            menu = self.path_menu
            menu.clear()
            target = self.loaded_project
            action = menu.addAction("整理為共用規範…")
            action.setEnabled(not self.owner.busy)
            action.triggered.connect(lambda: self.propose_rule(target, entry))
            menu.popup(self.left.viewport().mapToGlobal(pos))
            return
        if not entry or entry.kind not in (4, 5):
            return
        path = entry.path
        exclude = entry.kind == 4
        title = "加入排除" if exclude else "取消排除"
        menu = self.path_menu
        menu.clear()
        disabled = ""
        if self.owner.busy:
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
        if target != (p["id"], p["current"]):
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
        if all(g.isExpanded() for g in self.left.groups.values() if g.childCount()):
            current = self.left.currentItem()
            if current and current.parent():
                self.left.setCurrentItem(current.parent())
            self.left.collapseAll()
        else:
            self.left.expandAll()
        self.adjust_toggle()

    def adjust_toggle(self, *_):
        groups = [node for node in self.left.groups.values() if node.childCount()]
        self.toggle.setVisible(bool(groups))
        self.toggle.setText("全部收合" if all(g.isExpanded() for g in groups) else "全部展開")

    def refresh(self, *_, preserve_detail=False):
        previous = self.left.current_entry()
        q = self.search.text().strip().casefold()
        k = self.kind.currentIndex()
        self.sort.setVisible(k in (0, 1))
        entries = [e for e in self.records if (not k or e.kind == k) and e.matches(q, self.snap)]
        self.hint.setText(f"找到 {len(entries):,} 筆符合的紀錄" if q else self.summary)
        context = (self.owner.pid, self.ref, k, self.sort.currentText())
        self.left.populate(entries, context, q)
        self.adjust_toggle()
        if not (preserve_detail and previous and previous == self.left.current_entry()):
            self.detail()

    def viewing_pending(self):
        group = self.left.currentItem()
        return self.left.is_pending(group) or (
            not group and self.kind.currentIndex() == 3 and not self.search.text().strip()
        )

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
            if self.viewing_pending() and self.left.pending_status:
                self.right.setPlainText(
                    "正在比對工作區與基準的檔名…"
                    if self.paths_job
                    else "無法讀取待納入清單，請按「確認新增檔案」重試。"
                )
            elif self.viewing_pending() and (not group or not group.childCount()):
                self.right.setPlainText("目前沒有待納入檔案。新增檔案後可按「重新整理」再查看。")
            elif group and not group.childCount():
                self.right.setPlainText(group.toolTip(0))
            elif group:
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
        if tag == 3:
            text = title + "\n\n尚未納入審查，未讀取內容。雙擊或按右鍵可確認納入。"
        elif tag == 4 and path not in self.snap.files:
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
            if entry.kind in (0, 1, 2, 6)
        )
        save_text(self, "project-memory.md", text)

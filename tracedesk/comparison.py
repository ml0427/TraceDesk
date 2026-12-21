"""The two endpoints shown in the project header. Git reads run on worker threads."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QWidget,
)

from .baseline import FIXED, branch_ref, branch_sort_key, verify_commit
from .files import Problem, commit_page
from .ui_kit import Choice, Job, label

WORK = "目前工作區（與所選基準比較）"
UNCOMMITTED = ":uncommitted"
ONLY_LOCAL = "工作區（只看未提交修改）"
LOCAL_HINT = "比較 HEAD 與工作區檔案的最終內容，包含已暫存及未暫存的修改，不含已提交的差異。"
MORE = "載入更早的提交…"
LOADING = "正在讀取提交紀錄…"
TIP = Qt.ItemDataRole.ToolTipRole
SHORT = Qt.ItemDataRole.UserRole + 1


def history(root, data, selection):
    """Resolve the two menus from the same branch tips used by the header."""
    if not data["oid"]:
        return None
    if selection.get("uncommitted") and data["tip"]:
        page = commit_page(root, data["tip"])
        return page, page
    target = selection.get("target") or data["head"]
    left = ([], "") if data.get("missing_ref") else commit_page(root, data["oid"])
    if target == data["ref"]:
        right = left
    elif target == data["head"]:
        right = commit_page(root, data["tip"]) if data["tip"] else ([], "")
    elif target in data["names"]:
        right = commit_page(root, branch_ref(target))
    else:
        right = ([], "")
    pages = []
    for (rows, more), key, branch in (
        (left, "base_oid", data["ref"]),
        (right, "target_oid", target),
    ):
        # A restored selection can be older than the first page.
        oid = selection.get(key)
        if rows and oid and not any(row[1] == oid for row in rows):
            try:
                verify_commit(root, branch, oid)
            except Problem:
                # The saved revision may no longer be verifiable. Keep the menu usable.
                pass
            else:
                rows = rows + commit_page(root, oid, 1)[0]
        pages.append((rows, more))
    return pages


class HeaderChoice(Choice):
    """Measure the selected value, never the longest entry in the popup."""

    def __init__(self, name, minimum=124):
        super().__init__()
        self.setAccessibleName(name)
        self.setMinimumWidth(minimum)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setStyleSheet("QComboBox {padding-right:6px; padding-top:5px; padding-bottom:5px;}")
        self.currentTextChanged.connect(self.updateGeometry)

    def field_width(self, option):
        rect = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            self,
        )
        return rect.width()

    def display(self):
        return self.currentData(SHORT) or self.currentText()

    def paintEvent(self, event):
        if self.isEnabled():
            super().paintEvent(event)
        else:
            # Read-only values (e.g. HEAD) have no drop-down arrow.
            QComboBox.paintEvent(self, event)

    def sizeHint(self):
        size = super().sizeHint()
        option = QStyleOptionComboBox()
        super().initStyleOption(option)
        margin = option.rect.width() - self.field_width(option) + 5
        size.setWidth(self.fontMetrics().horizontalAdvance(self.display()) + margin)
        return size

    def initStyleOption(self, option):
        super().initStyleOption(option)
        if option.currentText:
            option.currentText = self.fontMetrics().elidedText(
                self.display(), Qt.TextElideMode.ElideMiddle, max(0, self.field_width(option) - 4)
            )

    def populate(self, names, current):
        self.setPlaceholderText("")
        self.clear()
        for name in names:
            self.addItem(name, name)
            self.setItemData(self.count() - 1, name, TIP)
        self.setCurrentIndex(self.findData(current))
        if self.currentIndex() < 0:
            self.setPlaceholderText("找不到原分支，請重新選擇")
        self.setToolTip(current)
        self.setEnabled(bool(names))
        self.updateGeometry()

    def status(self, text):
        # With a placeholder Qt can leave a newly inserted status row unselected.
        self.setPlaceholderText("")
        self.clear()
        self.addItem(text)
        self.setCurrentIndex(0)
        self.setToolTip(text)
        self.setEnabled(False)


class CommitChoice(HeaderChoice):
    selected = Signal()

    def __init__(self, name, target=False):
        super().__init__(name, 184)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.target = target
        self.activated.connect(self.pick)
        self.page = 0
        self.loading = False

    def sizeHint(self):
        size = super().sizeHint()
        # A long commit subject should not squeeze the branch down to its minimum.
        size.setWidth(min(size.width(), 320))
        return size

    def fill(self, root, page, oid, *, has_head=False, missing_branch=False):
        self.page += 1
        self.loading = False
        self.root = root
        self.setPlaceholderText("")
        self.clear()
        if self.target:
            self.addItem(WORK, "")
            self.setItemData(0, "從所選基準比到目前工作區，包含已提交及未提交的差異。", TIP)
            if has_head:
                self.addItem(ONLY_LOCAL, UNCOMMITTED)
                self.setItemData(1, LOCAL_HINT, TIP)
        first_commit = self.count()
        self.append_page(page)
        self.setCurrentIndex(self.findData(oid) if oid is not None else first_commit)
        if self.currentIndex() < 0:
            if missing_branch:
                self.setPlaceholderText("請先選擇目標分支")
            elif oid == UNCOMMITTED:
                self.setPlaceholderText("工作區尚無提交，請改選其他目標")
            elif oid:
                self.setPlaceholderText("無法確認原提交，請重新整理或改選")
            else:
                self.setPlaceholderText("此分支尚無提交")
        self.remember()
        self.setEnabled(True)

    def append_page(self, page):
        rows, self.more = page
        existing = {self.itemData(i) for i in range(self.count())}
        for title, oid in rows:
            if oid in existing:
                continue
            index = self.count()
            subject = title.split("  ·  ", 2)[-1]
            prefix = "最新  ·  " if not self.target and index == 0 else ""
            self.addItem(prefix + title, oid)
            self.setItemData(index, f"{subject}  ({oid[:8]})", SHORT)
            self.setItemData(index, prefix + title + "\n" + oid, TIP)
        if self.more:
            self.addItem(MORE, None)

    def remember(self):
        self.previous = self.currentIndex()
        self.setToolTip(self.currentData(TIP) or self.placeholderText())
        self.updateGeometry()

    def pick(self, index):
        if self.itemData(index) is not None:
            self.remember()
            self.selected.emit()
            return
        self.setCurrentIndex(self.previous)
        if self.loading or not self.more:
            return
        self.loading = True
        self.setEnabled(False)
        page, root, more = self.page, self.root, self.more
        self.setItemText(index, "讀取中…")

        def finish(result=None, error=None):
            if page != self.page:
                return
            self.loading = False
            self.setEnabled(True)
            if error:
                self.setItemText(index, "讀取失敗，按此重試")
                self.setItemData(index, error, TIP)
            else:
                self.removeItem(index)
                self.append_page(result)
            if self.isVisible() and self.isEnabled():
                self.showPopup()
                self.view().scrollTo(self.model().index(index, 0))

        Job(self, lambda _: commit_page(root, more), finish, lambda msg: finish(error=msg))


class Comparison(QWidget):
    changed = Signal()
    reload = Signal(bool)

    def __init__(self):
        super().__init__()
        self.branch = HeaderChoice("基準分支", 156)
        self.base = CommitChoice("基準提交")
        self.target = HeaderChoice("目標分支", 156)
        self.end = CommitChoice("審查目標版本", True)
        self.target.activated.connect(self.switch_target)
        self.base.selected.connect(self.changed)
        self.end.selected.connect(self.switch_version)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        for i, (name, style, branch, version) in enumerate(
            (
                ("比較基準", "muted", self.branch, self.base),
                ("審查目標", "mint", self.target, self.end),
            )
        ):
            grid.addWidget(label(name, style), i, 0)
            grid.addWidget(branch, i, 1)
            grid.addWidget(version, i, 2)
        self.reset("請選擇專案")

    def reset(self, name, message=LOADING, *, target_message=LOADING):
        self.data = None
        self.branch.status(name)
        self.base.status(message)
        self.target.status("工作區")
        self.end.status(target_message)
        for pick in (self.base, self.end):
            pick.page += 1
            pick.loading = False

    def update_choices(self, root, data, prefs, pages):
        self.data = data
        if not data["oid"]:
            self.reset("一般資料夾", FIXED, target_message=WORK)
            self.data = data
            return
        names = sorted(data["names"], key=branch_sort_key)
        head = data["head"]
        only_local = bool(prefs.get("uncommitted") and data["tip"])
        if only_local:
            self.branch.populate([head], head)
            self.base.fill(root, pages[0], data["tip"])
            self.base.setItemData(0, "HEAD  ·  " + self.base.display(), SHORT)
            self.base.updateGeometry()
            self.branch.setToolTip(LOCAL_HINT + "\n" + head)
            self.branch.setEnabled(False)
            self.base.setEnabled(False)
        else:
            self.branch.populate(names, data["ref"])
            self.branch.setToolTip("只用於本次比較，不會改變專案記憶或切換工作區\n" + data["ref"])
            self.base.fill(root, pages[0], prefs.get("base_oid"))
            if data.get("missing_ref"):
                self.base.setPlaceholderText("請先重新選擇比較分支")
                self.base.setEnabled(False)
        if head not in names:
            names.insert(0, head)
        target = prefs.get("target") or head
        self.previous_selection = prefs
        self.saved_target = target
        self.target.populate(names, target)
        if data["tip"]:
            self.target.insertItem(0, ONLY_LOCAL, UNCOMMITTED)
            self.target.setItemData(0, LOCAL_HINT, TIP)
        oid = prefs.get("target_oid") if prefs.get("target") else ""
        self.end.fill(
            root,
            pages[1],
            UNCOMMITTED if prefs.get("uncommitted") else oid,
            has_head=bool(data["tip"]),
            missing_branch=self.target.currentIndex() < 0,
        )
        self.update_target_tip()

    def update_target_tip(self):
        self.target.setToolTip(
            ("實際工作分支" if self.workspace else "僅比對提交，不切換工作區")
            + "\n"
            + self.target.currentText()
        )

    @property
    def uncommitted(self):
        return self.end.currentData() == UNCOMMITTED

    @property
    def workspace(self):
        return (
            self.uncommitted or self.end.currentData() == "" or not (self.data and self.data["oid"])
        )

    @property
    def paging(self):
        return self.base.loading or self.end.loading

    def switch_target(self, index):
        if self.target.currentData() == UNCOMMITTED:
            self.target.setCurrentIndex(self.target.findData(self.data["head"]))
            self.end.setCurrentIndex(self.end.findData(UNCOMMITTED))
            self.switch_version()
            return
        if self.target.currentData() != self.saved_target:
            self.reload.emit(True)

    def switch_version(self):
        if self.uncommitted != bool(self.previous_selection.get("uncommitted")) or (
            self.workspace and self.target.currentData() != self.data["head"]
        ):
            if self.workspace:
                self.target.setCurrentIndex(self.target.findData(self.data["head"]))
            self.reload.emit(False)
            return
        self.update_target_tip()
        self.changed.emit()

    def preference(self, switching=False):
        prefs = {"branch": self.data["ref"]}
        # HEAD is temporary. Keep the user's previous baseline for the other modes.
        if self.previous_selection.get("uncommitted") or self.base.currentIndex() < 0:
            if oid := self.previous_selection.get("base_oid"):
                prefs["base_oid"] = oid
        elif self.base.currentIndex() > 0:
            prefs["base_oid"] = self.base.currentData()
        if self.uncommitted and not switching:
            prefs["uncommitted"] = True
        elif switching or not self.workspace:
            prefs["target"] = self.target.currentData() or self.saved_target
            if not switching:
                prefs["target_oid"] = self.end.currentData() or self.previous_selection.get(
                    "target_oid"
                )
        return prefs

    def parameters(self):
        data = self.data
        if not data:
            raise Problem("請先確認比較基準。")
        if not data["oid"]:
            return {}
        branch, start = self.branch.currentData(), self.base.currentData()
        target, end = self.target.currentData(), self.end.currentData()
        if not start or not target or end is None:
            raise Problem("請重新選擇有效的分支與提交。")
        if self.workspace:
            if target != data["head"]:
                raise Problem("工作區分支已變更，請重新整理。")
            choice = dict(
                branch=branch,
                base=start,
                pinned=self.base.currentIndex() > 0,
                head=data["head"],
                tip=data["tip"],
            )
            if self.uncommitted:
                if branch != target or start != data["tip"]:
                    raise Problem("工作區提交已變更，請重新整理。")
                choice.update(uncommitted=True, pinned=True)
            elif data.get("project_ref"):
                choice.update(pinned=True, project_ref=data["project_ref"])
            return {"workspace_selection": choice}
        if start == end:
            raise Problem("兩端是同一筆提交，請選擇不同的提交。")
        if branch == target and self.base.findData(end) > self.base.currentIndex():
            raise Problem("同分支的比較基準應比審查目標早，請調整兩筆提交。")
        return dict(interval=[start, end], interval_branch=branch, interval_target_branch=target)

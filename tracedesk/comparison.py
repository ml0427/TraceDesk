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

WORK = "目前工作區"
MORE = "載入更早的提交…"
LOADING = "正在讀取提交紀錄…"
TIP = Qt.ItemDataRole.ToolTipRole
SHORT = Qt.ItemDataRole.UserRole + 1


def _first_page(root, rev, branch, selected, *, exclude=""):
    if not rev or rev == exclude:
        return [], ""
    rows, more = commit_page(root, rev, exclude=exclude)
    # Restore a pinned commit beyond the first page only if it still belongs
    # to this branch and passes the same exclusion as the rest of the menu.
    if more and selected and selected != exclude and not any(oid == selected for _, oid in rows):
        try:
            verify_commit(root, branch, selected)
        except Problem:
            pass
        else:
            rows += commit_page(root, selected, 1, exclude=exclude)[0]
    return rows, more


def target_history(root, data, selection, base):
    if not base:
        return [], ""
    target = selection.get("target") or data["head"]
    if target == data["ref"]:
        rev = data["oid"]
    elif target == data["head"]:
        rev = data["tip"]
    elif target in data["names"]:
        rev = branch_ref(target)
    else:
        return [], ""
    return _first_page(root, rev, target, selection.get("target_oid"), exclude=base)


def history(root, data, selection):
    """Resolve the two menus from the same branch tips used by the header."""
    if not data["oid"]:
        return None
    if data.get("missing_ref"):
        return ([], ""), ([], "")
    base = selection.get("base_oid") or data["oid"]
    left = _first_page(root, data["oid"], data["ref"], base)
    if not any(oid == base for _, oid in left[0]):
        return left, ([], "")
    return left, target_history(root, data, selection, base)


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
            # Read-only status messages have no drop-down arrow.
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

    def status(self, text):
        self.page += 1
        self.loading = False
        super().status(text)

    def fill(self, root, page, oid, *, head_oid="", missing_branch=False, exclude=""):
        self.page += 1
        self.loading = False
        self.root = root
        self.exclude = exclude
        self.head_oid = head_oid
        self.setPlaceholderText("")
        self.clear()
        if self.target:
            self.addItem(WORK, "")
            self.setItemData(0, "比對所選基準與工作區檔案，包含已暫存和未暫存的修改。", TIP)
        first_commit = self.count()
        self.append_page(page)
        self.setCurrentIndex(self.findData(oid) if oid is not None else first_commit)
        if self.currentIndex() < 0:
            if missing_branch:
                self.setPlaceholderText("請先選擇目標分支")
            elif self.target and not exclude:
                self.setPlaceholderText("請先選擇比較基準")
            elif self.target and not page[0]:
                self.setPlaceholderText("沒有可審查的提交，請改選基準或工作區")
            elif self.target and oid:
                self.setPlaceholderText("原目標已不適用，請重新選擇")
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
            head = "HEAD  ·  " if oid == self.head_oid else ""
            self.addItem(prefix + head + title, oid)
            self.setItemData(index, f"{head}{subject}  ({oid[:8]})", SHORT)
            self.setItemData(index, prefix + head + title + "\n" + oid, TIP)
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
        page, root, more, exclude = self.page, self.root, self.more, self.exclude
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

        Job(
            self,
            lambda _: commit_page(root, more, exclude=exclude),
            finish,
            lambda msg: finish(error=msg),
        )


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

    def update_choices(self, root, data, prefs, pages):
        self.data = data
        if not data["oid"]:
            self.reset("一般資料夾", FIXED, target_message=WORK)
            self.data = data
            return
        names = sorted(data["names"], key=branch_sort_key)
        head = data["head"]
        if head == "分離 HEAD" and data["tip"]:
            names.insert(0, head)
        self.branch.populate(names, data["ref"])
        self.branch.setToolTip("只用於本次比較，不會改變專案記憶或切換工作區\n" + data["ref"])
        self.base.fill(root, pages[0], prefs.get("base_oid"), head_oid=data["tip"])
        if data.get("missing_ref"):
            self.base.setPlaceholderText("請先重新選擇比較分支")
            self.base.setEnabled(False)
        if head not in names:
            names.insert(0, head)
        target = prefs.get("target") or head
        self.target.populate(names, target)
        self.update_end(root, prefs, pages[1])

    def update_end(self, root, prefs, page):
        self.saved_target = prefs.get("target") or self.data["head"]
        self.previous_selection = prefs
        oid = prefs.get("target_oid") if prefs.get("target") else ""
        self.end.fill(
            root,
            page,
            oid,
            missing_branch=self.target.currentIndex() < 0,
            exclude=self.base.currentData(),
        )
        self.update_target_tip()

    def update_target_tip(self):
        self.target.setToolTip(
            ("實際工作分支" if self.workspace else "僅比對提交，不切換工作區")
            + "\n"
            + self.target.currentText()
        )

    @property
    def ready(self):
        return bool(self.data) and (
            not self.data["oid"]
            or all(
                pick.currentData() is not None
                for pick in (self.branch, self.base, self.target, self.end)
            )
        )

    @property
    def at_head(self):
        return bool(
            self.data and self.data.get("tip") and self.base.currentData() == self.data["tip"]
        )

    @property
    def workspace(self):
        return self.end.currentData() == "" or not (self.data and self.data["oid"])

    @property
    def paging(self):
        return self.base.loading or self.end.loading

    def switch_target(self, index):
        if self.target.currentData() != self.saved_target:
            self.reload.emit(True)

    def switch_version(self):
        if self.workspace and self.target.currentData() != self.data["head"]:
            self.target.setCurrentIndex(self.target.findData(self.data["head"]))
            self.reload.emit(False)
            return
        self.update_target_tip()
        self.changed.emit()

    def preference(self, switching=False):
        prefs = {"branch": self.data["ref"]}
        if self.base.currentIndex() < 0:
            if oid := self.previous_selection.get("base_oid"):
                prefs["base_oid"] = oid
        elif self.base.currentIndex() > 0:
            prefs["base_oid"] = self.base.currentData()
        if switching or not self.workspace:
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
            if data.get("project_ref"):
                choice.update(pinned=True, project_ref=data["project_ref"])
            return {"workspace_selection": choice}
        if start == end:
            raise Problem("兩端是同一筆提交，請選擇不同的提交。")
        if self.end.exclude != start:
            raise Problem("比較基準已變更，請重新選擇審查目標。")
        return dict(interval=[start, end], interval_branch=branch, interval_target_branch=target)

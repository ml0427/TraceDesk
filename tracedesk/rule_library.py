"""Browse the local rule library, review versions and opt projects in explicitly."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QDialog, QLineEdit, QSplitter, QTreeWidget, QTreeWidgetItem

from .display_order import natural_key
from .files import Problem
from .rule_draft import FIELDS, SEVERITIES
from .rule_editor import RuleEditor, StepDialog, describe_rule, size_dialog
from .rule_store import all_rules, apply_selection, history, retire_rule
from .ui_kit import MINT, Tick, btn, col, combo, confirm, info, label, line, put, row, view

ROLE = Qt.ItemDataRole.UserRole
CHECKED, CLEAR = Qt.CheckState.Checked, Qt.CheckState.Unchecked


class RuleList(QTreeWidget):
    """Leaves hold rule data. Group checkboxes toggle only the visible batch."""

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setUniformRowHeights(True)
        self.setIndentation(18)
        self.setAccessibleName("依分類瀏覽規範")
        self.setMinimumWidth(205)
        self.leaves = []

    def display(self, rules, *, pid=None, selected=None, focus=None):
        with QSignalBlocker(self):
            self.clear()
            self.leaves = []
            groups = {}
            current = None
            for rule in sorted(
                rules, key=lambda r: (natural_key(r["category"]), natural_key(r["title"]))
            ):
                category = rule["category"]
                group = groups.get(category)
                if group is None:
                    group = groups[category] = QTreeWidgetItem(self, [category])
                    group.setForeground(0, QColor(MINT))
                    group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                    group.setExpanded(True)
                    group.setToolTip(0, category)
                    if selected is not None:
                        group.setFlags(
                            group.flags()
                            | Qt.ItemFlag.ItemIsAutoTristate
                            | Qt.ItemFlag.ItemIsUserCheckable
                        )
                subscribed = pid is not None and pid in rule.get("projects", ())
                prefix = "已套用 · " if subscribed else ""
                leaf = QTreeWidgetItem(group, [prefix + rule["title"]])
                leaf.setData(0, ROLE, rule)
                leaf.setToolTip(0, prefix + rule["title"] + "\n" + rule["condition"])
                self.leaves.append(leaf)
                if selected is not None:
                    leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    leaf.setCheckState(0, CHECKED if selected(rule) else CLEAR)
                if current is None or (focus is not None and rule.get("id") == focus):
                    current = leaf
            for category, group in groups.items():
                group.setText(0, f"{category}  ({group.childCount()})")
            self.setCurrentItem(current)

    def current_rule(self):
        item = self.currentItem()
        return item.data(0, ROLE) if item else None

    def checked(self):
        return [leaf.data(0, ROLE) for leaf in self.leaves if leaf.checkState(0) == CHECKED]

    def check_all(self, on):
        with QSignalBlocker(self):
            for leaf in self.leaves:
                leaf.setCheckState(0, CHECKED if on else CLEAR)


def split_list(tree, details):
    split = QSplitter()
    split.setHandleWidth(12)
    split.setChildrenCollapsible(False)
    split.addWidget(tree)
    split.addWidget(details)
    split.setStretchFactor(1, 1)
    split.setSizes([325, 475])
    return split


class RuleSelection(StepDialog):
    def __init__(self, parent, store, pid):
        super().__init__(parent)
        self.store, self.pid = store, pid
        self.setWindowTitle("選擇此專案的共用規範  ·  循跡")
        size_dialog(self, 875, 615)
        self.project = store.project(pid)
        self.title = label(self.project["label"], "brand", True)
        self.title.setToolTip(self.project["root"])
        self.subtitle = label(
            "勾選分類或個別規範。取消勾選只會停用這個專案的規範，其他專案維持原設定。",
            "muted",
            True,
        )
        self.tree = RuleList()
        self.details = view()
        self.details.setAccessibleName("規範內容")
        self.count = label("", "mint")
        self.next = self.advance_button("確認套用")
        self.actions = put(
            row(),
            self.count,
            None,
            btn("全選", lambda: self.select(True), "link"),
            btn("清除", lambda: self.select(False), "plain"),
        )
        self.tree.currentItemChanged.connect(self.preview)
        self.tree.itemChanged.connect(self.refresh_count)

    def show_rules(self, rules, **kwargs):
        self.tree.display(rules, **kwargs)
        self.refresh_count()
        self.preview()

    def select(self, enabled):
        self.tree.check_all(enabled)
        self.refresh_count()

    def refresh_count(self):
        selected = self.tree.checked()
        details = "　".join(
            f"{severity} {sum(r['severity'] == severity for r in selected)}"
            for severity in SEVERITIES
        )
        self.count.setText(f"已選 {len(selected)} / {len(self.tree.leaves)} 條　·　{details}")

    def preview(self):
        rule = self.tree.current_rule()
        self.details.setPlainText(describe_rule(rule) if rule else "")


class ProjectRules(RuleSelection):
    def __init__(self, parent, store, pid):
        super().__init__(parent, store, pid)
        rules = all_rules(store)
        self.expected = {r["id"]: r["version"] for r in rules}
        put(
            col(self, 10, 18),
            self.title,
            self.subtitle,
            self.actions,
            (split_list(self.tree, self.details), 1),
            put(row(), None, btn("取消", self.reject, "plain"), self.next),
        )
        self.show_rules(rules, selected=lambda rule: pid in rule["projects"])

    def advance(self):
        try:
            apply_selection(
                self.store, self.pid, [r["id"] for r in self.tree.checked()], expected=self.expected
            )
        except Problem as exc:
            info(self, exc)
            return
        self.accept()


class RuleLibrary(QDialog):
    def __init__(self, parent, store, pid):
        super().__init__(parent)
        self.store, self.pid = store, pid
        self.setWindowTitle("共用規範庫  ·  循跡")
        size_dialog(self, 920, 655)
        self.project = store.project(pid)
        self.summary = label("", "muted", True)
        self.summary.setToolTip(self.project["root"])
        self.manage = btn("管理此專案套用", self.configure)
        self.add = btn("從案例建立", self.create, "primary")
        self.templates = btn("從範本加入", self.import_rules)
        self.tree = RuleList()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜尋分類、名稱、規範內容或來源")
        self.mine = Tick("只看此專案已套用")
        self.versions = combo([])
        self.versions.setAccessibleName("規範版本")
        self.details = view()
        self.details.setAccessibleName("規範與套用專案")
        self.archive = btn("封存", self.retire, "plain")
        self.edit = btn("編輯規範", self.edit_rule)
        put(
            col(self, 10, 18),
            put(row(), label("共用規範庫", "brand"), None, self.templates, self.add),
            put(row(), (self.summary, 1), self.manage),
            line(),
            put(row(), (self.search, 1), self.mine),
            (split_list(self.tree, self.details), 1),
            put(row(), self.versions, self.archive, self.edit, None, btn("關閉", self.accept)),
        )
        self.search.textChanged.connect(self.filter)
        self.mine.toggled.connect(self.filter)
        self.tree.currentItemChanged.connect(self.preview)
        self.versions.currentIndexChanged.connect(self.show_version)
        self.load()

    def load(self, focus=None):
        self.rules = all_rules(self.store)
        self.names = {p["id"]: p["label"] for p in self.store.projects()}
        count = sum(self.pid in r["projects"] for r in self.rules)
        self.summary.setText(f"{self.project['label']}　·　已套用 {count} / {len(self.rules)} 條")
        self.manage.setEnabled(bool(self.rules))
        if focus is not None:
            with QSignalBlocker(self.mine), QSignalBlocker(self.search):
                self.mine.setChecked(False)
                self.search.clear()
        self.filter(focus=focus)

    def filter(self, *_, focus=None):
        query = self.search.text().strip().casefold()
        rules = [
            rule
            for rule in self.rules
            if (not self.mine.isChecked() or self.pid in rule["projects"])
            and (not query or any(query in rule[k].casefold() for k in FIELDS))
        ]
        if focus is None and (selected := self.tree.current_rule()):
            focus = selected["id"]
        self.tree.display(rules, pid=self.pid, focus=focus)
        self.preview()

    def preview(self):
        rule = self.tree.current_rule()
        self.revisions = history(self.store, rule["id"]) if rule else []
        with QSignalBlocker(self.versions):
            self.versions.clear()
            for i, version in enumerate(self.revisions):
                status = "已封存" if version["archived"] else "目前" if i == 0 else "歷史"
                self.versions.addItem(f"{status} v{version['version']}  ·  {version['stamp'][:10]}")
        self.versions.setVisible(bool(self.revisions))
        self.show_version()

    def show_version(self):
        index = self.versions.currentIndex()
        record = self.revisions[index] if index >= 0 else None
        can_edit = index == 0 and not record["archived"]
        self.edit.setEnabled(can_edit)
        self.archive.setEnabled(can_edit)
        if record:
            names = sorted(
                [
                    self.names.get(pid, f"已移除專案 #{pid}")
                    for pid in record["projects"]
                    if index or pid in self.names
                ],
                key=natural_key,
            )
            scope = "、".join(names) or "僅存入規範庫"
            self.details.setPlainText(
                f"{'當時' if index else '目前'}套用專案\n{scope}\n\n" + describe_rule(record)
            )
        elif not self.rules:
            self.details.setPlainText(
                "還沒有共用規範\n\n按「從案例建立」，貼上錯誤訊息或說明想記住的做法，由 AI 整理成草稿。\n\n已有成套的規範時，按「從範本加入」可一次選取多條。\n\n確認後才會儲存。勾選的專案從下次審查開始套用。"
            )
        else:
            self.details.setPlainText(
                "請選取規範查看內容。"
                if self.tree.leaves
                else "沒有符合的規範。請調整搜尋或篩選條件。"
            )

    def configure(self):
        if ProjectRules(self, self.store, self.pid).exec():
            self.load()

    def import_rules(self):
        from .rule_templates import TemplateDialog

        dlg = TemplateDialog(self, self.store, self.pid)
        if dlg.exec():
            self.load(dlg.saved_ids[0])

    def create(self):
        self.open_editor(None)

    def edit_rule(self):
        if self.revisions and self.versions.currentIndex() == 0:
            self.open_editor(self.revisions[0])

    def open_editor(self, existing):
        dlg = RuleEditor(self, self.store, self.pid, existing=existing)
        if dlg.exec():
            self.load(dlg.saved_id)

    def retire(self):
        if not self.revisions or self.versions.currentIndex() != 0:
            return
        rule = self.revisions[0]
        if confirm(
            self,
            "封存這條規範？",
            f"「{rule['title']}」會從規範庫移除，所有套用專案的新審查都會停用。既有任務保留原版本。",
            "確認封存",
        ):
            try:
                retire_rule(self.store, rule["id"], rule["version"])
            except Problem as exc:
                info(self, exc)
            self.load()

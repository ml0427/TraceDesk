"""Display order is independent of the analysis queue and the original evidence."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from PySide6.QtCore import QCollator, QLocale, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHeaderView, QTreeWidget, QTreeWidgetItem

from .display_order import path_key
from .ui_kit import BLUE, MINT, SURFACE

KINDS = (
    "全部",
    "AI 記憶",
    "手動規範",
    "待納入檔案",
    "檔案索引",
    "排除清單",
    "鎖定原文",
    "爭議裁決",
)
CATEGORIES = ("業務邏輯", "專案規範", "架構", "設計決策", "慣用寫法", "共用函式", "測試")
SORTS = ("依分類", "依標題", "依來源檔案")
SECTIONS = {"AI 記憶": (1,), "審查範圍": (4, 3, 5), "專案設定": (2, 6, 7)}
SECTION_HELP = {
    "AI 記憶": "只列出與目前專案基準相符的 AI 引文。更新記憶後可查看新內容。",
    "審查範圍": "只審查檔案索引內的檔案。待納入檔案只列出檔名，雙擊或按右鍵可補選。",
    "專案設定": "可查看手動規範、鎖定原文與爭議裁決。跨專案規範請至「共用規範庫」。",
}
ORDER = (0, *(kind for kinds in SECTIONS.values() for kind in kinds))
ROLE = Qt.ItemDataRole.UserRole


@dataclass(frozen=True)
class MemoryEntry:
    kind: int
    title: str
    text: str
    path: str = ""
    category: str = ""
    line: int = 0
    quote: str = ""

    @property
    def full_title(self):
        return f"{self.category}  ·  {self.title}" if self.category else self.title

    def matches(self, query, snap):
        return (
            not query
            or query in (self.full_title + self.text + self.path).casefold()
            or (self.kind == 4 and query in snap.files.get(self.path, "").casefold())
        )


def ordered(entries, sort):
    collator = QCollator(QLocale("zh_TW"))
    collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    collator.setNumericMode(True)
    key = collator.sortKey

    def rank(entry):
        group = ORDER.index(entry.kind)
        if entry.kind == 1:
            title = key(entry.title)
            source = key(entry.path), entry.path, entry.line
            if sort == "依來源檔案":
                return group, key(PurePosixPath(entry.path).name), source, title, entry.title
            if sort == "依標題":
                return group, title, source, entry.category, entry.title
            category = (
                CATEGORIES.index(entry.category)
                if entry.category in CATEGORIES
                else len(CATEGORIES)
            )
            return group, category, entry.category, title, source, entry.title
        if entry.kind in (3, 4, 5, 6):
            return group, path_key(entry.path)
        # Dispute decisions already arrive newest first.
        return (group,)

    return sorted(entries, key=rank)


def group_name(entry, kind, sort):
    if entry.kind == 1:
        if sort == "依分類":
            return entry.category
        if sort == "依來源檔案":
            return entry.path
        if not kind:
            return "全部引文"
    if kind == 0 and entry.kind not in (0, 2):
        return KINDS[entry.kind]
    return ""


class MemoryTree(QTreeWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("專案記憶清單")
        self.setHeaderHidden(True)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setExpandsOnDoubleClick(False)
        self.setUniformRowHeights(True)
        self.setIndentation(17)
        self.setMinimumWidth(205)
        self.itemClicked.connect(self.toggle_group)
        self.groups = {}
        self.open_by_context = {}
        self.query = ""
        self.entries = []
        self.context = None
        self.pending_status = ""

    def set_pending_status(self, status):
        self.pending_status = status
        header = self.groups.get((3, KINDS[3]))
        if header:
            header.setText(0, f"{KINDS[3]}  ({status or header.childCount()})")

    def toggle_group(self, item, column):
        if item.childCount():
            item.setExpanded(not item.isExpanded())

    def is_pending(self, item):
        if not item:
            return False
        if item is self.groups.get((3, KINDS[3])):
            return True
        index = item.data(0, ROLE)
        return index is not None and self.entries[index].kind == 3

    def needs_horizontal_scroll(self):
        item = self.currentItem()
        if not item:
            return False
        if item.childCount():
            first = self.entries[item.child(0).data(0, ROLE)]
            return first.kind in (3, 4, 5, 6)
        entry = self.current_entry()
        return bool(entry and entry.kind in (0, 3, 5))

    def current_entry(self):
        item = self.currentItem()
        if item:
            index = item.data(0, ROLE)
            if index is not None:
                return self.entries[index]
        return None

    def add_section(self, title):
        section = QTreeWidgetItem(self, [title])
        section.setToolTip(0, SECTION_HELP[title])
        section.setForeground(0, QColor(BLUE))
        section.setBackground(0, QColor(SURFACE))
        font = section.font(0)
        font.setBold(True)
        section.setFont(0, font)
        return section

    def add_group(self, group):
        if group not in self.groups:
            header = QTreeWidgetItem(self)
            header.setForeground(0, QColor(MINT))
            font = header.font(0)
            font.setBold(True)
            header.setFont(0, font)
            header.setToolTip(0, group[1])
            self.groups[group] = header
        return self.groups[group]

    def populate(self, entries, context, query):
        pid, ref, kind, sort = context
        searching = bool(query)
        same_view = self.context == context and self.query == query
        same_scope = self.context and self.context[:2] == (pid, ref)
        selected = self.current_entry() if same_scope else None
        previous_group = None
        previous_section = None
        anchor = None
        if same_view and (current := self.currentItem()):
            if selected is None:
                previous_group = next(
                    (key for key, node in self.groups.items() if node is current), None
                )
                if not previous_group:
                    previous_section = current.text(0)
            rect = self.visualItemRect(current)
            if rect.intersects(self.viewport().rect()):
                anchor = self.indexFromItem(current).row(), rect.top()
            old_scroll = self.verticalScrollBar().value()
        else:
            old_scroll = None
        if self.context and not self.query:
            self.open_by_context[self.context] = {
                name: node.isExpanded() for name, node in self.groups.items()
            }
        self.context = context
        self.query = query
        self.entries = entries
        self.groups = {}
        target = None
        moved = None
        first = None
        with QSignalBlocker(self):
            self.clear()
            sections = {kinds[0]: name for name, kinds in SECTIONS.items()}
            remaining = iter(ORDER)
            show_sections = not kind and not searching

            def add_headings(until):
                nonlocal target
                for tag in remaining:
                    if tag in sections:
                        section = self.add_section(sections[tag])
                        if previous_section == sections[tag]:
                            target = section
                    if tag == 3:
                        self.add_group((3, KINDS[3]))
                    if tag == until:
                        break

            last_kind = None
            for i, entry in enumerate(entries):
                if show_sections and entry.kind != last_kind:
                    add_headings(entry.kind)
                    last_kind = entry.kind
                name = group_name(entry, kind, sort)
                parent = self.add_group((entry.kind, name)) if name else self.invisibleRootItem()
                title = " ".join(entry.title.splitlines())
                if entry.kind == 1 and sort == "依來源檔案":
                    title = f"{entry.line}  ·  {title}"
                elif entry.kind == 1 and sort == "依標題":
                    title += "  ·  " + entry.category
                leaf = QTreeWidgetItem(parent, [title])
                leaf.setData(0, ROLE, i)
                tip = entry.full_title
                if entry.kind == 1:
                    tip += f"\n{entry.path}:{entry.line}"
                leaf.setToolTip(0, tip)
                if first is None:
                    first = leaf
                if entry == selected:
                    target = leaf
                elif (
                    anchor is not None
                    and selected
                    and entry.kind in (3, 4, 5)
                    and entry.path == selected.path
                ):
                    moved = leaf

            if show_sections:
                add_headings(None)
            saved = self.open_by_context.get(context, {})
            for group, header in self.groups.items():
                tag, name = group
                count = f"  ({header.childCount()})"
                label = name + count
                if tag == 1 and sort == "依來源檔案":
                    path = PurePosixPath(name)
                    label = path.name + count
                    if path.parent != PurePosixPath("."):
                        label += f"  ·  {path.parent}"
                header.setText(0, label)
                start_open = len(entries) <= 12 or (tag == 1 and sort == "依標題")
                header.setExpanded(searching or saved.get(group, start_open))
            self.set_pending_status(self.pending_status)
            if previous_group:
                target = self.groups.get(previous_group)
            if target is None and anchor is not None and selected and selected.kind in (3, 4, 5):
                # The file moved between the index and exclusions. Keep its
                # sibling slot, even if other groups above it gained/lost rows.
                parent = (
                    self.invisibleRootItem()
                    if kind
                    else self.groups.get((selected.kind, KINDS[selected.kind]))
                )
                if parent and parent.childCount():
                    target = parent.child(min(anchor[0], parent.childCount() - 1))
                else:
                    target = moved
            if target is None:
                target = first if searching else self.topLevelItem(0)
            if target:
                if target.parent():
                    target.parent().setExpanded(True)
                self.setCurrentItem(target)
                self.scrollToItem(target)
                if anchor is None and old_scroll is not None:
                    self.verticalScrollBar().setValue(old_scroll)
                if anchor is not None:
                    self.doItemsLayout()
                    rect = self.visualItemRect(target)
                    bar = self.verticalScrollBar()
                    offset = rect.top() - anchor[1]
                    if self.verticalScrollMode() == self.ScrollMode.ScrollPerItem:
                        offset = round(offset / max(1, rect.height()))
                    bar.setValue(bar.value() + offset)

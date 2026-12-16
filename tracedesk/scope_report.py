"""Read-only view of the paths recorded for a single run."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QWidget

from .display_order import excluded_text, path_key
from .ui_kit import col, label, put, row, view

GROUPS = {
    "indexed": ("檔案索引", "這次比對採用的索引範圍，包含沒有變更的路徑。"),
    "changed": ("有變更", "兩個版本之間有新增、修改或刪除的檔案，包含略過的變更。"),
    "sent": ("送審差異", "只列出已收到 AI 審查結果的差異檔案，不含其他參考檔案。"),
    "ignored": ("記住並略過", "這些變更符合先前記住的條件，這次略過 AI 審查。"),
    "excluded": ("排除清單", "每一列依序顯示排除原因和路徑。"),
    "unindexed": ("尚未納入", "這些路徑尚未加入索引。已選「不再詢問」的路徑另列。"),
    "dismissed": ("不再詢問", "這些路徑未加入索引，可在專案記憶中重新確認新增檔案。"),
}


def recorded_scope(store, run):
    """Reconstruct only from the original manifests, never from today's project."""
    result = run["result"]
    saved = result.get("file_scope")
    if saved is None:
        return None
    old = store.manifest(run["parent"])
    target = store.manifest(run["target"])
    return dict(
        indexed=old["files"].keys() | target["files"].keys() | set(saved["extra"]),
        changed=result["changes"],
        unindexed=saved["unindexed"],
        dismissed=saved["dismissed"],
        excluded=target["skipped"],
        ignored=result.get("ignored_changes", []),
        sent={
            path
            for rd in result.get("rounds", [])
            for check in rd["checks"]
            for path in check.get("paths", [])
        },
    )


def _groups(data):
    groups = {key: set(data.get(key, ())) for key in GROUPS}
    groups["unindexed"] -= groups["dismissed"]
    return groups


def count_entries(data):
    groups = _groups(data)
    return {key: f"{title} {len(groups[key]):,}" for key, (title, _) in GROUPS.items()}


def counts_text(data):
    return "  ·  ".join(count_entries(data).values())


class ScopeReport(QWidget):
    def __init__(self, data):
        super().__init__()
        self.groups = _groups(data)
        self.excluded = data.get("excluded", {})
        self.categories = QListWidget()
        self.categories.setAccessibleName("審查範圍分類")
        self.categories.setTextElideMode(Qt.TextElideMode.ElideNone)
        for key, (title, _) in GROUPS.items():
            self.categories.addItem(f"{title}  ({len(self.groups[key]):,})")
        self.paths = view(code=True, wrap=False)
        self.hint = label("", "muted", True)
        put(row(self, 12), self.categories, put(col(), self.hint, (self.paths, 1)))
        self.categories.currentRowChanged.connect(self.show_group)
        self.categories.setCurrentRow(1 if self.groups["changed"] else 0)

    def showEvent(self, event):
        super().showEvent(event)
        self.categories.setFixedWidth(self.categories.sizeHintForColumn(0) + 28)

    def show_group(self, index):
        if index < 0:
            return
        key = tuple(GROUPS)[index]
        title, hint = GROUPS[key]
        self.hint.setText(hint)
        self.paths.setAccessibleName(title)
        self.paths.setPlaceholderText(f"「{title}」沒有項目。")
        if key == "excluded":
            text = excluded_text(self.excluded)
        else:
            text = "\n".join(sorted(self.groups[key], key=path_key))
        self.paths.setPlainText(text)

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPlainTextEdit

from tracedesk.scope_report import ScopeReport, counts_text
from tracedesk.ui_kit import STYLE


def opened(qtbot, data):
    widget = ScopeReport(data)
    qtbot.addWidget(widget)
    widget.setStyleSheet(STYLE)
    widget.resize(760, 440)
    widget.show()
    return widget


def choose(qtbot, widget, title):
    menu = widget.categories
    (item,) = menu.findItems(title, Qt.MatchFlag.MatchStartsWith)
    qtbot.mouseClick(
        menu.viewport(), Qt.MouseButton.LeftButton, pos=menu.visualItemRect(item).center()
    )
    assert widget.paths.accessibleName() == title
    return widget.paths.toPlainText().splitlines()


def test_scope_categories_counts_and_paths(qtbot):
    data = dict(
        indexed=["app10.py", "app2.py", "helpers.py", "local.yml"],
        changed=["app10.py", "app2.py", "local.yml"],
        excluded={"logs/": "略過目錄", "file.csv": "自訂排除"},
        unindexed=["new.py", "postman.json"],
        dismissed=["postman.json"],
        ignored=["local.yml"],
        sent=["app10.py", "app2.py", "app2.py"],
    )
    widget = opened(qtbot, data)
    assert widget.paths.isReadOnly()
    assert widget.paths.toPlainText().splitlines() == ["app2.py", "app10.py", "local.yml"]
    assert choose(qtbot, widget, "送審差異") == ["app2.py", "app10.py"]
    assert "不含其他參考檔案" in widget.hint.text()
    assert choose(qtbot, widget, "記住並略過") == ["local.yml"]
    assert choose(qtbot, widget, "排除清單") == ["略過目錄   logs/", "自訂排除   file.csv"]
    assert choose(qtbot, widget, "尚未納入") == ["new.py"]
    assert choose(qtbot, widget, "不再詢問") == ["postman.json"]
    assert "helpers.py" in choose(qtbot, widget, "檔案索引")
    assert counts_text(data) == (
        "檔案索引 4  ·  有變更 3  ·  送審差異 2  ·  記住並略過 1  ·  排除清單 2"
        "  ·  尚未納入 1  ·  不再詢問 1"
    )
    assert data["unindexed"] == ["new.py", "postman.json"]


def test_long_paths_and_large_counts_are_visible(qtbot):
    path = "src/" + "folder/" * 50 + "Example.java"
    data = {"changed": [path], "indexed": [f"file{i}" for i in range(10000)]}
    widget = opened(qtbot, data)
    qtbot.waitUntil(widget.paths.horizontalScrollBar().isVisible)
    assert widget.width() == 760 and widget.height() == 440
    assert widget.paths.lineWrapMode() == QPlainTextEdit.LineWrapMode.NoWrap
    assert widget.paths.toPlainText() == path
    assert "10,000" in widget.categories.item(0).text() and "10,000" in counts_text(data)
    assert not widget.categories.horizontalScrollBar().isVisible()
    assert not widget.categories.verticalScrollBar().isVisible()


def test_empty_category_has_no_stale_paths(qtbot):
    widget = opened(qtbot, {"indexed": ["main.py"]})
    assert widget.paths.toPlainText() == "main.py"
    assert choose(qtbot, widget, "送審差異") == []
    assert "沒有項目" in widget.paths.placeholderText()

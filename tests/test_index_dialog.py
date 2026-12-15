from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from tracedesk.index_dialog import IndexDialog


def button(dialog, text):
    return next(b for b in dialog.findChildren(QPushButton) if b.text() == text)


def test_new_paths_sorted_scrollable_and_opt_in(qtbot):
    long_path = "src/" + "folder/" * 40 + "file.py"
    dialog = IndexDialog(None, iter(["root.txt", long_path, "src/10.py", "src/2.py", "root.txt"]))
    qtbot.addWidget(dialog)
    dialog.show()
    paths = dialog.files
    qtbot.waitUntil(lambda: paths.horizontalScrollBar().isVisible())
    assert not paths.wordWrap()
    assert [paths.item(i).text() for i in range(paths.count())] == [
        long_path,
        "src/2.py",
        "src/10.py",
        "root.txt",
    ]
    assert all(paths.item(i).checkState() == Qt.CheckState.Unchecked for i in range(paths.count()))
    assert not dialog.remember.isChecked()
    paths.item(1).setCheckState(Qt.CheckState.Checked)
    button(dialog, "確認並繼續").click()
    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.selected == {"src/2.py"}
    assert dialog.dismissed == set()


def test_remember_only_unchecked_paths(qtbot):
    dialog = IndexDialog(None, ["new.py", "test.py"])
    qtbot.addWidget(dialog)
    button(dialog, "全選").click()
    assert all(dialog.files.item(i).checkState() == Qt.CheckState.Checked for i in range(2))
    button(dialog, "取消全選").click()
    assert all(dialog.files.item(i).checkState() == Qt.CheckState.Unchecked for i in range(2))
    dialog.files.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.remember.setChecked(True)
    dialog.accept()
    assert dialog.selected == {"new.py"}
    assert dialog.dismissed == {"test.py"}


def test_cancel_does_not_apply_any_choice(qtbot):
    dialog = IndexDialog(None, ["a", "b"])
    qtbot.addWidget(dialog)
    dialog.files.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.remember.setChecked(True)
    button(dialog, "取消").click()
    assert dialog.result() == dialog.DialogCode.Rejected
    assert dialog.selected == dialog.dismissed == set()

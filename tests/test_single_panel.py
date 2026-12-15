from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QPushButton

from tracedesk.disputes import FIX
from tracedesk.panels import DisputePanel


@pytest.fixture
def review():
    items = [
        dict(
            level="阻擋",
            path="src/" + "long/" * 35 + "check.py",
            line=i,
            issue=f"問題 {i}",
            evidence="證據",
            fix="建議",
        )
        for i in range(1, 14)
    ]
    check = dict(role="邏輯審查", part=1, verdict="BLOCK", findings=items, resolved=["1.0.1"])
    return dict(number=1, checks=[check])


@pytest.mark.parametrize("note", ["", "已調整第三項"])
def test_single_review_emits_only_selected_key(qtbot, review, note):
    finished = []
    dialog = SimpleNamespace(finish=finished.append)
    scope = dict(kind="workspace", base="a" * 40, tip="b" * 40)
    panel = DisputePanel(dialog, review, dict(scope=scope))
    qtbot.addWidget(panel)
    panel.resize(760, 440)
    panel.show()
    qtbot.waitUntil(panel.isVisible)
    assert panel.minimumSizeHint().width() <= 760 and panel.width() <= 760
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == FIX)
    assert button.isVisible() and panel.rect().contains(button.geometry())
    assert not panel.pick.geometry().intersects(button.geometry())
    assert panel.pick.count() == 12
    panel.note.setPlainText("另一個問題的草稿")
    panel.pick.setCurrentIndex(1)
    assert panel.note.toPlainText() == ""
    panel.note.setPlainText(note)
    button.click()
    assert finished == ["dispute"]
    assert dialog.dispute == ("1.0.2", FIX, note)


def test_single_review_hidden_for_commit_range(qtbot, review):
    panel = DisputePanel(None, review, dict(scope=dict(kind="range")))
    qtbot.addWidget(panel)
    assert FIX not in [b.text() for b in panel.findChildren(QPushButton)]

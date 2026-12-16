"""Preview local, data-only rule templates without sending them to a model."""

import json
from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QComboBox, QFileDialog, QStackedWidget, QWidget

from .display_order import natural_key
from .files import Problem
from .rule_draft import validate_rule_fields
from .rule_editor import ProjectChecks, describe_rule
from .rule_library import RuleSelection, split_list
from .rule_store import all_rules, name_key, save_rules
from .ui_kit import btn, col, combo, info, label, put, row, view

MAX_BYTES = 1_500_000


def _no_duplicates(pairs):
    if len(pairs) != len(dict(pairs)):
        raise Problem("範本有重複的欄位名稱。")
    return dict(pairs)


def read_template(path):
    """Read only a bounded JSON list. No links, commands, assignments or project data."""
    try:
        if path.is_symlink() or not path.is_file():
            raise Problem("請選擇本機的規範範本檔案。")
        with path.open("rb") as fh:
            data = fh.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise Problem("範本過大，請拆成較小的檔案。")
        rules = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError, RecursionError) as exc:
        raise Problem("無法讀取範本，請確認檔案是 UTF-8 的 JSON 清單。") from exc
    if not isinstance(rules, list) or not 1 <= len(rules) <= 100:
        raise Problem("範本須包含 1 至 100 條規範。")
    out, seen = [], set()
    for number, rule in enumerate(rules, 1):
        try:
            fields = validate_rule_fields(rule)
        except Problem as exc:
            raise Problem(f"第 {number} 條規範有問題。{exc}") from exc
        key = name_key(fields)
        if key in seen:
            raise Problem(f"第 {number} 條規範和前面的分類及名稱重複。")
        seen.add(key)
        out.append(fields)
    return out


class TemplateDialog(RuleSelection):
    def __init__(self, parent, store, pid):
        super().__init__(parent, store, pid)
        self.setWindowTitle("從範本加入共用規範  ·  循跡")
        self.saved_ids = []
        self.stack = QStackedWidget()
        self.files = combo([])
        self.files.setAccessibleName("本機規範範本")
        self.files.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.browse = btn("選擇檔案", self.open_file)
        first = QWidget()
        put(
            col(first, 9),
            put(row(), (self.files, 1), self.browse),
            self.subtitle,
            self.actions,
            (split_list(self.tree, self.details), 1),
        )
        second = QWidget()
        self.projects = ProjectChecks(store, pid, {pid})
        self.preview_all = view()
        self.preview_all.setAccessibleName("所選規範完整清單")
        put(
            col(second, 10),
            label(
                "請核對規範內容與專案。確定加入後，勾選的專案會從下次審查起套用。取消全部專案勾選可僅存入規範庫。",
                "muted",
                True,
            ),
            (split_list(self.preview_all, self.projects), 1),
        )
        self.stack.addWidget(first)
        self.stack.addWidget(second)
        self.back = btn("上一步", self.choose)
        put(
            col(self, 10, 18),
            self.title,
            (self.stack, 1),
            put(row(), btn("取消", self.reject, "plain"), None, self.back, self.next),
        )
        self.choose()
        self.files.currentIndexChanged.connect(self.load)
        folder = store.folder / "rule-templates"
        try:
            paths = (
                sorted(folder.glob("*.json"), key=lambda p: natural_key(p.name))
                if not folder.is_symlink()
                else []
            )
        except OSError:
            paths = []
        with QSignalBlocker(self.files):
            for path in paths:
                self.add_path(path)
        self.load()

    def add_path(self, path):
        self.files.addItem(path.stem, str(path))

    def open_file(self):
        name, _ = QFileDialog.getOpenFileName(self, "選擇規範範本", "", "規範範本 (*.json)")
        if not name:
            return
        with QSignalBlocker(self.files):
            if self.files.findData(str(Path(name))) < 0:
                self.add_path(Path(name))
            self.files.setCurrentIndex(self.files.findData(str(Path(name))))
        self.load()

    def load(self):
        self.batch = []
        self.preview_all.clear()
        for key, tick in self.projects.projects.items():
            tick.setChecked(key == self.pid)
        self.show_rules([], selected=lambda _: False)
        raw = self.files.currentData()
        self.files.setToolTip(raw or "")
        if not raw:
            self.subtitle.setText("選擇本機 JSON 範本，預覽後才會加入。")
            self.details.setPlainText(
                "目前沒有本機範本。\n\n如果想直接貼上案例，請回規範庫選「從案例建立」。"
            )
            return
        try:
            rules = read_template(Path(raw))
        except Problem as exc:
            self.subtitle.setText("這份範本無法載入。")
            self.details.setPlainText(str(exc))
            return
        keys = {name_key(r) for r in all_rules(self.store)}
        fresh = [r for r in rules if name_key(r) not in keys]
        skipped = len(rules) - len(fresh)
        self.subtitle.setText(
            f"共 {len(rules)} 條，略過 {skipped} 條同分類同名規範。請點選名稱檢查內容，可按分類勾選。"
        )
        self.show_rules(fresh, selected=lambda _: True)
        if not fresh:
            self.details.setPlainText(
                "這份範本的規範都已存在，沒有覆寫任何內容。\n\n要在目前專案啟用，請回規範庫選「管理此專案套用」。"
            )

    def refresh_count(self):
        super().refresh_count()
        self.next.setEnabled(bool(self.tree.checked()))

    def choose(self):
        self.stack.setCurrentIndex(0)
        self.title.setText("選擇要加入的規範")
        self.title.setToolTip("")
        self.next.setText("選擇套用專案")
        self.back.hide()

    def advance(self):
        if self.stack.currentIndex() == 0:
            self.batch = self.tree.checked()
            if not self.batch:
                return
            self.preview_all.setPlainText(
                "\n\n────────────\n\n".join(describe_rule(r) for r in self.batch)
            )
            self.title.setText(f"確認加入 {len(self.batch)} 條共用規範")
            self.stack.setCurrentIndex(1)
            self.back.show()
            self.next.setText("確認加入")
            return
        try:
            self.saved_ids = save_rules(self.store, self.batch, self.projects.selected())
        except Problem as exc:
            info(self, exc)
            return
        self.accept()

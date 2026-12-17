"""Read-only results and timeline from the original run, never the current worktree."""

from collections import defaultdict
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea, QSizePolicy, QStackedWidget, QWidget

from .activity import compact
from .activity_format import comparison, event_text, position
from .brief import headline, selected_comparison
from .disputes import ACTION_STATES, WAITING, describe, item_level, items, unresolved
from .ui_kit import BLUE, GOLD, MINT, RED, Tick, btn, col, frame, label, line, put, row, view


@dataclass
class Evidence:
    status: str
    title: str
    conclusion: str
    role: str
    path: str
    line: int
    detail: str
    key: str = ""
    number: int = 0
    pending: bool = False

    @classmethod
    def completed(cls, records):
        first, last = records[0], records[-1]
        return cls(
            last["outcome"],
            first["title"],
            last["result"],
            first["role"],
            first["path"],
            first["line"],
            "\n\n".join(map(event_text, records)),
        )


def goals(result, rd):
    """Use item identity for decisions. Only group matching labels for presentation."""
    activity = result.get("activity", [])
    if not activity:
        return []
    trail = defaultdict(list)
    for event in activity:
        if event.get("attempt", 0) == rd.get("attempt", 0) and event.get("goal"):
            trail[event["goal"]].append(event)
    by_key = defaultdict(list)
    batches = {}
    entries = []
    for records in trail.values():
        first, last = records[0], records[-1]
        if first["stage"] == "初審":
            batches[first["role"], first["part"]] = records
        elif key := last.get("key"):
            by_key[key].extend(records)
        elif last["stage"] in ("補查引用", "補查實作") and last.get("outcome") in (
            "已排除",
            "查證受限",
        ):
            entries.append(Evidence.completed(records))

    rulings = defaultdict(list)
    for decision in result.get("rulings", []):
        rulings[decision.get("key")].append(decision)
    outstanding = unresolved(rd)
    for number, (key, check, finding) in enumerate(items(rd), 1):
        records = by_key[key]
        history = rulings[key]
        latest = history[-1] if history else None
        pending = key in outstanding
        if pending:
            status = WAITING if item_level(check, finding, latest) == WAITING else "需修正"
        else:
            status = latest["outcome"] if latest else "已處理"
        title = finding.get("question") or finding["issue"]
        if records and "attempt" in rd:
            title = records[0]["title"]
        summary = latest["reason"] if latest else finding["issue"]
        if summary == title:
            summary = finding["evidence"] or finding["fix"]
        detail = [f"第 {number} 項  ·  {check['role']}  ·  {position(finding) or '批次摘要'}"]
        if "attempt" not in rd:
            detail.append("初審未記錄目標，以下保留原審查意見。")
        elif batch := batches.get((check["role"], check.get("part"))):
            detail.append(
                f"初審　{batch[0]['stamp'][:19].replace('T', ' ')}　{batch[0].get('scope', '')}"
            )
        detail.append(finding["issue"])
        for field, caption in (("evidence", "依據"), ("question", "需確認"), ("fix", "建議")):
            if finding.get(field):
                detail.append(f"{caption}　{finding[field]}")
        detail.extend("\n" + event_text(record) for record in records)
        detail.extend("\n裁決　" + describe(decision) for decision in history)
        entries.append(
            Evidence(
                status,
                title,
                summary,
                check["role"],
                finding["path"],
                finding["line"],
                "\n".join(detail),
                key,
                number,
                pending,
            )
        )
    if not entries:
        entries.extend(
            Evidence.completed(batch) for batch in batches.values() if batch[-1]["outcome"]
        )
    grouped = defaultdict(list)
    for entry in sorted(entries, key=lambda e: (not e.pending, e.status != "需修正")):
        grouped[entry.title, entry.path, entry.status, entry.pending].append(entry)
    return list(grouped.values())


def technical_log(run, log):
    """Keep the full commit description once, followed by the timestamped messages."""
    scope = run["result"].get("scope", {})
    selected = scope.get("target_branch") or scope.get("pinned")
    if not run["result"].get("activity") and not selected:
        return log
    lines = []
    if run.get("target"):
        lines.append(f"原始快照　#{run['parent']} → #{run['target']}")
    if selected:
        pair = selected_comparison(scope, commits=False)
        lines.append("比對方向　" + pair if pair else "比較分支　" + scope["branch"])
    for field, caption in (("base", "起點提交"), ("end", "終點提交"), ("title", "基準")):
        if scope.get(field):
            lines.append(f"{caption}　{scope[field]}")
    if scope.get("kind") == "range" and scope.get("left") and scope.get("right"):
        pair = f"{scope['left']} → {scope['right']}"
        lines.append(pair)
        log = "\n".join(
            line[:11] + line[11:].removeprefix(pair + "  ·  ") for line in log.split("\n")
        )
    return "\n".join([*lines, "", log]).strip()


def timeline_text(run, rd):
    events = run["result"].get("activity", [])
    lines = []
    if run["request"]:
        lines.append("本次需求　" + run["request"])
    if not events:
        lines.append("未記錄目標。展開技術紀錄可查看原始訊息。")
    elif rd and "attempt" not in rd:
        lines.append("初審未記錄目標，以下為後續複核與裁決。")
    attempt = None
    for event in events:
        if attempt != event.get("attempt"):
            attempt = event.get("attempt")
            if attempt and attempt > 1:
                lines.append(f"重試　·　第 {attempt} 次執行")
        lines.append(event_text(event))
    return "\n\n".join(lines)


def paragraph(text, style=""):
    w = label(text, style, True)
    w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    w.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return w


class ActivityHistory(QWidget):
    def __init__(self, dialog, run, log):
        super().__init__()
        self.dialog = dialog
        result = run["result"]
        rd = (result.get("rounds") or [{}])[-1]
        self.groups = goals(result, rd)
        self.disputes = getattr(dialog, "disputes", None)
        self.changes = getattr(dialog, "changes", None)
        scope = getattr(dialog, "scope_report", None)
        context = comparison(result.get("scope"), branch=False)
        if "changes" in result:
            context += f"　　 {len(result['changes']):,} 個檔案變更"
        if scope:
            context += f"　　 索引 {len(scope.groups['indexed']):,} 檔"
        context_row = put(row(), (paragraph(context, "muted"), 1))
        if scope:
            put(
                context_row,
                btn("查看比對範圍", lambda: dialog.tabs.setCurrentWidget(scope), "link"),
            )
        banner = frame()
        count = len(unresolved(rd))
        title, message = run["state"], headline(run, rd)
        if count and title in ACTION_STATES:
            fixes = sum(e.status == "需修正" and e.pending for group in self.groups for e in group)
            title = f"審查已結束，{count} 則意見需要處理"
            if self.groups:
                message = (
                    f"{fixes} 則需修正，{count - fixes} 則待確認。每則意見保留各自的依據與裁決。"
                )
        elif title in ("失敗", "已停止", "中斷"):
            message = compact(result.get("error") or message, 95)
        if result.get("missing_pins"):
            message += f" 缺少 {len(result['missing_pins'])} 段鎖定原文，請查看技術詳情。"
        summary = put(col(None, 4), paragraph(title, "section"), paragraph(message, "muted"))
        banner_row = put(row(banner, 12, (16, 10, 16, 10)), summary)
        banner_row.setStretch(0, 1)
        if self.disputes:
            put(banner_row, btn("前往處理爭議", lambda: self.open_item(), "primary"))

        self.pages = QStackedWidget()
        self.cards = QScrollArea()
        self.cards.setWidgetResizable(True)
        self.cards.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        stack = col(content, 8)
        self.rows = [self.card(group) for group in self.groups]
        put(stack, *self.rows, None)
        self.cards.setWidget(content)
        self.pages.addWidget(self.cards)
        self.timeline = view(timeline_text(run, rd))
        self.pages.addWidget(self.timeline)
        self.technical = view(technical_log(run, log), True)
        self.pages.addWidget(self.technical)
        self.heading = label("", "section")
        self.only_pending = Tick("只顯示需處理項目")
        self.only_pending.toggled.connect(self.filter_rows)
        self.history = btn("執行歷程", style="link")
        self.history.setCheckable(True)
        self.history.setChecked(not self.groups)
        self.raw = btn("展開技術紀錄", style="link")
        self.raw.setCheckable(True)
        self.history.toggled.connect(self.show_page)
        self.raw.toggled.connect(self.show_page)
        self.show_page()
        put(
            col(self, 6),
            context_row,
            banner,
            put(row(), self.heading, None, self.only_pending, self.history),
            (self.pages, 1),
            line(),
            put(row(), self.raw, label("提交編號、對話 ID、各步驟時間與詳細訊息", "muted"), None),
        )

    def show_page(self):
        raw = self.raw.isChecked()
        history = self.history.isChecked()
        self.pages.setCurrentWidget(
            self.technical if raw else self.timeline if history else self.cards
        )
        self.heading.setText("技術紀錄" if raw else "執行歷程" if history else "查證目標與結果")
        self.only_pending.setVisible(
            not raw and not history and any(g[0].pending for g in self.groups)
        )
        self.history.setVisible(not raw and bool(self.groups))
        self.history.setText("返回查證目標" if history else "執行歷程")
        self.raw.setText("收合技術紀錄" if raw else "展開技術紀錄")

    def filter_rows(self, only):
        for widget, group in zip(self.rows, self.groups):
            widget.setVisible(not only or group[0].pending)

    def open_item(self, key=None):
        if key:
            self.disputes.pick.setCurrentIndex(self.disputes.pick.findData(key))
        self.dialog.tabs.setCurrentWidget(self.disputes)

    def open_file(self, path):
        self.changes.files.setCurrentRow(self.changes.paths.index(path))
        self.dialog.tabs.setCurrentWidget(self.changes)

    def card(self, group):
        item = group[0]
        card = frame()
        badge = label(item.status)
        ink, bg = {
            "需修正": (RED, "#422a27"),
            WAITING: (GOLD, "#3b3221"),
            "查證受限": (GOLD, "#3b3221"),
            "已排除": (MINT, "#193b32"),
            "通過": (MINT, "#193b32"),
        }.get(item.status, (BLUE, "#20323d"))
        badge.setStyleSheet(
            f"color:{ink}; background:{bg}; border-radius:6px; font-weight:700; padding:4px 9px;"
        )
        more = btn("展開 ›", style="plain")
        more.setCheckable(True)
        more.setAccessibleName("展開依據　" + item.title)
        summary = "　".join(dict.fromkeys(e.conclusion for e in group))
        place = item.path.rsplit("/", 1)[-1]
        if numbers := "、".join(dict.fromkeys(str(e.line) for e in group if e.line)):
            place += f"  ·  第 {numbers} 行"
        location = paragraph(compact(place, 60), "muted")
        location.setStyleSheet("color:" + BLUE)
        role = "、".join(dict.fromkeys(e.role for e in group))
        if item.key:
            role += f"  ·  {len(group)} 則意見"
        body = put(
            col(None, 4),
            paragraph(compact(item.title, 95), "section"),
            paragraph(compact(summary, 95)),
            put(row(), (location, 1), label(role, "muted")),
        )
        layout = put(
            col(card, 9, (14, 10, 10, 10)),
            put(row(None, 14), put(col(), badge, None), body, put(col(), more, None)),
        )
        evidence = QWidget()
        evidence.hide()
        put(layout, evidence)

        def toggle(expanded):
            more.setText("收合" if expanded else "展開 ›")
            if expanded and evidence.layout() is None:
                details = col(evidence, 6)
                for entry in group:
                    put(details, line())
                    links = put(row(), None)
                    if self.changes and entry.path in self.changes.paths:
                        put(
                            links,
                            btn("查看檔案差異", lambda e=entry: self.open_file(e.path), "link"),
                        )
                    if self.disputes and entry.key in self.disputes.options:
                        put(
                            links,
                            btn(
                                f"前往第 {entry.number} 項爭議",
                                lambda e=entry: self.open_item(e.key),
                                "link",
                            ),
                        )
                    text = view(entry.detail)
                    text.setAccessibleName("查證依據　" + entry.title)
                    text.setFixedHeight(min(220, max(100, 40 + 21 * entry.detail.count("\n"))))
                    put(details, links, text)
            evidence.setVisible(expanded)

        more.toggled.connect(toggle)
        return card

    def full_text(self):
        details = [e.detail for group in self.groups for e in group if e.key]
        return "\n\n".join(
            [
                "執行歷程",
                self.timeline.toPlainText(),
                *details,
                "技術紀錄",
                self.technical.toPlainText(),
            ]
        )

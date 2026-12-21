"""Static reference evidence from two already filtered snapshots. No filesystem reads."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from html import unescape

from .declarations import code_only, declarations
from .display_order import path_key
from .method_context import method_names

_TOKEN = re.compile(r"[\w$]+")
_CALL = re.compile(r"\s*(?:\?\.\s*)?\(")
_RUST_CALL = re.compile(r"\s*(?:::\s*<[^;{}()]{1,512}>\s*)?\(")
_METHOD_REF = re.compile(r"::\s*(?:<[^;{}()]*>\s*)?$")
_CTOR_REF = re.compile(r"\s*::\s*new\b")
_SIMPLE_ARGS = re.compile(r"\s*\(([\w$.\s,\[\]]*)\)")
DECLARATION, CALL, METHOD_REFERENCE, IDENTIFIER, TEXT, COMMAND = range(6)
_KINDS = (
    "宣告",
    "呼叫形式",
    "方法參照",
    "其他識別字",
    "文字命中（含註解或字串）",
    "命令或事件字串形式",
)
DISPATCHERS = ("invoke", "invokeMethod", "send", "sendSync", "emit", "dispatch", "request", "call")
_COMMAND_CALL = re.compile(
    r"\b(?:" + "|".join(DISPATCHERS) + r")\s*"
    r"(?:<[^;{}()]{1,256}>\s*)?(?P<open>\()\s*$"
)
_TRIVIA = re.compile(r"(?:\s|//[^\r\n]*|/\*.*?\*/)*+", re.S)
_JS = frozenset("js jsx mjs cjs ts tsx mts cts vue".split())
_LITERAL_SUFFIX = re.compile(r"""\+\s*(['"\x60])[\w$.:/-]+\1\s*[,)]""")
_CHANNEL = re.compile(r"[\w$]+(?:[-:./][\w$]+){1,8}")
_QUOTED = re.compile(r"""([\x60'"])([\w$.:/-]{2,128})\1""")
_SOURCE_NAME = re.compile(r"\b([A-Z][a-zA-Z0-9_$]+)\.(?:vue|tsx?|jsx?|java|kt|cs|py)\b")
_CODE = frozenset(
    "java kt kts py pyi pyw js jsx mjs cjs ts tsx mts cts vue cs go rs c cc cpp h hpp".split()
)
_MAX_PATHS = 10


def _methods(snapshot, path):
    source = snapshot.files.get(path, "")
    groups = defaultdict(list)
    for d in declarations(path, source):
        groups[d.name].append(source[d.start : d.end])
    return groups


def changed_names(old, new, paths):
    """Compare complete declarations including bodies, independent of hunk boundaries."""
    names = {}
    for path in paths:
        before, after = _methods(old, path), _methods(new, path)
        for name in (*before, *after):
            if before.get(name) != after.get(name):
                names[name] = None
    return list(names)


def plain_evidence(text):
    """Undo presentation escapes without turning backslashes into path separators."""
    return re.sub(r"\\([._\x60])", r"\1", unescape(text))


def search_hints(text):
    """Only interpret explicit identifiers, never arbitrary prose as a query or a path."""
    text = plain_evidence(text)
    names = method_names(text)
    for match in _QUOTED.finditer(text):
        word = match[2]
        if _TOKEN.fullmatch(word) or (
            _CHANNEL.fullmatch(word) and word.rsplit(".", 1)[-1].lower() not in _CODE
        ):
            names.append(word)
    names.extend(_SOURCE_NAME.findall(text))
    names.extend(re.findall(r"::([A-Za-z_$][A-Za-z0-9_$]*)", text))
    return list(dict.fromkeys(n for n in names if 2 <= len(n) <= 128))[:16]


def finding_names(old, new, finding, query=""):
    """Keep both spellings even when a replacement moved away from the reported line."""
    path = finding["path"]
    if not path:
        return []
    line = finding["line"]
    text = "\n".join(
        [
            query,
            *(
                finding.get(k, "")
                for k in ("reference_request", "evidence", "fix", "issue", "question", "action")
            ),
        ]
    )
    # Prefer the cited function over a neighbouring declaration at a stale line.
    words = dict.fromkeys(re.findall(r"[a-zA-Z_$][a-zA-Z0-9_$]*", text))
    words.update(dict.fromkeys(_TOKEN.findall(text)))
    versions = []
    focus = {}
    for snap in (new, old):
        src = snap.files.get(path, "")
        spans = list(declarations(path, src))
        versions.append(spans)
        lines = src.splitlines(True)
        point = sum(map(len, lines[: max(0, line - 1)]))
        end = point + (len(lines[line - 1]) if 1 <= line <= len(lines) else 0)
        for d in spans:
            if d.name in words or (d.start < end and d.end > point):
                focus[d.name] = None
    # Associate by proximity only to choose identifiers to search. Never assert a rename.
    for i, spans in enumerate(versions):
        other = {d.name for d in versions[1 - i]}
        missing = [d for d in spans if d.name not in other]
        if missing and (not focus or focus.keys() - {d.name for d in spans}):
            src = (new, old)[i].files.get(path, "")
            point = sum(map(len, src.splitlines(True)[: max(0, line - 1)]))
            closest = min(missing, key=lambda d: abs(d.name_start - point))
            focus[closest.name] = None
    # A router, barrel file or module export may contain no declarations at all.
    # Search both snapshots even if the cited implementation lives in a different language.
    hints = search_hints(text)
    cited = [n for n in words if n in focus]
    return list(dict.fromkeys([*hints, *cited, *focus]))


@dataclass
class Tally:
    counts: Counter = field(default_factory=Counter)
    examples: dict = field(default_factory=dict)
    repeats: list = field(default_factory=list)
    files: set = field(default_factory=set)
    arities: dict = field(default_factory=lambda: defaultdict(set))
    command_spans: dict = field(default_factory=dict)
    extended_names: int = 0

    def add(self, kind, path, match, source, code=None):
        if kind == TEXT and code is not None:
            arg = _command_argument(source, code, match.start(), match.end())
            if arg:
                opening, following = arg
                if source[following] in ",)":
                    kind = COMMAND
                    if len(self.command_spans) < _MAX_PATHS:
                        self.command_spans.setdefault(path, (opening, following + 1))
                elif path.rsplit(".", 1)[-1].lower() in _JS and _LITERAL_SUFFIX.match(
                    source, following
                ):
                    # A fixed nonempty suffix proves the name is different. A
                    # variable, empty suffix or other expression remains unknown.
                    self.extended_names += 1
        self.counts[kind] += 1
        self.files.add(path)
        # A simple argument count can surface a possible mismatch, never prove compatibility.
        # For nested arguments, generics, varargs, strings etc. leave it unknown.
        if path.lower().endswith(".java") and kind in (DECLARATION, CALL):
            params = _SIMPLE_ARGS.match(source, match.end())
            if params and "..." not in params[1]:
                self.arities[kind].add(1 + params[1].count(",") if params[1].strip() else 0)
        # Bound retained locations, not counts. Prefer different files over repeats.
        paths = self.examples.setdefault(kind, {})
        if kind == CALL and path in paths and len(self.repeats) < _MAX_PATHS:
            self.repeats.append((path, match.start()))
        if len(paths) < _MAX_PATHS:
            paths.setdefault(path, match.start())

    def summary(self):
        summary = "、".join(f"{self.counts[k]} 個{label}" for k, label in enumerate(_KINDS))
        if self.extended_names:
            summary += f"（文字命中有 {self.extended_names} 處為不同命令的固定前綴）"
        return summary


def _kind(code, pos, end, declared, rust=False):
    if pos in declared:
        return DECLARATION
    if code[pos].isspace():
        return TEXT
    if rust:
        if _RUST_CALL.match(code, end):
            return CALL
        if _METHOD_REF.search(code, max(0, pos - 200), pos):
            return METHOD_REFERENCE
        return IDENTIFIER
    if _METHOD_REF.search(code, max(0, pos - 200), pos) or _CTOR_REF.match(code, end):
        return METHOD_REFERENCE
    return CALL if _CALL.match(code, end) else IDENTIFIER


def _command_argument(text, code, start, end):
    # Locate the callee in masked code, then check the *raw* argument. Masking
    # alone would also skip adjacent strings and the contents of comments.
    if not (
        0 < start
        and end < len(text)
        and text[start - 1] in "'\"\x60"
        and text[end] == text[start - 1]
    ):
        return None
    call = _COMMAND_CALL.search(code, max(0, start - 350), start - 1)
    if not call or not _TRIVIA.fullmatch(text, call.end("open"), start - 1):
        return None
    following = _TRIVIA.match(text, end + 1).end()
    if following >= len(text) or code[following] != text[following]:
        return None
    return call.start("open"), following


def _scan(snap, names, check):
    result = {name: Tally() for name in names}
    channels = [name for name in names if _CHANNEL.fullmatch(name)]
    if channels:
        alternatives = "|".join(map(re.escape, sorted(channels, key=len, reverse=True)))
        tokens = re.compile(r"(?<![\w$.:/-])(?:" + alternatives + r")(?![\w$.:/-])")
    for path in sorted(snap.files, key=path_key):
        check()
        text = snap.files[path]
        if len(result) < 20 and not any(n in text for n in result):
            continue
        code = None
        is_code = path.rsplit(".", 1)[-1].lower() in _CODE
        rust = path.lower().endswith(".rs")
        for m in _TOKEN.finditer(text):
            if (tally := result.get(m[0])) is None:
                continue
            if not is_code:
                kind = TEXT
            else:
                if code is None:
                    code = code_only(path, text)
                    declared = {d.name_start for d in declarations(path, text, masked=code)}
                kind = _kind(code, m.start(), m.end(), declared, rust)
            tally.add(kind, path, m, text, code)
        if channels:
            for m in tokens.finditer(text):
                if is_code and code is None:
                    code = code_only(path, text)
                result[m[0]].add(TEXT, path, m, text, code)
    return result


def _example(src, pos, rust=False):
    left = max(src.rfind("\n", 0, pos) + 1, pos - 115)
    right = src.find("\n", pos, pos + 170)
    if rust and right >= 0 and src.count("(", pos, right) > src.count(")", pos, right):
        # Keep multiline parameter lists and calls visible without copying the whole body.
        right = src.find("\n", right + 1, pos + 390)
        while right >= 0 and src.count("(", pos, right) > src.count(")", pos, right):
            right = src.find("\n", right + 1, pos + 390)
        if right < 0:
            right = pos + 390
    return src[left : right if right >= 0 else pos + 170].strip()


@dataclass
class ReferenceSearch:
    """Examples are bounded. Counts always cover all the supplied files on each side."""

    snapshots: tuple
    results: tuple
    labels: tuple

    def command_quote(self, path, name, quote):
        """Bind the quote to the specific fixed command shown in this file."""
        start, end = self.results[1][name].command_spans[path]
        src = self.snapshots[1].files[path]
        # Another expression or example may be present on the same line.
        return any(
            start >= m.start() and src.startswith(quote, start - m.start())
            for m in re.finditer(re.escape(src[start:end]), quote)
        )

    @classmethod
    def collect(cls, old, new, names, *, labels=("改動前", "待審查版本"), check=lambda: None):
        names = list(
            dict.fromkeys(n for n in names if n and (_TOKEN.fullmatch(n) or _CHANNEL.fullmatch(n)))
        )
        sides = (old, new)
        stats = tuple(_scan(s, names, check) if names else {} for s in sides)
        return cls(sides, stats, labels)

    def select(self, names, check):
        """Share immutable counts between both roles and scan only new lookup identifiers."""
        unique = list(dict.fromkeys(names))
        missing = [n for n in unique if n not in self.results[0]]
        if missing:
            for snap, stats in zip(self.snapshots, self.results):
                stats.update(_scan(snap, missing, check))
        return ReferenceSearch(
            self.snapshots,
            tuple({n: stats[n] for n in unique} for stats in self.results),
            self.labels,
        )

    def locations(self, names):
        # Show possible residual uses first, including unchanged callers and same-file uses.
        for kind in (COMMAND, CALL, METHOD_REFERENCE, DECLARATION, IDENTIFIER, TEXT):
            for side in (1, 0):
                for name in names:
                    locations = self.results[side][name].examples.get(kind, {})
                    for path, offset in locations.items():
                        yield side, name, kind, path, offset
        for side in (1, 0):
            for name in names:
                for path, offset in self.results[side][name].repeats:
                    yield side, name, CALL, path, offset

    def paths(self, main):
        found = {}
        for _, _, kind, path, _ in self.locations(self.results[1]):
            if path != main and kind != TEXT:
                found[path] = None
                if len(found) == _MAX_PATHS:
                    break
        return list(found)

    def render(self, limit=12000, *, names=None, main=None, excerpts=None):
        before, after = self.results
        selected = list(before) if names is None else list(dict.fromkeys(names))
        if not selected or limit < 360:
            return ""
        header = "兩版引用查證　" + "、".join(
            f"{label} {len(snap.files)} 檔" for label, snap in zip(self.labels, self.snapshots)
        )
        header += (
            "（含宣告所在檔及未改動檔）。\n"
            "依完整識別字逐次統計，原文只節錄部分位置。呼叫形式與方法參照須核對接收者、參數和多載，"
            "不能把同名項目直接當成同一方法。零命中僅適用所列範圍，無法證明動態呼叫、外部使用或編譯結果。\n"
        )
        used = len(header)
        rows = [header]
        shown = []
        for name in selected:
            count = (
                f"  命中 {len(after[name].files - {main})} 個檔案（{self.labels[1]}主檔以外，含文字）"
                if main
                else ""
            )
            row = (
                f"{name}{count}\n  {self.labels[0]}　{before[name].summary()}\n"
                f"  {self.labels[1]}　{after[name].summary()}\n"
            )
            if used + len(row) > limit - 85:
                break
            used += len(row)
            shown.append(name)
            rows.append(row)
        if omitted := len(selected) - len(shown):
            notice = f"另有 {omitted} 個名稱未列出統計，不能視為零命中。\n"
            rows.append(notice)
            used += len(notice)
        for side, name, kind, path, pos in self.locations(shown):
            src = self.snapshots[side].files[path]
            label = self.labels[side]
            line = src.count("\n", 0, pos) + 1
            example = _example(src, pos, path.lower().endswith(".rs"))
            row = f"{label} · {name} · {_KINDS[kind]}　{path}:{line}\n{example}\n"
            if used + len(row) > limit:
                break
            rows.append(row)
            used += len(row)
            if excerpts is not None and kind in (DECLARATION, CALL, METHOD_REFERENCE, COMMAND):
                excerpts.setdefault((side, path), []).append((line, example, name, kind))
        return "".join(rows)


def finding_references(
    old,
    new,
    finding,
    *,
    limit=7000,
    labels=("改動前", "待審查版本"),
    extra_names=(),
    query="",
    check=lambda: None,
    excerpts=None,
):
    names = [*finding_names(old, new, finding, query), *extra_names]
    search = ReferenceSearch.collect(old, new, names, labels=labels, check=check)
    # A reference in documentation can coexist with zero matches in the named client tree.
    # Count only files actually searched, never infer coverage from a number in the note.
    detail = ""
    if names and query:
        roots = sorted({p.split("/", 1)[0] + "/" for p in new.files if "/" in p})
        for root in [r for r in roots if r in query][:3]:
            files = {p for p in new.files if p.startswith(root)}
            counts = "、".join(
                f"{name} {len(files & tally.files)}"
                for name, tally in list(search.results[1].items())[:12]
            )
            line = (
                f"{labels[1]} {root} 範圍內 {len(files)} 個已讀檔案，命中檔數（含文字）　{counts}\n"
            )
            if len(detail) + len(line) <= min(1200, limit // 4):
                detail += line
    report = search.render(limit - len(detail), main=finding["path"], excerpts=excerpts)
    return report + detail, search.paths(finding["path"])


def batch_references(old, new, chunks, check=lambda: None, *, index=None):
    """Scan each version once per review. Both reviewers get the same independent facts."""
    by_path = {}
    for paths, _ in chunks:
        for path in paths:
            if path not in by_path:
                check()
                by_path[path] = changed_names(old, new, [path])
    names = [name for values in by_path.values() for name in values]
    search = (index or ReferenceSearch.collect(old, new, [])).select(names, check)
    reports = []
    for paths, diff in chunks:
        # Large files can span multiple batches. Prefer identifiers visible in this hunk.
        visible = set(_TOKEN.findall(diff))
        selected = [name for path in paths for name in by_path[path]]
        selected.sort(key=lambda name: name not in visible)
        reports.append(search.render(names=selected))
    return reports

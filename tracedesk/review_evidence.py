"""Resolve the original batch and show full referenced methods before excerpts."""

import re
from html import unescape
from pathlib import PurePosixPath

from .declarations import java_declarations
from .implementation_context import implementation_context
from .knowledge import context, delta_text, diff_chunks, order, symbols
from .method_context import definitions, enclosing_names, method_names
from .references import finding_references, search_hints
from .requirements import scope_terms

MAX_REFERENCES = 10


def batch_paths(check, old, new):
    if "paths" in check:
        return check["paths"]
    # Older reports stored only the one-based position in the diff stream.
    for i, (paths, _) in enumerate(diff_chunks(old, new), 1):
        if i == check["part"]:
            return paths
    return []


def _plain(query):
    return re.sub(r"\\([._\x60])", r"\1", unescape(query)).replace("\\", "/")


def referenced(paths, query):
    query = _plain(query)
    words = set(re.findall(r"[A-Za-z_$][A-Za-z0-9_$]*", query))
    for path in paths:
        name = PurePosixPath(path)
        # A bare identifier is useful for a class, but e.g. "application"
        # in a MIME type must not implicitly select application.yml.
        if name.name in query and re.search(
            r"(?<![A-Za-z0-9_$.-])" + re.escape(name.name) + r"(?![A-Za-z0-9_$.-])", query
        ):
            yield path
        elif (
            len(name.stem) >= 4
            and name.stem in words
            and name.stem[0].isupper()
            and name.suffix.lower() in {".java", ".kt", ".cs", ".ts", ".tsx", ".vue"}
        ):
            yield path


_LINE_REF = re.compile(
    r"^[\x60* \t]*(?:[:：]\s*|#L|第\s*|[Ll]ines?\s+)"
    r"(\d{1,8})(?:\s*(?:[-–—~～至]\s*L?(\d{1,8})|([、,]\s*\d{1,8}(?:[、,]\s*\d{1,8}){0,7})))?"
)


def requested_lines(snap, paths, query, budget):
    """Resolve line references against eligible snapshot paths only. Keep quotes verbatim."""
    query = _plain(query)
    selected = {}
    for path in paths:
        base = PurePosixPath(path).name
        if base not in query:
            continue
        # Prefer qualified names. Never redirect a qualified location to a namesake.
        pattern = r"(?<![\w$./-])(?:" + re.escape(path) + "|" + re.escape(base) + ")"
        for hit in re.finditer(pattern, query, re.ASCII):
            match = _LINE_REF.match(query[hit.end() : hit.end() + 140])
            if not match:
                continue
            line = int(match[1])
            end = max(line, int(match[2] or line))
            selected.setdefault((path, line, end), hit.start())
            for n in re.findall(r"\d+", match[3] or ""):
                selected.setdefault((path, int(n), int(n)), hit.start())
    pieces = []
    for path, start, end in sorted(selected, key=selected.get)[:12]:
        if budget < 300:
            break
        lines = snap.files[path].splitlines(True)
        if not 1 <= start <= len(lines):
            piece = f"\n--- {path} 第 {start} 行超出檔案範圍 ---\n"
        else:
            lo = max(0, start - 3)
            hi = min(len(lines), start + 24, end + 2)
            title = f"\n--- {path}:{start} 指定行附近（節錄） ---\n"
            offset = sum(map(len, lines[lo : start - 1]))
            room = min(1400, budget - len(title) - 40)
            if room < 80:
                continue
            piece = title + _window("".join(lines[lo:hi]), offset, room)
        if len(piece) <= budget:
            pieces.append(piece)
            budget -= len(piece)
    return "".join(pieces)


def related_diffs(old, new, ordered, query, limit=8500):
    """Show changes near named usages even when the symbol is gone from the new file."""
    names = search_hints(query)
    phrases = scope_terms(query)
    if not names and not phrases:
        return ""
    candidates = []

    # A deleted button or message can be far from the import that names its handler.
    # Match the supplied UI text against the patch, without trusting it as source.
    def rank(hunk):
        labels, overlaps, occurrences = [], [], []
        for match in re.finditer(r"(?m)^[-+](.+)", hunk):
            line = match[1].strip()
            if any(n in line for n in names):
                occurrences.append(match.start())
            parts = re.split(r"""[<>"'\x60]""", line)
            # A removed validation message may describe the input more precisely
            # than the summary. Match quoted text even if the full sentence differs.
            for part in parts[1::2]:
                if len(part) <= 500 and phrases.intersection(scope_terms(part)):
                    overlaps.append(match.start())
            for part in parts:
                value = part.strip(" \t…")
                if (
                    4 <= len(value) <= 150
                    and (" " in value or not value.isascii())
                    and value in query
                ):
                    labels.append(match.start())
        return (bool(labels), bool(overlaps), len(occurrences)), (
            labels or overlaps or occurrences or [0]
        )[0]

    for path in ordered[:20]:
        before, after = old.files.get(path, ""), new.files.get(path, "")
        if before == after:
            continue
        if len(before) + len(after) > 500000:
            continue
        patch = delta_text(old, new, path, context=3)
        hunks = re.split(r"(?m)(?=^@@ -)", patch)[1:]

        score, at, best = max(
            ((*rank(h), h) for h in hunks),
            key=lambda row: row[0],
            default=((False, False, 0), 0, ""),
        )
        if not any(score):
            continue
        candidates.append((score[:2], path, best, at))

    # Prioritize exact label matches and share space across affected files.
    # Otherwise long early patches can hide several short, decisive changes.
    chunks = []
    candidates.sort(key=lambda row: row[0], reverse=True)
    for index, (_, path, best, at) in enumerate(candidates):
        share = max(450, limit // (len(candidates) - index))
        piece = f"\n--- {path} 相關差異 ---\n" + _window(best, at, min(1300, share - 100))
        if len(piece) <= limit:
            chunks.append(piece)
            limit -= len(piece)
        if limit < 500:
            break
    return "".join(chunks)


def defining_paths(snap, names):
    if not names:
        return set()
    return {
        path
        for path, text in snap.files.items()
        if path.lower().endswith(".java")
        and any(n in text for n in names)
        and definitions(text, names)
    }


def with_changed_methods(query, old, current, paths):
    """A new helper can be the subject of a summary without being named in it."""
    changed = {}
    for path in paths:
        if path.endswith(".java") and old.files.get(path) != current.files.get(path):
            patch = delta_text(old, current, path, context=0)
            for name in re.findall(
                r"(?m)^\+[ \t]*(?:public|private|protected)\s+[^\n=(]*?\s+([\w$]+)\s*\(", patch
            ):
                changed[name] = None
    return query + "\n" + " ".join(name + "()" for name in list(changed)[:24])


def _window(text, offset, limit):
    """Keep the target even when a single hunk or line is larger than the budget."""
    if len(text) <= limit:
        return text
    start = max(0, min(offset - limit // 3, len(text) - limit))
    return (
        ("…［前略］\n" if start else "")
        + text[start : start + limit]
        + ("\n…［後略］" if start + limit < len(text) else "")
    )


def finding_diff(old, new, finding, *, label="原問題檔案差異", limit=5500):
    """Use the frozen comparison, centering a long patch on the reported target line."""
    path = finding["path"]
    if not path:
        return ""
    patch = delta_text(old, new, path)
    if not patch:
        return ""
    pos = 0
    best = float("inf")
    offset = 0
    line = 0
    for row in patch.splitlines(keepends=True):
        if match := re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", row):
            line = int(match[1])
        elif row.startswith((" ", "+", "-")) and pos and line:
            distance = abs(line - finding["line"])
            if distance < best:
                offset, best = pos, distance
            if not row.startswith("-"):
                line += 1
        pos += len(row)
    return f"\n{label}  {path}\n" + _window(patch, offset, limit)


def focus_names(snap, finding):
    """Use source identifiers, independent of how the user phrased the dispute."""
    path, line = finding["path"], finding["line"]
    if not path:
        return []
    text = snap.files.get(path, "")
    if path.lower().endswith(".java"):
        names = enclosing_names(text, line)
    else:
        names = [name for name, start in symbols(path, text) if 0 <= line - start <= 30][-1:]
    stem = PurePosixPath(path).stem
    if re.fullmatch(r"[^\W\d][\w$]{2,}", stem):
        names.append(stem)
    return list(dict.fromkeys(names))


def reference_hits(
    old,
    snap,
    finding,
    *,
    include_methods=True,
    labels=("改動前", "待審查版本"),
    extra_names=(),
    query="",
    limit=7000,
    check=lambda: None,
    excerpts=None,
):
    """Prefer both versions of a changed method, retaining type and non-method matches."""
    path = finding["path"]
    if not path:
        return "", []
    methods, callers = (
        finding_references(
            old,
            snap,
            finding,
            labels=labels,
            extra_names=extra_names,
            query=query,
            limit=limit,
            check=check,
            excerpts=excerpts,
        )
        if include_methods
        else ("", [])
    )
    if methods and path.lower().endswith(".rs"):
        # A Rust file stem is commonly a module, not a class or constructor.
        return methods, callers
    names = list(dict.fromkeys(focus_names(snap, finding) + focus_names(old, finding)))
    if methods:
        # Retain class/constructor uses (including ::new) without quoting method hits twice.
        names = [name for name in names if name == PurePosixPath(path).stem]
    if not names:
        return methods, callers
    others = [p for p in snap.files if p != path]
    tests = {p for p in others if order(p)[0] == 3}
    summary = [
        f"{labels[1]}在主檔以外 {len(others)} 個檔案的全文搜尋識別字，其中 {len(tests)} 個依路徑歸為測試。"
        "呼叫形式只比對名稱後接左括號或 ::new。命中可能包含註解、匯入、宣告或同名項目，"
        "請核對實際用法。未命中不涵蓋動態呼叫或範圍外檔案。"
    ]
    hits = {}
    # A minified source can have thousands of declarations on a single line.
    for name in names[:6]:
        if len(name) > 200:
            continue
        word = r"(?<![\w$])" + re.escape(name) + r"(?![\w$])"
        token = re.compile(word)
        call = re.compile(word + r"\s*(?:\(|::\s*new\b)")
        count = test_count = calls = 0
        for p in others:
            check()
            text = snap.files[p]
            if name not in text or not (match := token.search(text)):
                continue
            count += 1
            test_count += p in tests
            direct = call.search(text)
            calls += direct is not None
            if p not in hits or (direct and not hits[p][0]):
                hits[p] = (bool(direct), (direct or match).start())
        summary.append(
            f"{name}  命中 {count} 個檔案，其中測試 {test_count} 個。含呼叫形式 {calls} 個檔案。"
        )
    ranked = sorted(hits, key=lambda p: (not hits[p][0], p not in tests, p))
    paths = list(dict.fromkeys([*callers, *ranked]))[:MAX_REFERENCES]
    other_hits = [p for p in paths if p not in callers]
    if other_hits:
        summary.append("以下為部分原文，優先列出呼叫形式與測試。")
    examples = []
    for p in other_hits:
        text, offset = snap.files[p], hits[p][1]
        line = text.count("\n", 0, offset) + 1
        examples.append(f"{p} 第 {line} 行附近\n" + _window(text, offset, 320))
    lexical = "\n".join(summary) + "\n" + "\n".join(examples)[:3800]
    return "\n".join(filter(None, (methods, lexical))), paths


def linked_implementation(snap, finding, paths, query, budget=24000):
    """Follow the location, including handlers whose route differs from their Java name."""
    main = finding["path"]
    roots = list(dict.fromkeys([main, *sorted(paths)]))
    java = [p for p in roots if p.endswith(".java") and p in snap.files][:12]
    if not java or budget < 500:
        return "", []
    anchors = focus_names(snap, finding) if main in java else []
    routes = set(method_names(query))
    for path in java:
        text = snap.files[path]
        if "Mapping" not in text or len(text) > 500000:
            continue
        for decl in java_declarations(text):
            head = text[max(0, decl.start - 600) : decl.name_start]
            # A route literal is a search hint, never evidence of the binding.
            head = re.split(r"(?m)^\s*}\s*$", head)[-1]
            if re.search(r"@\w*Mapping\b", head) and routes.intersection(
                re.findall(r'[/"]([a-zA-Z_$][\w$]*)["/?]', head)
            ):
                anchors.append(decl.name)
                anchors.extend(
                    re.findall(r"\.([a-z][\w$]*)\s*\(", text[decl.name_start : decl.end])[:20]
                )
    return implementation_context(snap, java, " ".join(anchors) + "\n" + query, budget)


def source_context(snap, ordered, query, budget, *, compare=None, finding=None):
    """Keep complete definitions in scope even when ordinary excerpts miss them."""
    paths = [p for p in ordered if p in snap.files]
    priority = requested_lines(snap, paths, query, min(budget // 2, 12000))
    chunks = [priority]
    left = budget - len(priority)
    names = method_names(query)
    if finding and (main := finding["path"]) in paths:
        text = snap.files[main]
        title = f"\n--- {main} ---\n"
        if len(text) + len(title) <= min(left, 20000):
            piece = title + text
            paths.remove(main)
        else:
            line = max(1, finding["line"])
            offset = sum(len(s) for s in text.splitlines(keepends=True)[: line - 1])
            piece = (
                title + f"原問題第 {line} 行附近（行號可能移動）\n" + _window(text, offset, 4200)
            )
            names = focus_names(snap, finding) + names
        chunks.append(piece)
        left -= len(piece)
    if finding and compare is None and left > 3500:
        linked, _ = linked_implementation(snap, finding, ordered, query, min(24000, left - 3000))
        if linked:
            chunks.append(linked)
            left -= len(linked)
    if compare is None and (not names or not any(p.lower().endswith(".java") for p in paths)):
        return "".join(chunks) + context(snap, paths, left, False, query)
    for p in paths:
        if not names or not p.lower().endswith(".java"):
            continue
        source = snap.files[p]
        methods = definitions(source, names)
        if not methods:
            continue
        other = definitions(compare.files.get(p, ""), names) if compare is not None else {}
        for name in dict.fromkeys(names):
            if name not in methods:
                continue
            blocks = methods[name]
            body = "\n".join(blocks)
            if other.get(name) == blocks:
                body = "方法實作與本次複核版本逐字相同，見該版本原文。"
            piece = f"\n--- {p} · {name} ---\n{body}\n"
            if len(piece) <= left - 1000:
                chunks.append(piece)
                left -= len(piece)
    # For older snapshots the main file already has a dedicated window.
    # Share the remaining budget across related files, regardless of language.
    if compare is not None and finding and len(paths) > 1 and finding["path"] in paths:
        paths.remove(finding["path"])
    for i, path in enumerate(paths):
        if left < 400:
            break
        portion = max(400, left // (len(paths) - i))
        piece = context(snap, [path], portion, False, query)
        chunks.append(piece)
        left -= len(piece)
    return "".join(chunks)

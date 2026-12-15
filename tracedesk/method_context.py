"""Locate requested Java method bodies in indexed source without executing project code."""

import html
import re
from collections.abc import Collection

_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_CALL = re.compile(r"\s*\(")
_ENTITY = re.compile(r"&#(?:[xX][A-Fa-f0-9]{1,6}|[0-9]{1,7});")
_CONTROL = {"if", "while", "do", "for", "try", "catch", "switch", "return", "throw", "new"}


def method_names(query: str) -> list[str]:
    """Find lowerCamelCase names even next to Chinese text, plus explicit calls."""
    query = _ENTITY.sub(lambda m: html.unescape(m[0]), query)
    found = {}
    for match in _WORD.finditer(query):
        name = match.group()
        if name in _CONTROL:
            continue
        if (name[0].islower() and not name.islower()) or _CALL.match(query, match.end()):
            found[name] = None
    return list(found)


# Mask non-code with same-length whitespace. Offsets still refer to original source,
# including comments, escaped quotes and braces inside JSON or Java text blocks.
_SKIP = re.compile(
    r"//[^\r\n]*|/\*.*?(?:\*/|\Z)"
    r'|"""(?:\\.|(?!""").)*?(?:"""|\Z)'
    r"""|"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'""",
    re.DOTALL,
)
_NAME = re.compile(r"(?<![\w$])([\w$]++)\s*+\(")
_BODY = re.compile(r"\s*(?:\[\s*\]\s*)*(?:throws\b[^;{}()]*)?\{")
_TYPE = re.compile(r"([\w$]+|[>\]])\s*$")
_CLASS = re.compile(r"\b(?:class|enum|record)\s+([\w$]+)[^;{}]*\{")
_NEW = re.compile(r"\bnew\s*(?:<|@)")


def _declarations(source: str, wanted: set[str] | None = None):
    """Yield names and half-open source spans of complete Java declarations."""
    code = _SKIP.sub(lambda m: " " * len(m.group()), source)
    classes = {m.end() - 1: m[1] for m in _CLASS.finditer(code)}
    owners = {}
    pairs = {}
    stack = []
    for delimiter in re.finditer(r"[(){}]", code):
        pos = delimiter.start()
        token = delimiter.group()
        if token in "({":
            if token == "(" and stack and stack[-1] in classes:
                owners[pos] = classes[stack[-1]]
            stack.append(pos)
        elif stack:
            opening = stack.pop()
            if (code[opening], token) in (("(", ")"), ("{", "}")):
                pairs[opening] = pos

    for match in _NAME.finditer(code):
        name = match[1]
        if name in _CONTROL or (wanted is not None and name not in wanted):
            continue
        close = pairs.get(match.end() - 1)
        if close is None or not (body := _BODY.match(code, close + 1)):
            continue
        end = pairs.get(body.end() - 1)
        if end is None:
            continue
        start = max(code.rfind(c, 0, match.start()) for c in ";{}") + 1
        prefix = code[start : match.start()]
        # Anonymous classes can also have explicit type arguments or type
        # annotations between 'new' and the constructor call.
        if _NEW.search(prefix):
            continue
        previous = _TYPE.search(prefix)
        # Package-private constructors have neither a modifier nor a return
        # type. Require the name of the immediately enclosing class in that case.
        if not previous:
            if owners.get(match.end() - 1) != name:
                continue
            if prefix.strip() and not prefix.lstrip().startswith("@"):
                continue
        elif previous[1] in _CONTROL or previous[1] == "record":
            continue
        start += len(prefix) - len(prefix.lstrip())
        yield name, start, end + 1


def enclosing_names(source: str, line: int) -> list[str]:
    """Return declaration names intersecting a one-based source line."""
    lines = source.splitlines(keepends=True)
    if not 1 <= line <= len(lines):
        return []
    first = sum(map(len, lines[: line - 1]))
    after = first + len(lines[line - 1])
    return list(
        dict.fromkeys(
            name for name, start, end in _declarations(source) if start < after and end > first
        )
    )


def definitions(source: str, names: Collection[str]) -> dict[str, list[str]]:
    """Return complete declarations (including overloads), never calls or partial bodies."""
    wanted = {name for name in names if name in source and name not in _CONTROL}
    if not wanted:
        return {}
    result = {}
    for name, start, end in _declarations(source, wanted):
        result.setdefault(name, []).append(source[start:end])
    return result

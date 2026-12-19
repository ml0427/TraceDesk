"""Locate requested Java method bodies in indexed source without executing project code."""

import html
import re
from collections.abc import Collection

from .declarations import java_declarations

_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_CALL = re.compile(r"\s*\(")
_ENTITY = re.compile(r"&#(?:[xX][A-Fa-f0-9]{1,6}|[0-9]{1,7});")
_CONTROL = {"if", "while", "do", "for", "try", "catch", "switch", "return", "throw", "new"}
_VISIBILITY = re.compile(r"\s*\(\s*(?:super|self|crate|in\b[^()]*)\s*\)")


def method_names(query: str) -> list[str]:
    """Find lowerCamelCase and snake_case names next to Chinese text, plus explicit calls."""
    query = _ENTITY.sub(lambda m: html.unescape(m[0]), query)
    found = {}
    for match in _WORD.finditer(query):
        name = match.group()
        if name in _CONTROL or (name == "pub" and _VISIBILITY.match(query, match.end())):
            continue
        if (name[0].islower() and (not name.islower() or "_" in name)) or _CALL.match(
            query, match.end()
        ):
            found[name] = None
    return list(found)


def _declarations(source: str, wanted: set[str] | None = None):
    for decl in java_declarations(source, wanted):
        if source[decl.end - 1] == "}":
            yield decl.name, decl.start, decl.end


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

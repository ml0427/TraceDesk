"""Find complete declaration spans without compiling or running project code."""

import ast
import io
import re
import tokenize
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Declaration:
    name: str
    start: int
    name_start: int
    end: int


_JS = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts", "vue"}
_PY = {"py", "pyi", "pyw"}
_SKIP = re.compile(
    r"//[^\r\n]*|/\*.*?(?:\*/|\Z)"
    r'|"""(?:\\.|(?!"""|\\).)*+(?:"""|\Z)'
    r"""|"(?:\\.|[^"\\\r\n])*+(?:"|(?=[\r\n]|\Z))"""
    r"""|'(?:\\.|[^'\\\r\n])*+(?:'|(?=[\r\n]|\Z))"""
    r"|\x60(?:\\.|[^\x60\\])*+(?:\x60|\Z)",
    re.DOTALL,
)
_NON_NEWLINE = re.compile(r"[^\r\n]")
_DEF = re.compile(r"(?:async\s+)?def\s+(\w+)")


def _mask(text):
    return _NON_NEWLINE.sub(" ", text)


def _lines(source):
    return [0, *(m.end() for m in re.finditer("\n", source))]


def _f_string(text):
    """Python 3.11 tokenizes an f-string as one token. Recover its AST expressions."""
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError, RecursionError):
        return _mask(text)
    data = text.encode()
    lines = [0, *(m.end() for m in re.finditer(b"\n", data))]
    spans = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FormattedValue):
            value = node.value
            spans.append(
                (
                    lines[value.lineno - 1] + value.col_offset,
                    lines[value.end_lineno - 1] + value.end_col_offset,
                )
            )
    parts, last = [], 0
    for start, end in sorted(spans):
        if start >= last:
            parts.extend([_mask(data[last:start].decode()), _python_code(data[start:end].decode())])
            last = end
    return "".join(parts) + _mask(data[last:].decode())


def _python_code(source):
    lines = _lines(source)
    parts = []
    last = 0
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type in (tokenize.STRING, tokenize.COMMENT):
                start = lines[token.start[0] - 1] + token.start[1]
                end = lines[token.end[0] - 1] + token.end[1]
                token_text = source[start:end]
                mask = _f_string if token_text.lower().startswith(("f", "rf")) else _mask
                parts.extend([source[last:start], mask(token_text)])
                last = end
    except (tokenize.TokenError, SyntaxError):
        return "".join(parts) + _mask(source[last:])
    return "".join(parts) + source[last:]


_DOLLAR = re.compile(r"\\.|\$\{([^{}]*)\}", re.DOTALL)
_RAW_DOLLAR = re.compile(r"\$\{([^{}]*)\}")
_VUE = re.compile(
    r"<!--.*?(?:-->|\Z)|<style\b[^>]*>.*?(?:</style\s*>|\Z)"
    r"|<script\b[^>]*>(.*?)(?:</script\s*>|\Z)"
    r"""|(?:^|\s)(?:v-|[@:])[\w:.$-]*\s*=\s*(?:"([^"]*)"|'([^']*)')"""
    r"""|=\s*(?:"[^"]*"|'[^']*')|\{\{([^{}]*)\}\}""",
    re.DOTALL | re.IGNORECASE,
)


def _expressions(text, pattern, render):
    parts, last = [], 0
    for match in pattern.finditer(text):
        if match.lastindex:
            start, end = match.span(match.lastindex)
            parts.extend([_mask(text[last:start]), render(text[start:end])])
            last = end
    return "".join(parts) + _mask(text[last:])


def code_only(path: str, source: str) -> str:
    """Mask comments and strings without moving line endings or character offsets."""
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "rs":
        return _rust_code(source)
    if ext in _PY:
        return _python_code(source)
    if ext == "vue":
        return _expressions(source, _VUE, lambda expr: code_only(".js", expr))

    def mask_token(match):
        text = match[0]
        if "${" in text and (
            (ext in _JS and text.startswith("\x60"))
            or (ext in ("kt", "kts") and text.startswith('"'))
        ):
            pattern = _RAW_DOLLAR if text.startswith('"""') else _DOLLAR
            return _expressions(text, pattern, lambda expr: _SKIP.sub(lambda m: _mask(m[0]), expr))
        return _mask(text)

    return _SKIP.sub(mask_token, source)


def _python(source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return
    lines = _lines(source)
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for node in sorted(nodes, key=lambda n: n.lineno):
        start = lines[node.lineno - 1] + node.col_offset
        match = _DEF.match(source, start)
        if not match:
            continue
        if node.decorator_list:
            start = lines[node.decorator_list[0].lineno - 1] + node.col_offset
        # AST columns count UTF-8 bytes, not Python string positions.
        pos = lines[node.end_lineno - 1]
        line = source[pos : pos + node.end_col_offset]
        end = pos + len(line.encode()[: node.end_col_offset].decode())
        yield Declaration(match[1], start, match.start(1), end)


def _pairs(code):
    stack = []
    pairs = {}
    expected = {")": "(", "}": "{", "]": "["}
    for token in re.finditer(r"[(){}\[\]]", code):
        if token[0] not in expected:
            stack.append(token.start())
        elif stack:
            opening = stack.pop()
            if code[opening] == expected[token[0]]:
                pairs[opening] = token.start()
    return pairs


_CONTROL = {"if", "while", "do", "for", "try", "catch", "switch", "return", "throw", "new"}
_PART = re.compile(r"(?<![\w$])([\w$]++)\s*+\(|[;{}(=]")
_BODY = re.compile(r"\s*(?:\[\s*\]\s*)*(?:throws\b[^;{}()]*)?([;{])")
_TYPE = re.compile(r"(?<![\w$])([\w$]++)\Z|([>\]])\Z")
_CLASS = re.compile(r"\b(?:class|interface|enum|record)\s+([\w$]+)")
_NEW = re.compile(r"\bnew\s*(?:<|@)")


def java_declarations(source, wanted=None, *, masked=None):
    """Keep declarations verbatim, including annotations and overloads."""
    code = code_only(".java", source) if masked is None else masked
    pairs = _pairs(code)
    owners = []
    start = pos = 0
    assigned = False
    while part := _PART.search(code, pos):
        pos = part.end()
        if part[0] == "=":
            # Field initializers such as builder.<T>load() are calls.
            assigned = True
            continue
        if part[0] in (";", "{", "}"):
            if part[0] == "{":
                owner = _CLASS.search(code, start, part.start())
                owners.append(owner[1] if owner else None)
            elif part[0] == "}" and owners:
                owners.pop()
            start = pos
            assigned = False
            continue

        # Skip balanced arguments, including nested calls and annotation arrays.
        close = pairs.get(pos - 1)
        if close is None:
            continue
        pos = close + 1
        name = part[1]
        if assigned or not name or name in _CONTROL or (wanted is not None and name not in wanted):
            continue
        if not (body := _BODY.match(code, pos)):
            continue
        owner = owners[-1] if owners else None
        if body[1] == ";":
            if not owner:
                continue
            end = body.end()
        else:
            closing = pairs.get(body.end() - 1)
            if closing is None:
                continue
            end = closing + 1
        prefix = code[start : part.start()]
        if _NEW.search(prefix):
            continue
        previous = _TYPE.search(prefix.rstrip())
        if not previous:
            if owner != name or (prefix.strip() and not prefix.lstrip().startswith("@")):
                continue
        elif previous[1] in _CONTROL or previous[1] == "record":
            continue
        first = start + len(prefix) - len(prefix.lstrip())
        yield Declaration(name, first, part.start(), end)


# Only accept explicit declarations or method heads at statement/member boundaries.
_START = r"(?:^|(?<=[;{},]))[ \t]*+(?P<start>"
_GENERIC = r"(?:<[^<>{}();\n]{1,256}>\s*)?"
_JS_HEAD = re.compile(
    _START + r"(?:(?:export|default|private|protected|public|static|override|async|get|set)\s+)*"
    r"(?:(?:const|let|var)\s+)?(?:function\b\s*+(?:\*\s*)?)?"
    r"(?P<name>[\w$]++)\s*)"
    r"(?:(?P<bind>[:=])\s*(?:async\s+)?(?P<fn>function\b\s*)?)?"
    + _GENERIC
    + r"(?P<param>\(|[\w$]++(?=\s*=>))",
    re.MULTILINE,
)
_KT_HEAD = re.compile(
    _START + r"(?:(?:public|private|protected|internal|inline|open|override|suspend|operator)\s+)*"
    r"fun\s+" + _GENERIC + r"(?:[\w$.]+\.)?(?P<name>[\w$]++)\s*)\(",
    re.MULTILINE,
)
_TAIL = re.compile(r"\s*+(?::\s*+[\w$.<>,?|& \t\[\]]{1,256}+\s*+)?(=>|=|\{)")
_END = re.compile(r"[\n\r;(){}\[\],]")
_SPACE = re.compile(r"\s*")


def _expression_end(source, code, pos, pairs):
    start = pos
    while delimiter := _END.search(code, pos):
        pos = delimiter.start()
        if delimiter[0] not in "({[":
            return start + len(source[start:pos].rstrip())
        if pos not in pairs:
            return None
        pos = pairs[pos] + 1
    return start + len(source[start:].rstrip())


def _script(source, ext, code):
    pairs = _pairs(code)
    kotlin = ext in ("kt", "kts")
    for match in (_KT_HEAD if kotlin else _JS_HEAD).finditer(code):
        name = match["name"]
        if name in _CONTROL or name in ("function", "with"):
            continue
        pos = match.end()
        if code[pos - 1] == "(":
            if pos - 1 not in pairs:
                continue
            pos = pairs[pos - 1] + 1
        tail = _TAIL.match(code, pos)
        if not tail:
            continue
        if kotlin:
            if tail[1] == "=>":
                continue
        elif match["bind"] and not match["fn"]:
            if tail[1] != "=>":
                continue
        elif tail[1] != "{":
            continue
        pos = tail.end() - 1
        if tail[1] != "{":
            pos = _SPACE.match(code, tail.end()).end()
        if code[pos : pos + 1] == "{":
            if pos not in pairs:
                continue
            end = pairs[pos] + 1
        else:
            end = _expression_end(source, code, tail.end(), pairs)
            if not end or end <= tail.end():
                continue
        yield Declaration(name, match.start("start"), match.start("name"), end)


# Rust lifetimes are not character literals. Raw strings may contain quotes and
# braces, and nested block comments may contain apparent function definitions.
_RUST_TOKEN = re.compile(
    r'//[^\n]*|/\*|(?:br|cr|r)(#{0,255})"|"(?:\\.|[^"\\])*+(?:"|\Z)'
    r"|'(?:\\(?:x[\da-fA-F]{2}|u\{[\da-fA-F_]+\}|.)|[^'\\\n])'",
    re.DOTALL,
)
_RUST_COMMENT = re.compile(r"/\*|\*/")
_RUST_FN = re.compile(
    r"\b(?:pub(?:\s*\([^()]*\))?\s+)?(?:const\s+)?(?:async\s+)?"
    r"(?:unsafe\s+)?(?:extern\s+)?fn\s+(?:r#)?([^\W\d]\w*)\s*(?=[<(])"
)
_RUST_BOUNDARY = re.compile(r"[(){}\[\];<>]")


def _rust_code(source):
    pieces, pos = [], 0
    while token := _RUST_TOKEN.search(source, pos):
        start, end = token.span()
        if token[0] == "/*":
            depth = 1
            for marker in _RUST_COMMENT.finditer(source, end):
                depth += 1 if marker[0] == "/*" else -1
                if not depth:
                    end = marker.end()
                    break
            else:
                end = len(source)
        elif token[1] is not None:
            closing = '"' + token[1]
            offset = source.find(closing, end)
            end = len(source) if offset < 0 else offset + len(closing)
        pieces.extend((source[pos:start], _mask(source[start:end])))
        pos = end
    return "".join(pieces) + source[pos:]


def _rust(code):
    pairs = _pairs(code)
    for match in _RUST_FN.finditer(code):
        # Skip generic constraints, nested argument lists and array lengths.
        pos, depth, params = match.end(), 0, False
        while token := _RUST_BOUNDARY.search(code, pos):
            at = token.start()
            pos = token.end()
            if token[0] == "<":
                depth += 1
            elif token[0] == ">":
                if code[at - 1] != "-":
                    depth = max(0, depth - 1)
            elif token[0] in "([{":
                if at not in pairs:
                    break
                pos = pairs[at] + 1
                if not depth and token[0] == "(":
                    params = True
                if not depth and token[0] == "{":
                    if params:
                        yield Declaration(match[1], match.start(), match.start(1), pos)
                    break
            else:
                if token[0] == ";" and params and not depth:
                    yield Declaration(match[1], match.start(), match.start(1), pos)
                break


def declarations(path: str, source: str, *, masked: str | None = None):
    """Yield complete declarations in source order using half-open character offsets."""
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "java":
        yield from java_declarations(source, masked=masked)
    elif ext == "rs":
        yield from _rust(code_only(path, source) if masked is None else masked)
    elif ext in _PY:
        yield from _python(source)
    elif ext in _JS or ext in ("kt", "kts"):
        yield from _script(source, ext, code_only(path, source) if masked is None else masked)

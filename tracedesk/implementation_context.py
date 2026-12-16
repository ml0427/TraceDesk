"""Bounded Java implementation evidence from the caller's approved snapshot."""

import re
from collections import defaultdict, deque
from dataclasses import dataclass

from .declarations import _pairs, code_only, java_declarations

_TYPE = re.compile(r"\b(?:class|record|interface)\s+([A-Z][\w$]*)")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_VARIABLE = re.compile(
    r"(?<![\w@])([A-Z][\w$]*)(?:\s*<[^;{}()]{1,180}>)?(?:\s*\[\s*\])?\s+([a-z_$][\w$]*)\b(?!\s*\()"
)
_CALL = re.compile(r"(?<![\w$.@])(?:this\.)?(?:([\w$]+)\s*\.\s*)?([a-z][\w$]*)\s*\(")
_ACCESSOR = re.compile(r"(?:get|set|is)[A-Z]")
_IMPLEMENTS = re.compile(r"\bimplements\s+([^;{}]{1,360})")
_MEMBER = re.compile(r"[({;]")


@dataclass(frozen=True)
class _Type:
    name: str
    start: int
    opening: int
    end: int


def _members(code, pairs, start, end):
    """Skip complete methods and nested types, retaining field annotations and arrays."""
    pos = start
    while match := _MEMBER.search(code, pos, end):
        i = match.start()
        if code[i] == ";":
            yield start, i + 1
            pos = start = i + 1
        elif i not in pairs:
            return
        else:
            pos = pairs[i] + 1
            if code[i] == "{":
                start = pos


class _Source:
    def __init__(self, path, text):
        self.path, self.text = path, text
        self.code = code_only(path, text)
        self.pairs = _pairs(self.code)
        package = re.search(r"\bpackage\s+([\w$.]+)\s*;", self.code)
        self.package = package[1] if package else ""
        self.imports = {
            name.rsplit(".", 1)[-1]: name
            for name in re.findall(r"\bimport\s+(?:static\s+)?([\w$.]+)\s*;", self.code)
        }
        self.qualifiers = defaultdict(set)
        for outer, inner in re.findall(r"\b([A-Z][\w$]*)\.([A-Z][\w$]*)\b", self.code):
            self.qualifiers[inner].add(outer)
        self.types = []
        for head in _TYPE.finditer(self.code):
            pos = head.end()
            while match := _MEMBER.search(self.code, pos):
                i = match.start()
                if i not in self.pairs:
                    break
                if self.code[i] == "{":
                    start = max(self.code.rfind(c, 0, head.start()) for c in ";{}") + 1
                    self.types.append(_Type(head[1], start, i, self.pairs[i] + 1))
                    break
                pos = self.pairs[i] + 1
        self.methods = [
            d for d in java_declarations(text, masked=self.code) if self.code[d.end - 1] == "}"
        ]

    def owner(self, offset):
        return next((t for t in reversed(self.types) if t.opening < offset < t.end), None)

    def fields(self, owner):
        return _members(self.code, self.pairs, owner.opening + 1, owner.end - 1)

    def implementations(self, owner, name):
        return [d for d in self.methods if d.name == name and self.owner(d.name_start) == owner]

    def split_method(self, method):
        start = self.code.index("(", method.name_start)
        end = self.pairs[start]
        return self.code[start + 1 : end], self.code[end + 1 : method.end]

    def parameter_evidence(self, owner):
        # Avoid copying sibling DTOs, unrelated methods, and static constants.
        fields = []
        for start, end in self.fields(owner):
            field = self.code[start:end]
            if not re.search(r"\bstatic\b", field):
                fields.append((start, end))
        if fields or "record" in self.code[owner.start : owner.opening]:
            yield owner.start, owner.opening + 1
            yield from sorted(fields, key=lambda pair: "@" not in self.code[slice(*pair)])


class _Index:
    def __init__(self, files):
        self.files = {p: t for p, t in files.items() if p.lower().endswith(".java")}
        self.cache = {}
        self.left = 2_000_000
        self.candidates = {}
        self.implementations = {}

    def get(self, path):
        if path not in self.cache:
            text = self.files.get(path)
            if not text or len(text) > min(500_000, self.left) or len(self.cache) >= 48:
                return None
            self.left -= len(text)
            self.cache[path] = _Source(path, text)
        return self.cache[path]

    def resolve(self, name, origin):
        # Most files do not even contain the requested identifier. Use a fast substring
        # filter first; confirm real declarations on masked source, not on this rough pass.
        if name not in self.candidates:
            if len(self.candidates) >= 40 or len(name) > 150:
                return None
            pattern = re.compile(r"(?:class|record|interface)\s+" + re.escape(name) + r"\b")
            self.candidates[name] = [
                path for path, text in self.files.items() if name in text and pattern.search(text)
            ]
        paths = self.candidates[name]
        if not paths or len(paths) > 8:
            return None
        matches = []
        for path in sorted(paths):
            source = self.get(path)
            if not source:
                return None
            for owner in source.types:
                if owner.name == name:
                    matches.append((source, owner))
        # Never substitute a different nested type for one absent from this snapshot.
        qualifiers = origin.qualifiers.get(name)
        if qualifiers:
            matches = [
                (source, owner)
                for source, owner in matches
                if (outer := source.owner(owner.opening)) and outer.name in qualifiers
            ]
        if imported := origin.imports.get(name):
            matches = [
                (source, owner)
                for source, owner in matches
                if not source.package or imported.startswith(source.package + ".")
            ]
        return matches[0] if len(matches) == 1 else None

    def implementor(self, source, interface):
        """One indexed direct implementation is a candidate, not proof of runtime binding."""
        key = (source.path, interface.start)
        if key not in self.implementations:
            matches = []
            for path, text in self.files.items():
                if "implements" not in text or interface.name not in text:
                    continue
                candidate = self.get(path)
                if not candidate:
                    return None
                for owner in candidate.types:
                    header = candidate.code[owner.start : owner.opening]
                    if (
                        (clause := _IMPLEMENTS.search(header))
                        and any(
                            part.strip().split("<")[0].rsplit(".", 1)[-1] == interface.name
                            for part in clause[1].split(",")
                        )
                        and self.resolve(interface.name, candidate) == (source, interface)
                    ):
                        matches.append((candidate, owner))
            self.implementations[key] = matches[0] if len(matches) == 1 else None
        return self.implementations[key]


def _callees(index, source, method, query):
    owner = source.owner(method.name_start)
    if not owner:
        return
    code = source.code[method.name_start : method.end]
    receivers = defaultdict(set)
    for fragment in [code, *(source.code[a:b] for a, b in source.fields(owner))]:
        for name, variable in _VARIABLE.findall(fragment):
            receivers[variable].add(name)
    calls = list(dict.fromkeys(_CALL.findall(source.split_method(method)[1])))
    calls.sort(key=lambda call: (call[1] not in query, bool(_ACCESSOR.match(call[1]))))
    for receiver, name in calls[:24]:
        if receiver in ("", "this"):
            target, cls = source, owner
        else:
            candidates = {receiver} if receiver[0].isupper() else receivers[receiver]
            if len(candidates) != 1:
                continue
            match = index.resolve(next(iter(candidates)), source)
            if not match:
                continue
            target, cls = match
        via = None
        found = target.implementations(cls, name)
        if not found and "interface" in target.code[cls.start : cls.opening]:
            if concrete := index.implementor(target, cls):
                via = target, cls
                target, cls = concrete
                found = target.implementations(cls, name)
        if len(found) == 1:
            yield target, found[0], via


def implementation_context(snap, paths, query, budget=18000):
    """Return only emitted paths. Never infer ownership from a global method-name hit."""
    roots = list(dict.fromkeys(p for p in paths if p.lower().endswith(".java")))[:12]
    if not roots or budget < 80:
        return "", []
    index = _Index(snap.files)
    words = {word: i for i, word in enumerate(dict.fromkeys(_IDENT.findall(query[:60000])))}
    queue = deque()
    for path in roots:
        source = index.get(path)
        if not source:
            continue
        ranked = []
        for method in source.methods:
            code = source.code[method.start : method.end]
            if method.name in words:
                rank = 0
            elif any(name in words for _, name in _CALL.findall(code)):
                rank = 1
            elif any(
                name in words for name, _ in _VARIABLE.findall(source.split_method(method)[0])
            ):
                rank = 2
            elif len(source.methods) == 1 and path == roots[0]:
                rank = 3
            else:
                continue
            ranked.append((rank, method))
        if ranked:
            best = min(rank for rank, _ in ranked)
            choices = [d for rank, d in ranked if rank == best]
            choices.sort(key=lambda d: words.get(d.name, len(words)))
            queue.extend((source, d, 0) for d in choices[:4])

    seen, types, methods = set(), {}, {}
    while queue and len(seen) < 32:
        source, method, depth = queue.popleft()
        key = (source.path, method.start)
        if key in seen:
            continue
        seen.add(key)
        # Keep parameter types ahead of helpers and internal local variables. Local
        # variables contribute only when their type was explicitly requested.
        arguments, body = source.split_method(method)
        params = _VARIABLE.findall(arguments)
        local = _VARIABLE.findall(body)
        wanted = [(name, variable) for name, variable in local if name in words]
        for name, variable in list(dict.fromkeys(params + wanted))[:16]:
            if match := index.resolve(name, source):
                target, owner = match
                priority = ((name, variable) not in params, name not in words, depth)
                prev = types.get((target.path, owner.start))
                if not prev or priority < prev[0]:
                    types[target.path, owner.start] = (priority, target, owner)
        if depth < 2:
            for target, child, via in _callees(index, source, method, words):
                if (target.path, child.start) == key:
                    continue
                trivial = _ACCESSOR.match(child.name) and not _CALL.search(
                    target.split_method(child)[1]
                )
                priority = (bool(trivial), child.name not in words, depth)
                methods.setdefault((target.path, child.start), (priority, target, child, via))
                queue.append((target, child, depth + 1))

    chunks, hits = [], []

    def excerpt(source, name, spans, limit):
        parts = []
        for start, end in spans:
            if limit < 30:
                break
            start = end - len(source.code[start:end].lstrip())
            raw = source.text[start:end]
            if not raw:
                continue
            line = source.text.count("\n", 0, start) + 1
            piece = f"\n--- {source.path}:{line} · {name} ---\n{raw}\n"
            if len(piece) <= limit:
                parts.append(piece)
                limit -= len(piece)
        return "".join(parts)

    allowance = budget // 2 if methods else budget
    for _, source, owner in sorted(types.values(), key=lambda entry: entry[0]):
        if text := excerpt(source, owner.name, source.parameter_evidence(owner), allowance):
            chunks.append(text)
            hits.append(source.path)
            allowance -= len(text)
            budget -= len(text)

    for _, source, method, via in sorted(methods.values(), key=lambda entry: entry[0]):
        text = excerpt(source, method.name, [(method.start, method.end)], budget)
        if not text:
            continue
        if via:
            # Preserve the interface in hits for rechecks that reload only selected files.
            origin, interface = via
            concrete = source.owner(method.name_start)
            declaration = excerpt(
                origin, interface.name, [(interface.start, interface.opening + 1)], budget
            )
            header = excerpt(
                source, "直接實作候選", [(concrete.start, concrete.opening + 1)], budget
            )
            if not declaration or not header or len(declaration + header + text) > budget:
                continue
            hits.append(origin.path)
            text = declaration + header + text
        chunks.append(text)
        hits.append(source.path)
        budget -= len(text)
    return "".join(chunks), list(dict.fromkeys(hits))

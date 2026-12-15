"""Presentation order only. Git snapshots and model batches retain their original order."""

import re

_DIGITS = re.compile(r"([0-9]+)")


def natural_key(name: str):
    """Compare numeric runs by value without converting arbitrarily long names to int."""
    pieces = _DIGITS.split(name.casefold())
    for i in range(1, len(pieces), 2):
        digits = pieces[i].lstrip("0")
        pieces[i] = (len(digits), digits)
    return pieces, name


def path_key(path: str):
    # Snapshot paths use /, including a trailing slash on excluded directories.
    parts = path.removesuffix("/").split("/")
    file_index = -1 if path.endswith("/") else len(parts) - 1
    return tuple((i == file_index, natural_key(part)) for i, part in enumerate(parts))


def excluded_text(skipped):
    return "\n".join(f"{skipped[path]}   {path}" for path in sorted(skipped, key=path_key))

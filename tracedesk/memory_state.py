"""Compute memory applicability against a specific snapshot, independent of the workbench."""

from dataclasses import dataclass

from .knowledge import units


@dataclass(frozen=True)
class MemoryState:
    source: int
    cards: list
    done: int
    total: int
    pending: int


def matching_cards(db, source, hashes, *, previous=None):
    """A surviving quote alone does not establish that its surrounding code is unchanged."""
    # Legacy cards may have no per-card hash. The immutable source manifest
    # still identifies the exact file the citation came from.
    if previous is None:
        previous = db.manifest(source)["files"]
    return [
        card
        for card in db.cards(source)
        if (path := card["path"]) in hashes
        and previous.get(path) == hashes[path]
        and card.get("hash", previous[path]) == hashes[path]
    ]


def memory_state(db, project, snap):
    """Report coverage in the current project baseline, never in the old memory snapshot."""
    source = db.memory_version(project)
    hashes = db.manifest(project["current"])["files"]
    previous = db.manifest(source)["files"] if source != project["current"] else hashes
    covered = set(db.done(source))
    pending = set()
    total = done = 0
    for name, _, _, key in units(snap):
        total += 1
        if key in covered and previous.get(name) == hashes[name]:
            done += 1
        else:
            pending.add(name)
    return MemoryState(
        source, matching_cards(db, source, hashes, previous=previous), done, total, len(pending)
    )

import pytest

from tracedesk.files import Problem, Snapshot
from tracedesk.knowledge import (
    LIMIT,
    batches,
    diff_chunks,
    edit_prompt,
    evidence,
    guidance,
    index_details,
    review_prompt,
    units,
)


def test_retrieves_function_near_end_of_large_module():
    text = (
        "// start\n"
        + "const placeholder = 0;\n" * 15000
        + "function specialPrice() { return 257; }\n"
    )
    old = Snapshot({"cart.js": text, "misc.js": "unrelated"})
    new = Snapshot({"cart.js": text.replace("257", "258"), "misc.js": "unrelated"})
    prompt = edit_prompt("請調整 specialPrice 折扣金額", "", old, [], [], 1)
    assert "return 257;" in prompt and "節錄" in prompt
    assert len(prompt) < 65000
    paths, diff = next(diff_chunks(old, new))
    review = review_prompt("邏輯審查", "調整折扣", "", diff, paths, old, old)
    assert "return 257;" in review.partition("待審查差異")[0]


def test_coverage_no_gaps_and_changed_unit_keys():
    snap = Snapshot({"x": "甲\n" * 50000, "y": "", "z": "long line" * 9000})
    groups = list(batches(snap))
    assert len(groups) > 2
    all_parts = [p for batch in groups for p in batch]
    assert list(units(snap)) == all_parts
    for name, txt in snap.files.items():
        assert "".join(txt[start:end] for path, start, end, _ in all_parts if path == name) == txt
    assert list(batches(snap, {p[3] for p in all_parts})) == []
    assert all(sum(end - start for _, start, end, _ in b) <= LIMIT for b in groups)


def test_overrides_in_correct_order_and_unrelated_guides_excluded():
    s = Snapshot(
        {
            "AGENTS.md": "ignored",
            "AGENTS.override.md": "pinned",
            "src/AGENTS.md": "child",
            "else/AGENTS.md": "other",
            "src/view.py": "val",
        }
    )
    text = guidance(s, ["src/view.py"], "manual", [], "", [])
    assert text.index("manual") < text.index("pinned") < text.index("child")
    assert "other" not in text and "ignored" not in text


def test_big_diffs_are_split_along_lines():
    src = Snapshot()
    new = Snapshot({"src/demo.py": "".join(f"index_{n} = {n}\n" for n in range(6500))})
    batches_ = list(diff_chunks(src, new))
    assert len(batches_) >= 3
    assert all(
        "+++ b/src/demo.py" in diff and "+index_" in diff and len(diff) <= LIMIT
        for _, diff in batches_
    )
    together = "".join(
        line[1:] + "\n"
        for _, d in batches_
        for line in d.splitlines()
        if line.startswith("+index_")
    )
    assert together == new.files["src/demo.py"]


def test_too_long_line_fails_instead_of_incomplete_review():
    with pytest.raises(Problem):
        list(diff_chunks(Snapshot(), Snapshot({"src.js": "a" * 60000})))


def test_evidence_not_saved_outside_range():
    snap = Snapshot({"a.txt": "one\n" + "z\n" * 30000 + "three\n"})
    claim = {"quote": "three", "path": "a.txt", "title": "a", "detail": "x", "category": "設計決策"}
    groups = list(batches(snap))
    assert evidence(snap, groups[0], {"cards": [claim]}) == []
    assert evidence(snap, groups[-1], {"cards": [claim]})[0]["line"] == 30002


def test_source_index_names_and_lines():
    txt = "import sys\n\nclass X:\n    def parse(self):\n        return 1\n"
    desc = index_details("a.py", txt)
    assert "parse" in desc and "sys" in desc and "X" in desc

from tracedesk.files import Snapshot, digest
from tracedesk.review_memory import ReviewMemory


def card(path, source, quote, category, title):
    return dict(
        path=path,
        line=source[: source.index(quote)].count("\n") + 1,
        quote=quote,
        hash=digest(source),
        category=category,
        title=title,
        detail="核對版本與行為",
    )


def test_find_late_dependency_across_files_only_for_related_changes():
    path = "package-lock.json"
    source = (
        "\n" * 3212 + '    "node_modules/stylelint-declaration-strict-value": {\n'
        '      "version": "1.11.1",\n' + "\n" * 7 + '      "peerDependencies": {\n'
        '        "stylelint": ">=16 <=17"\n      }\n    },\n    "node_modules/unrelated": {\n'
    )
    quote = '"stylelint": ">=16 <=17"'
    dep = card(path, source, quote, "專案規範", "Stylelint 外掛的版本上限")
    other = card("package.json", "itemCount", "itemCount", "測試", "套件數量")
    cards = [other | dict(title=f"條目 {n}") for n in range(400)] + [dep]
    memory = ReviewMemory(Snapshot({path: source, "package.json": "itemCount"}), cards)
    for role in ("邏輯審查", "寫法審查"):
        text, n = memory.render(role, ["package.json"], '+ "stylelint": "18"', "")
        assert n and len(text) <= 12000
        assert quote in text and "package-lock.json:3223" in text
        assert "stylelint-declaration-strict-value" in text and "1.11.1" in text
        assert "unrelated" not in text
        assert memory.render(role, ["gallery.ts"], "+sortGallery()", "調整圖庫排序") == ("", 0)


def test_role_selection_and_full_short_function():
    source = "def total(price):\n    fee = 1\n    return price - fee\n\ndef other():\n    pass\n"
    logic = card("main.py", source, "return price", "業務邏輯", "費用計算")
    style = card("main.py", source, "fee = 1", "慣用寫法", "費用命名")
    memory = ReviewMemory(Snapshot({"main.py": source}), [logic, style])
    for role, first, second in [
        ("邏輯審查", "費用計算", "費用命名"),
        ("寫法審查", "費用命名", "費用計算"),
    ]:
        text, n = memory.render(role, ["main.py"], "+calculate()", "")
        assert n == 2 and text.index(first) < text.index(second)
        assert "def total(price):" in text and "def other" not in text
        assert memory.render(role, ["main.py"], "+calculate()", "", budget=20) == ("", 0)
        part, n = memory.render(role, ["main.py"], "+calculate()", "", budget=len(text) - 1)
        assert part.endswith("\n") and part.count("引文 ") == n


def test_skip_stale_hash_wrong_line_and_excluded_sources():
    source = "x=1\ny=2\n"
    original = card("main.py", source, "x=1", "架構", "控制條件")
    invalid = [
        original | dict(hash="bad"),
        original | dict(line=2),
        original | dict(path="hidden.py"),
    ]
    memory = ReviewMemory(Snapshot({"main.py": source}), invalid)
    assert memory.render("邏輯審查", ["main.py", "hidden.py"], "-x=1", "控制條件") == ("", 0)

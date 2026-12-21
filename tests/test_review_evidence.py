from types import SimpleNamespace

import test_engine as cases

from tracedesk.disputes import adjudicate
from tracedesk.files import Snapshot
from tracedesk.review_evidence import finding_diff, reference_hits, source_context
from tracedesk.single_review import selected_paths


def test_dispute_in_large_index_includes_original_change_and_test_caller():
    main = "src/Channel.java"
    old_ctor = "Channel(int channel) { this.channel = channel; }"
    new_ctor = "public Channel() { this.channel = 3; }"
    prefix = "class Channel {\n" + "// padding\n" * 710
    old = Snapshot({main: prefix + old_ctor + "\n}"})
    caller = "new Channel(4);"
    new = Snapshot(
        {
            main: prefix + new_ctor + "\n}",
            "src/test/java/RoutingTest.java": "import p.Channel;\n" + "// space\n" * 700 + caller,
            "src/Router.java": "class Router { Channel channel; }",
            **{f"src/Other{i}.java": "// unrelated\n" * 600 for i in range(150)},
        }
    )
    finding = dict(
        path=main, line=712, issue="是否還有使用者？", evidence="舊介面已移除", fix="核對測試"
    )
    prompts = []

    def ask(prompt, *_):
        prompts.append(prompt)
        return cases.ruling_reply(
            outcome="原判成立",
            reason="測試仍呼叫已移除的建構子。",
            path="src/test/java/RoutingTest.java",
            quote=caller,
            counterexample="測試傳入整數 4 建立 Channel，但新版只提供無參數建構子，無法編譯。",
        )

    pipe = SimpleNamespace(
        r={"rounds": [{"test": None}]}, request="調整&#67;hannel()", opts={"rules": ""}, ask=ask
    )
    adjudicate(pipe, old, new, {"role": "邏輯審查"}, finding, "已確認", "key", "")
    (prompt,) = prompts
    assert "-" + old_ctor in prompt and "+" + new_ctor in prompt
    assert old.files[main] in prompt and new.files[main] in prompt
    assert "其中測試 1 個" in prompt and "含呼叫形式 1 個檔案" in prompt
    assert caller in prompt and "未設定測試" not in prompt and "原任務的測試紀錄" not in prompt
    assert len(prompt) <= 115000


def test_long_diff_keeps_reported_line_and_its_method_without_user_keywords():
    path = "service/Convert.java"
    header = "class Convert {\n" + "// spacer\n" * 3000
    method = "String render(String s) {\n" + "// padding\n" * 300 + "return s.strip();\n}"
    before = Snapshot({path: header + "String render(String s) { return s; }\n}"})
    after = Snapshot({path: header + method + "\n" + "// more\n" * 3000 + "}"})
    f = dict(path=path, line=3303)
    assert "+return s.strip();" in finding_diff(before, after, f, limit=500)
    body = source_context(after, [path], "", 12000, finding=f)
    assert method in body and len(body) <= 12000


def test_single_review_uses_only_frozen_allowed_references_and_excludes_similar_names(tmp_path):
    files = {
        "prices.py": "def calculate_total(value):\n    return value",
        "tests/test_order.py": "assert calculate_total(1) == 1",
        "tests/test_other.py": "recalculate_total(1)",
        "private.py": "calculate_total(2)",
        "ignored.py": "calculate_total(3)",
        "unapproved.py": "calculate_total(4)",
    }

    def snapshot(vid, *, paths):
        assert not paths.intersection({"private.py", "ignored.py", "unapproved.py"})
        return Snapshot({p: files[p] for p in paths})

    pipe = SimpleNamespace(
        p={
            "settings": {"file_index": sorted(files.keys() - {"unapproved.py"})},
            "patterns": "/private.py",
            "root": str(tmp_path),
        },
        r={"ignored_changes": ["ignored.py"]},
        db=SimpleNamespace(snapshot=snapshot),
        run={"parent": 1, "target": 2},
    )
    f = dict(path="prices.py", line=2)
    paths, _, report = selected_paths(pipe, {}, f, "")
    assert paths == {"prices.py", "tests/test_order.py"}
    assert "calculate_total  命中 1 個檔案" in report
    assert "calculate_total(2)" not in report


def test_lexical_reference_is_not_a_call_or_a_test_result():
    snap = Snapshot(
        {
            "Widget.java": "class Widget {}",
            "src/App.java": "private Widget bean;",
            "src/test/java/AppTest.java": "class WidgetFactory {}",
        }
    )
    text, paths = reference_hits(snap, snap, dict(path="Widget.java", line=1))
    assert paths == ["src/App.java"]
    assert "其中測試 0 個" in text and "含呼叫形式 0 個檔案" in text

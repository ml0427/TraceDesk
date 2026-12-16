"""No checkout, model calls or project-specific rules are needed for reference discovery."""

import pytest

from tracedesk.files import Snapshot, Stopped
from tracedesk.knowledge import diff_chunks, review_prompt
from tracedesk.references import (
    ReferenceSearch,
    batch_references,
    changed_names,
    finding_names,
    finding_references,
)
from tracedesk.waivers import review_view


@pytest.mark.parametrize("role", ["寫法審查", "邏輯審查"])
def test_both_roles_receive_two_sided_counts_and_unchanged_callers(role):
    main = "src/Fee.java"
    sources = {
        main: "class Fee {\n public Boolean isAllowed(String id) { return true; }\n}",
        "src/Order.java": "boolean ok = fee.isAllowed(id);",
        "src/Legacy.java": "// filler\n" * 3500 + "if (fee.isAllowed(other)) {}",
        "src/Similar.java": "if (fee.isAllowedToday(other)) {}",
        "src/Docs.md": "isAllowed(id)",
        "src/Hidden.java": "fee.isAllowed(NEVER_VISIBLE);",
    }
    target = sources | {
        main: "class Fee {\n"
        + "// moved\n" * 25
        + " public String getName(String id) { return id; }\n}",
        "src/Order.java": "String name = fee.getName(id);",
    }
    old, new = (review_view(Snapshot(t), {"src/Hidden.java"}) for t in (sources, target))
    [(paths, diff)] = diff_chunks(old, new)
    prompt = review_prompt(role, "", "", diff, paths, old, new)
    proof = prompt.split("兩版引用查證　")[1].split("改動前參考")[0]
    assert "改動前 5 檔、待審查版本 5 檔" in proof
    assert "isAllowed\n  改動前　1 個宣告、2 個呼叫形式" in proof
    assert "待審查版本　0 個宣告、1 個呼叫形式" in proof
    assert "getName\n  改動前　0 個宣告、0 個呼叫形式" in proof
    assert "待審查版本　1 個宣告、1 個呼叫形式" in proof
    assert "src/Legacy.java:3501\nif (fee.isAllowed(other))" in proof
    assert "src/Order.java:1\nString name = fee.getName(id);" in proof
    assert "NEVER_VISIBLE" not in prompt and "Hidden.java" not in prompt
    assert "不得要求使用者提供索引內的使用清單" in prompt
    assert "禁止使用工具" in prompt and len(prompt) <= 115000
    item = dict(path=main, line=27)
    assert set(finding_names(old, new, item)) == {"isAllowed", "getName"}
    assert "isAllowed" in finding_references(old, new, item)[0]


@pytest.mark.parametrize(
    "after",
    [
        "private int price(int count) { return count; }",
        "public int price(long count) { return count; }",
        "public long price(int count) { return count; }",
        "public int price(int count) { return count + 8; }",
        "",
    ],
)
def test_implementation_signature_visibility_and_removal_are_all_checked(after):
    path = "Offer.java"
    old_method = "public int price(int count) { return count; }"
    constant = "public int other() { return price(9); }"
    old = Snapshot({path: "class Offer {" + old_method + constant + "}"})
    new = Snapshot({path: "class Offer {" + after + constant + "}"})
    assert changed_names(old, new, [path]) == ["price"]
    search = ReferenceSearch.collect(old, new, ["price"])
    assert search.results[1]["price"].counts[1] == 1
    assert "Offer.java:1" in search.render()
    assert not search.paths(path)


def test_identifiers_not_substrings_and_no_static_claims_about_comments_overloads_or_refs():
    body = """
class MathOps {
  int scale(int v) { return v; }
  long scale(long v) { return v; }
  int rescale(int v) { return this.scale /* use */ (v) + other.scale(v); }
  Object op = this::scale;
  String usage = "scale(1)";
  // scale(42)
  // rescale(42)
  String scaleFlag = "";
}"""
    original = Snapshot({"MathOps.java": body})
    search = ReferenceSearch.collect(original, original, ["scale"])
    assert search.results[0]["scale"].counts == {0: 2, 1: 2, 2: 1, 4: 2}
    assert "方法參照" in search.render() and "多載" in search.render()
    assert "編譯結果" in search.render()


def test_count_all_files_even_if_examples_wont_fit_do_not_reveal_unrelated_batches():
    old = Snapshot(
        {
            "A.java": "class A { void acceptOrder() {} }",
            "B.py": "def reopen_account():\n    return 1",
            **{f"test/Use{i}.java": "order.acceptOrder();" for i in range(64)},
        }
    )
    new = Snapshot({p: t for p, t in old.files.items() if p.startswith("test/")})
    chunks = [(["A.java"], "-void acceptOrder()"), (["B.py"], "-def reopen_account()")]
    first, second = batch_references(old, new, chunks)
    assert "待審查版本　0 個宣告、64 個呼叫形式" in first
    assert "reopen_account" not in first
    assert "acceptOrder" not in second and "reopen_account" in second
    search = ReferenceSearch.collect(old, new, ["acceptOrder"])
    assert len(search.paths("A.java")) == 10
    assert len(search.render(580)) <= 580


def test_changed_names_for_other_languages_and_limits():
    old = Snapshot(
        {
            "utils.py": "def check_item(a):\n    return a",
            "component.vue": "<script>\nfunction onLoad() { return 3; }\n</script>",
            "helper.ts": "export function testCode(value: string): string { return value; }",
            "helper.kt": "fun validate(id: String): Boolean { return true }",
        }
    )
    new = Snapshot({p: t.replace("return ", "return item + ") for p, t in old.files.items()})
    assert set(changed_names(old, new, old.files)) == {
        "check_item",
        "onLoad",
        "testCode",
        "validate",
    }
    names = [f"unused{i}" for i in range(40)]
    report = ReferenceSearch.collect(old, new, names).render(600)
    assert len(report) <= 600 and "不能視為零命中" in report


def test_cancel_during_reference_scan():
    snap = Snapshot({"A.java": "void doSomething() {}"})

    def stop():
        raise Stopped("停止")

    with pytest.raises(Stopped):
        ReferenceSearch.collect(snap, snap, ["doSomething"], check=stop)


def test_two_roles_and_repeated_questions_do_not_rescan_the_same_files(monkeypatch):
    from tracedesk import references

    old = Snapshot({"A.java": "class A { void change() {} void shared() {} }"})
    new = Snapshot({"A.java": "class A { void change() { shared(); } void shared() {} }"})
    scans = []
    real = references._scan

    def observe(snap, names, check):
        scans.append(list(names))
        return real(snap, names, check)

    monkeypatch.setattr(references, "_scan", observe)
    index = ReferenceSearch.collect(old, new, [])
    batch_references(old, new, list(diff_chunks(old, new)), index=index)
    for _ in range(12):
        result = index.select(["change", "shared"], lambda: None)
        assert result.results[1]["shared"].counts[1] == 1
    assert scans == [["change"], ["change"], ["shared"], ["shared"]]


def test_changed_method_examples_are_bounded_even_when_many_names_share_a_hunk():
    text = "class Api {\n" + "".join(f"public void save{i}() {{}}\n" for i in range(260)) + "}"
    left, right = Snapshot({"Api.java": text}), Snapshot({"Api.java": "class Api {}"})
    prompt = review_prompt(
        "寫法審查", "", "", "-public void save259() {}", ["Api.java"], left, right
    )
    assert "save259\n  改動前　1 個宣告" in prompt
    assert "另有" in prompt and "不能視為零命中" in prompt
    assert len(prompt) <= 115000

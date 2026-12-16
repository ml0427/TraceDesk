"""Build clues in item reviews come only from approved ancestor paths."""

from pathlib import Path

import pytest
import test_engine as cases
from test_rule_store import FIELDS

from tracedesk.changes import StaleReview
from tracedesk.disputes import FIX, RECHECK, SKIP
from tracedesk.engine import REVIEW_ONLY
from tracedesk.files import Snapshot, capture
from tracedesk.rule_context import format_shared_rules
from tracedesk.rule_store import save_rule
from tracedesk.single_review import selected_paths

project = cases.ctx
SOURCE = "shop/src/entry.py"
POM = "<project><properties><java.version>17</java.version><custom>private-pom</custom></properties></project>"
PACKAGE = '{"dependencies":{"vue":"^3.1.0"},"scripts":{"start":"private-script"}}'
UNCERTAIN = dict(outcome="證據不足", reason="待確認", path="", quote="")


def _review(c, *, rules=True, summary=False):
    for name, content in {
        SOURCE: "def calculate():\n    return 1",
        "pom.xml": POM,
        "shop/package.json": PACKAGE,
        "elsewhere/pom.xml": POM.replace("17", "9"),
        "shop/src/package.json": PACKAGE.replace("3.1.0", "2.0.0"),
    }.items():
        path = c.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode())
    pattern = "/shop/src/package.json"
    c.pid = c.db.add(c.root, "商店", "v1", pattern, capture(c.root, patterns=pattern))
    if rules:
        save_rule(c.db, FIELDS, [c.pid])
    (c.root / SOURCE).write_bytes(b"def calculate():\n    return 2")
    findings = [] if summary else [cases.finding() | dict(path=SOURCE)]
    client = cases.Fake(cases.review(), cases.review("BLOCK", findings))
    run = cases.task(c, REVIEW_ONLY, client, "調整金額")
    assert run["state"] == "需處理"
    (c.root / "shop/src/pom.xml").write_bytes(POM.replace("17", "11").encode())
    return run["id"]


@pytest.mark.parametrize("action", [RECHECK, FIX])
@pytest.mark.parametrize("summary", [False, True])
def test_partial_review_reads_only_relevant_approved_build_clues(
    project, monkeypatch, action, summary
):
    c = project
    rid = _review(c, summary=summary)
    if action == FIX:
        (c.root / "pom.xml").write_bytes(POM.replace("17", "21").encode())
    opened = set()
    real = Path.open

    def monitor(path, *args, **kwargs):
        if path.is_relative_to(c.root):
            opened.add(path.relative_to(c.root).as_posix())
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", monitor)
    fake = cases.Fake(UNCERTAIN.copy())
    assert cases.respond(c, rid, action, fake) == "待確認", c.db.run(rid)["result"].get("error")
    assert opened == {SOURCE, "AGENTS.md", "pom.xml", "shop/package.json"}
    prompt = fake.calls[0][0]
    assert "未查完整索引" in prompt and "java.version=17" in prompt
    assert ("java.version=21" in prompt) == (action == FIX)
    assert "dependencies/vue=^3.1.0" in prompt
    assert all(t not in prompt for t in ("private-script", "private-pom", "shop/src/pom.xml"))


@pytest.mark.parametrize("action", [RECHECK, FIX])
def test_legacy_items_do_not_gain_build_dependencies_after_new_rules(project, action):
    c = project
    rid = _review(c, rules=False)
    save_rule(c.db, FIELDS, [c.pid])
    (c.root / "pom.xml").write_bytes(POM.replace("17", "21").encode())
    fake = cases.Fake(UNCERTAIN.copy())
    assert cases.respond(c, rid, action, fake) == "待確認", c.db.run(rid)["result"].get("error")
    assert "建置線索" not in fake.calls[0][0] and "private-pom" not in fake.calls[0][0]


def test_only_model_recheck_depends_on_ancestor_manifest_for_staleness(project):
    c = project
    rid = _review(c)
    (c.root / "pom.xml").write_bytes(POM.replace("17", "21").encode())
    fake = cases.Fake()
    with pytest.raises(StaleReview):
        cases.respond(c, rid, RECHECK, fake)
    assert cases.respond(c, rid, SKIP, fake) == "單項複核完成"
    assert not fake.calls


def test_waived_manifest_never_becomes_an_item_guide(project):
    c = project
    rid = _review(c)
    pipe = cases.Pipeline(c.db, rid)
    pipe.r["ignored_changes"] = ["pom.xml"]
    _, guides, _ = selected_paths(pipe, {}, dict(path=SOURCE, line=2), "")
    assert guides == {"AGENTS.md", "shop/package.json"}


def test_modernizer_shows_literal_declarations_without_assuming_execution_or_enabled_policy():
    pom = """<project><build>
    <pluginManagement><plugins><plugin><artifactId>modernizer-maven-plugin</artifactId>
    <configuration><skip>true</skip></configuration></plugin></plugins></pluginManagement>
    <plugins><plugin><artifactId>modernizer-maven-plugin</artifactId><version>2.9.0</version>
    <configuration><javaVersion>${java.version}</javaVersion><failOnViolations>true</failOnViolations>
    <skip>${unresolved}</skip><private>hidden</private></configuration><executions>
    <execution><phase>verify</phase><goals><goal>modernizer</goal></goals></execution>
    <execution><phase>none</phase><goals><goal>other</goal></goals></execution>
    </executions></plugin></plugins></build></project>"""
    snap = Snapshot({"pom.xml": pom})
    text = format_shared_rules([FIELDS | dict(id=1, version=1)], snap, snap, ["src/File.java"])
    plugin = "plugins/modernizer-maven-plugin"
    assert f"pluginManagement/{plugin}/skip=true" in text
    assert f"{plugin}/execution[1]/goal=modernizer" in text and "phase=verify" in text
    assert "javaVersion=${java.version}" in text and "failOnViolations=true" in text
    assert "不能單獨證明外掛已啟用" in text
    assert all(t not in text for t in ("hidden", "unresolved", "phase=none"))

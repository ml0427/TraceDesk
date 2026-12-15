import pytest

from tracedesk.baseline import freeze_workspace, sync
from tracedesk.files import Problem, capture, git, reason, toggle_exclusion
from tracedesk.store import Store


def test_literal_single_file_does_not_exclude_siblings():
    name = "demo[2].txt"
    patterns = toggle_exclusion("*.tmp", name, True)
    assert patterns == "*.tmp\n/demo[2].txt"
    assert reason(name, patterns) == "自訂排除"
    assert not reason("folder/" + name, patterns)
    assert not reason("demo2.txt", patterns)
    assert not reason(name + "/sub.py", patterns)
    assert not reason(name, patterns, directory=True)
    assert toggle_exclusion(patterns, name, False) == "*.tmp"


@pytest.mark.parametrize("pattern", ["*.yml", "src", "src/*.yml", "local.yml"])
def test_cancel_one_matching_file_preserves_broad_rule(pattern):
    name = "src/local.yml"
    patterns = toggle_exclusion(pattern, name, False)
    assert patterns == pattern + "\n!/src/local.yml"
    assert not reason(name, patterns)
    assert reason("src/other/local.yml", patterns) == "自訂排除"
    assert toggle_exclusion(patterns, name, True) == pattern


@pytest.mark.parametrize("name", [".env", "build/a.py", "foo.jar", "../a", "tmp/", "a\nb"])
def test_literal_rules_never_override_builtin_exclusions(name):
    assert reason(name, "!/" + name)
    with pytest.raises(Problem):
        toggle_exclusion("*", name, False)


@pytest.mark.parametrize("use_git", [False, True])
def test_single_path_round_trip_in_existing_project(tmp_path, use_git):
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    name = "src/local[1].yml"
    other = "src/local2.yml"
    for n in (name, other, "app.py"):
        (root / n).write_bytes(b"base")
    ref = ""
    if use_git:
        git(root, "init", "-b", "main")
        git(root, "add", ".")
        git(
            root,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=" + str(tmp_path / "none"),
            "commit",
            "-m",
            "base",
        )
        ref = "main"
    db = Store(tmp_path / "db")
    pid = db.add(root, "project", ref or "初始快照", "", capture(root, ref))
    sync(db, pid)
    (root / name).write_bytes(b"local")
    db.configure(pid, {}, patterns="*.yml")
    db.configure(pid, {}, patterns=toggle_exclusion("*.yml", name, False))
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert base.delta(work) == [name]
    assert base.files[name] == "base" and work.files[name] == "local"
    assert base.skipped == work.skipped == {other: "自訂排除"}
    db.configure(pid, {}, patterns=toggle_exclusion(db.project(pid)["patterns"], name, True))
    base, work, _ = freeze_workspace(db, db.project(pid))
    assert not base.delta(work) and name not in base.files

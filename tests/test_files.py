import codecs
import os

import pytest

from tracedesk.bridge import Control
from tracedesk.changes import apply_checked, edit
from tracedesk.changes import test_snapshot as run_tests
from tracedesk.files import (
    MAX_FILE,
    Problem,
    Snapshot,
    capture,
    git,
    inside,
    reason,
    refs,
    resolve_ref,
)
from tracedesk.store import Store


def put(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return path


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "繁體 專案"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "TraceDesk Tests")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    put(root, "原始碼/模型.py", "def value():\n    return 5\n")
    put(root, "AGENTS.md", "不可跳過規範。")
    put(root, ".gitignore", "secret-dir/\n")
    put(root, "secret-dir/not.txt", "ignored")
    git(root, "add", "--all")
    git(root, "commit", "-m", "起始版本")
    git(root, "tag", "v1.0")
    return root


def test_git_does_not_touch_index_or_checkout(repo):
    pinned = resolve_ref(repo, "v1.0")
    put(repo, "原始碼/模型.py", "def value():\n    return 10\n")
    git(repo, "add", "--all")
    put(repo, "原始碼/模型.py", "def value():\r\n    return 15\r\n")
    put(repo, "new file.txt", "new")
    index = repo / ".git" / "index"
    before = index.read_bytes()
    versions = dict((ref, text) for text, ref in refs(repo))
    assert any(v.startswith("標籤") for v in versions.values())
    assert "refs/heads/main" in versions and pinned in versions
    base = capture(repo, "v1.0")
    work = capture(repo)
    assert base.rev == pinned
    assert "return 5" in base.files["原始碼/模型.py"]
    assert work.files["原始碼/模型.py"].endswith("15\n")
    assert base.delta(work) == ["new file.txt", "原始碼/模型.py"]
    assert "secret-dir/not.txt" not in work.files
    assert index.read_bytes() == before
    assert resolve_ref(repo, "HEAD") == pinned


def test_git_empty_and_invalid_refs(tmp_path):
    git(tmp_path, "init")
    assert refs(tmp_path) == []
    for ref in ["HEAD", "-x", "--help", "bad name", "", "a\0"]:
        with pytest.raises(Problem):
            resolve_ref(tmp_path, ref)


def test_git_deletion_is_delta(repo):
    (repo / "原始碼/模型.py").unlink()
    assert capture(repo, "HEAD").delta(capture(repo)) == ["原始碼/模型.py"]


def test_move_tag_does_not_mutate_saved_snapshot(repo, tmp_path):
    db = Store(tmp_path / "storage")
    pid = db.add(repo, "範例", "v1.0", "", capture(repo, "v1.0"))
    base = db.project(pid)["base"]
    put(repo, "AGENTS.md", "新規範")
    git(repo, "commit", "-am", "更新")
    git(repo, "tag", "-f", "v1.0")
    assert db.snapshot(base).rev != capture(repo, "v1.0").rev
    assert db.snapshot(base).files["AGENTS.md"] == "不可跳過規範。"


@pytest.mark.parametrize(
    "unsafe",
    [
        "../doc.py",
        "/tmp/foo",
        "C:/file",
        "a/./file",
        "a//b",
        "aux",
        "NUL.txt",
        "test:stream",
        "a/.git/hooks/commit-msg",
        "node_modules/deep/code.js",
        "foo/.env.production",
        "app/auth.json",
        "credentials.json",
        "client.key",
        ".codex/config.toml",
        ".ssh/config",
        "a/a.. /c",
        "a\\..\\p",
        ".env",
        "lib/file.min.js",
        "test.exe",
        "debug.db",
        "dist/out.js",
        "key.jks",
        "id_rsa.pub",
    ],
)
def test_excluded_names(unsafe):
    assert reason(unsafe)
    with pytest.raises(Problem):
        edit(Snapshot(), [dict(path=unsafe, action="create", before="", after="x")])


def test_secret_and_binary_filter(tmp_path):
    files = {
        "binary.dat": b"ab\0c",
        "hidden.txt": b"\x80",
        "bin": "a\0b",
        "ok.py": codecs.BOM_UTF8 + b"x=5\r\n",
        "nested/.env.local": "secret",
        "hidden.csv": "x",
        "node_modules/y.txt": "z",
        "bad.py": 'api_key = "' + "a" * 42 + '"',
        "too-big.md": b"a" * (MAX_FILE + 1),
        "forbidden/a.md": "a",
        "private.pem": "private",
        "secret.txt": "sk-" + "q" * 34,
        "report.log": "private",
    }
    for n, data in files.items():
        put(tmp_path, n, data)
    snap = capture(tmp_path, patterns="*.csv\nforbidden\n*.log")
    assert snap.files == {"ok.py": "x=5\n"}
    assert snap.skipped["secret.txt"] == "疑似密鑰"
    assert snap.skipped["too-big.md"] == "大於 2 MiB"


def test_no_directory_links(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "ext"
    outside.mkdir()
    put(outside, "secret.py", "never show")
    link = root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("no symlinks")
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    try:
        assert not capture(root).files
        with pytest.raises(Problem):
            inside(root, "linked/secret.py")
    finally:
        if link.is_symlink():
            link.unlink()
        else:
            link.rmdir()


def test_edit_isolated_and_create():
    src = Snapshot({"src.py": "x = 2\n"})
    new = edit(
        src,
        [
            dict(path="src.py", action="replace", before="2", after="3"),
            dict(path="dir/one.txt", action="create", before="", after="hello"),
        ],
    )
    assert new.files["src.py"] == "x = 3\n" and src.files["src.py"] == "x = 2\n"
    assert set(new.delta(src)) == {"src.py", "dir/one.txt"}


@pytest.mark.parametrize(
    "item",
    [
        ("a", "create", "", "abc"),
        ("a", "replace", "twice", "y"),
        ("a", "replace", "", "z"),
        ("a", "replace", "unknown", "b"),
        ("AGENTS.md", "create", "", "bad"),
        ("a", "replace", "twice twice", ""),
        ("a", "replace", "twice twice", "\0"),
        ("A", "create", "", "x"),
        ("a/sub", "create", "", "x"),
    ],
)
def test_bad_proposal_fails_closed(item):
    src = Snapshot({"a": "twice twice"})
    with pytest.raises(Problem):
        edit(src, [dict(zip(("path", "action", "before", "after"), item))])


def test_apply_keeps_bom_newlines_and_backup(tmp_path):
    root = tmp_path / "r"
    data = codecs.BOM_UTF8 + b"line1\r\nline2\r\n"
    file = put(root, "a.txt", data)
    db = Store(tmp_path / "db")
    old = capture(root)
    pid = db.add(root, "x", "start", "", old)
    new = Snapshot({"a.txt": "abc\n", "sub/new.py": "x = 1\n"})
    called = []
    backup = apply_checked(db, {"id": 1, "project": pid}, old, new, lambda: called.append("ok"))
    assert called == ["ok"]
    assert (backup / "before/a.txt").read_bytes() == data
    assert file.read_bytes() == codecs.BOM_UTF8 + b"abc\r\n"
    assert (root / "sub/new.py").read_bytes() == b"x = 1\n"


def test_failed_approval_rolls_back(tmp_path):
    root = tmp_path / "r"
    file = put(root, "a.txt", "before")
    old = capture(root)
    db = Store(tmp_path / "db")
    pid = db.add(root, "x", "start", "", old)

    def fail():
        raise RuntimeError("db failure")

    with pytest.raises(Problem, match="已回復"):
        apply_checked(
            db,
            {"id": 2, "project": pid},
            old,
            Snapshot({"a.txt": "after", "dir/new.txt": "test"}),
            fail,
        )
    assert file.read_text() == "before"
    assert not (root / "dir").exists()


def test_hidden_file_collision_preserved(repo, tmp_path):
    f = put(repo, "secret-dir/existing.txt", "must stay")
    src = capture(repo)
    db = Store(tmp_path / "db")
    pid = db.add(repo, "x", "v1", "", src)
    new = Snapshot(src.files | {"secret-dir/existing.txt": "malicious"})
    with pytest.raises(Problem):
        apply_checked(db, {"id": 3, "project": pid}, src, new, lambda: None)
    assert f.read_text() == "must stay"


def test_tests_run_on_copy(tmp_path):
    file = put(
        tmp_path,
        "check.py",
        "from pathlib import Path\nPath('check.py').write_text('changed')\nprint('成功')\n",
    )
    result = run_tests(capture(tmp_path), "python check.py", Control(), 15, lambda s: None)
    assert result["code"] == 0 and "成功" in result["output"]
    assert "changed" in file.read_text(encoding="utf8")

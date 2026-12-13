import pytest

from tracedesk.bridge import Codex, Problem, catalog


def test_all_pages_hidden_unsafe_and_defaults():
    pages = {
        None: dict(
            data=[
                dict(
                    model="first",
                    displayName="First",
                    isDefault=True,
                    supportedReasoningEfforts=[{"reasoningEffort": "high"}],
                ),
                dict(model="invisible", hidden=True),
            ],
            nextCursor="two",
        ),
        "two": dict(
            data=[
                dict(model="next"),
                dict(model="--bad"),
                dict(
                    model="first",
                    displayName="First",
                    isDefault=True,
                    supportedReasoningEfforts=[{"reasoningEffort": "high"}],
                ),
            ],
            nextCursor=None,
        ),
    }

    def rpc(method, params):
        assert method == "model/list" and params["includeHidden"] is False
        return pages[params["cursor"]]

    result = catalog(rpc)
    assert list(result) == ["first", "next"]
    assert result["first"]["efforts"] == ["high"]
    assert result["first"]["default"]


@pytest.mark.parametrize("page", [{"data": []}, {"data": [], "nextCursor": "loop"}])
def test_model_error(page):
    with pytest.raises(Problem):
        catalog(lambda *args: page)


def test_login_first(monkeypatch):
    def reject(self):
        raise Problem("請登入")

    monkeypatch.setattr(Codex, "status", reject)
    with pytest.raises(Problem, match="請登入"):
        Codex("missing").models()


@pytest.mark.parametrize(
    "standalone,desktop,expected",
    [
        ((0, 149, 0), (0, 177, 1), "app"),
        ((0, 180, 0), (0, 177, 1), "npm"),
        ((0, 180, 0), (0, 180, 0), "npm"),
        ((0, 180, 0), (), "npm"),
        ((), (0, 177, 1), "app"),
    ],
)
def test_pick_newest_installed_cli(monkeypatch, standalone, desktop, expected):
    from tracedesk import bridge

    monkeypatch.setattr(bridge, "path_codex", lambda: "npm")
    monkeypatch.setattr(bridge, "desktop_codex", lambda: ["app"])
    monkeypatch.setattr(bridge, "cli_version", {"npm": standalone, "app": desktop}.__getitem__)
    assert Codex().exe == expected


def test_desktop_only_or_no_install(monkeypatch):
    from tracedesk import bridge

    monkeypatch.setattr(bridge, "path_codex", lambda: None)
    monkeypatch.setattr(bridge, "desktop_codex", lambda: ["app"])
    assert Codex().exe == "app"
    monkeypatch.setattr(bridge, "desktop_codex", lambda: [])
    with pytest.raises(Problem, match="找不到"):
        Codex()


def test_numeric_versions(monkeypatch):
    import subprocess

    from tracedesk import bridge

    monkeypatch.setattr(
        bridge.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess([], 0, b"codex-cli 0.177.1\r\n"),
    )
    assert bridge.cli_version("app") == (0, 177, 1)

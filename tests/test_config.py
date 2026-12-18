"""Where the server keeps its workspace when nobody says."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from src.config import TOKEN_ENV_VAR, TOKEN_FILE_NAME, Settings, default_workspace


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("MUSESCORE_MCP_WORKSPACE", raising=False)
    monkeypatch.delenv(TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))     # Path.home() on Windows
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path


def test_the_workspace_lives_in_the_platforms_data_folder(home: Path) -> None:
    workspace = default_workspace()
    if sys.platform.startswith("linux"):
        assert workspace == home / "data" / "musescore-mcp" / "workspace"
    assert Settings.from_env().workspace_dir == workspace.resolve()
    assert not (home / ".musescore-mcp").exists(), "nothing is created in the home folder"


def test_an_old_workspace_is_moved_with_its_token(home: Path) -> None:
    """The installed plugin was provisioned with that token; a new one locks it out."""
    old = home / ".musescore-mcp" / "workspace"
    (old / "documents").mkdir(parents=True)
    (old / "documents" / "kept.json").write_text("{}")
    (old / TOKEN_FILE_NAME).write_text("token-from-before-the-move-0123456789")
    settings = Settings.from_env()
    assert settings.workspace_dir == default_workspace().resolve()
    assert (settings.workspace_dir / "documents" / "kept.json").exists()
    assert settings.session_token == "token-from-before-the-move-0123456789"
    assert not (home / ".musescore-mcp").exists()


def test_a_new_token_is_written_whole_for_its_owner_alone(tmp_path: Path) -> None:
    token = Settings._load_or_create_token(tmp_path)
    assert (tmp_path / TOKEN_FILE_NAME).read_text() == token + "\n"
    assert [path.name for path in tmp_path.iterdir()] == [TOKEN_FILE_NAME]
    if sys.platform != "win32":
        assert (tmp_path / TOKEN_FILE_NAME).stat().st_mode & 0o777 == 0o600
    assert Settings._load_or_create_token(tmp_path) == token


def test_two_servers_starting_at_once_keep_the_first_token(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other server writes its token after this one looked and found none."""
    import src.config as config

    read = config._read_token
    looked = []

    def the_other_server_is_quicker(path: Path) -> str:
        if not looked:
            looked.append(path)
            (tmp_path / TOKEN_FILE_NAME).write_text("the-other-server-s-token\n")
            return ""
        return read(path)

    monkeypatch.setattr(config, "_read_token", the_other_server_is_quicker)
    assert Settings._load_or_create_token(tmp_path) == "the-other-server-s-token"
    assert (tmp_path / TOKEN_FILE_NAME).read_text() == "the-other-server-s-token\n"
    assert [path.name for path in tmp_path.iterdir()] == [TOKEN_FILE_NAME]


def test_an_empty_token_file_is_replaced(tmp_path: Path) -> None:
    (tmp_path / TOKEN_FILE_NAME).write_text("\n")
    token = Settings._load_or_create_token(tmp_path)
    assert token and (tmp_path / TOKEN_FILE_NAME).read_text() == token + "\n"


def test_a_named_workspace_is_used_as_it_is(home: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    (home / ".musescore-mcp" / "workspace").mkdir(parents=True)
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(home / "mine"))
    assert Settings.from_env().workspace_dir == (home / "mine").resolve()
    assert (home / ".musescore-mcp" / "workspace").exists(), "left alone when not used"


def test_an_ipv6_loopback_bridge_address_is_bracketed_in_the_uri(make_settings) -> None:
    assert make_settings(websocket_host="::1", websocket_port=8765).websocket_uri \
        == "ws://[::1]:8765"
    assert make_settings(websocket_host="[::1]", websocket_port=8765).websocket_uri \
        == "ws://[::1]:8765"
    assert make_settings(websocket_host="127.0.0.1", websocket_port=8765).websocket_uri \
        == "ws://127.0.0.1:8765"


def test_the_reported_configuration_holds_only_settings_that_do_something(settings) -> None:
    summary = settings.public_summary()
    assert "require_bridge_token" not in summary
    assert "idempotency_cache_entries" not in summary

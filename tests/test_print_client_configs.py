"""scripts/print_client_configs.py prints what each client's documentation asks for.

The forms checked here are the ones OpenAI and Anthropic document: Codex's
``[mcp_servers.<name>]`` table with an ``env`` table, ``claude mcp add`` with
the server's name before ``-e`` and the command after ``--``, and
``tunnel-client init --sample sample_mcp_stdio_local ... --mcp-command``.
"""

from __future__ import annotations

import importlib.util
import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "print_client_configs", ROOT / "scripts" / "print_client_configs.py")
assert _spec is not None and _spec.loader is not None
configs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(configs)

CHECKOUT = Path("/opt/scribe")
PYTHON = CHECKOUT / ".venv" / "bin" / "python"
ENV = {"PYTHONDONTWRITEBYTECODE": "1", "MUSESCORE_MCP_ALLOWED_ROOTS": "/home/me/My Scores"}


def test_every_client_has_a_block_and_a_place() -> None:
    every = configs.outputs(CHECKOUT, PYTHON, ENV)
    assert set(every) == set(configs.CLIENTS) == set(configs.WHERE)


def test_the_codex_block_is_toml_with_the_allowed_roots() -> None:
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    server = tomllib.loads(configs.codex_toml(CHECKOUT, PYTHON, ENV))["mcp_servers"]["musescore"]
    assert server["command"] == str(PYTHON)
    assert server["args"] == [str(CHECKOUT / "server.py")]
    assert server["cwd"] == str(CHECKOUT)
    assert server["env"] == ENV
    assert server["default_tools_approval_mode"] in {"auto", "prompt", "writes", "approve"}


def test_the_desktop_app_gets_the_codex_block() -> None:
    every = configs.outputs(CHECKOUT, PYTHON, ENV)
    assert every["chatgpt-desktop"] == every["codex"]


def test_claude_code_names_the_server_before_its_environment() -> None:
    words = shlex.split(configs.claude_code_command(CHECKOUT, PYTHON, ENV))
    assert words[:8] == ["claude", "mcp", "add", "--transport", "stdio", "--scope", "user", "musescore"]
    separator = words.index("--")
    assert words[8:separator] == ["-e", "PYTHONDONTWRITEBYTECODE=1",
                                  "-e", "MUSESCORE_MCP_ALLOWED_ROOTS=/home/me/My Scores"]
    assert words[separator + 1:] == [str(PYTHON), str(CHECKOUT / "server.py")]


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell form")
def test_the_tunnel_command_carries_the_allowed_roots() -> None:
    lines = configs.tunnel_commands(CHECKOUT, PYTHON, ENV).splitlines()
    assert [line.split()[:2] for line in lines] == [
        ["tunnel-client", "init"], ["tunnel-client", "doctor"], ["tunnel-client", "run"]]
    init = shlex.split(lines[0])
    assert init[init.index("--sample") + 1] == "sample_mcp_stdio_local"
    assert init[init.index("--profile") + 1] == "musescore"
    command = shlex.split(init[init.index("--mcp-command") + 1])
    assert command == ["env", "PYTHONDONTWRITEBYTECODE=1",
                       "MUSESCORE_MCP_ALLOWED_ROOTS=/home/me/My Scores",
                       str(PYTHON), str(CHECKOUT / "server.py")]


@pytest.mark.skipif(sys.platform == "win32", reason="the POSIX shell form")
def test_the_tunnel_command_without_folders_is_the_server_alone() -> None:
    init = shlex.split(configs.tunnel_commands(CHECKOUT, PYTHON, {}).splitlines()[0])
    command = shlex.split(init[init.index("--mcp-command") + 1])
    assert command == [str(PYTHON), str(CHECKOUT / "server.py")]

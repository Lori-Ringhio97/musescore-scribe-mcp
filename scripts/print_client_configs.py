#!/usr/bin/env python3
"""Print the MCP configuration for this checkout, for every common client.

The paths are absolute and point at this folder's virtual environment, so the
output can be pasted as it is. ``--scores`` names the folders the tools may
open and write - usually where you keep your MuseScore scores - and is written
into the configuration as ``MUSESCORE_MCP_ALLOWED_ROOTS``.

    python scripts/print_client_configs.py
    python scripts/print_client_configs.py --client cursor --scores ~/Documents/MuseScore4/Scores
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

CLIENTS = ("claude-code", "claude-desktop", "chatgpt-desktop", "codex", "chatgpt-web",
           "cursor", "windsurf", "zed", "continue")


def _claude_desktop_file() -> str:
    if sys.platform == "win32":
        return r"%APPDATA%\Claude\claude_desktop_config.json"
    if sys.platform == "darwin":
        return "~/Library/Application Support/Claude/claude_desktop_config.json"
    return "~/.config/Claude/claude_desktop_config.json"


_CODEX_FILE = (r"%USERPROFILE%\.codex\config.toml" if sys.platform == "win32"
               else "~/.codex/config.toml")

#: Where each client keeps its configuration, so the output says where to paste it.
WHERE = {
    "claude-code": "run in a terminal",
    "claude-desktop": "Claude Desktop > Settings > Developer > Edit Config "
                      f"({_claude_desktop_file()}); quit and reopen Claude",
    "chatgpt-desktop": "ChatGPT desktop app > Settings > MCP servers > Add server, with "
                       f"the values below; or paste the block into {_CODEX_FILE}, "
                       "which the app shares with Codex",
    "codex": _CODEX_FILE,
    "chatgpt-web": "ChatGPT on the web reaches only remote servers: run these with "
                   "OpenAI's tunnel-client (Secure MCP Tunnel), then add the tunnel "
                   "in ChatGPT; see docs/GUIDE.md, ChatGPT configuration",
    "cursor": "~/.cursor/mcp.json (or .cursor/mcp.json in a project)",
    "windsurf": "~/.codeium/windsurf/mcp_config.json",
    "zed": "Zed settings.json, under \"context_servers\"",
    "continue": "~/.continue/config.yaml",
}


def absolute_paths() -> tuple[Path, Path]:
    root = Path(__file__).resolve().parents[1]
    python_name = "python.exe" if os.name == "nt" else "python"
    python_path = root / ".venv" / ("Scripts" if os.name == "nt" else "bin") / python_name
    return root, python_path


def environment(scores: list[str]) -> dict[str, str]:
    env = {"PYTHONDONTWRITEBYTECODE": "1"}
    if scores:
        env["MUSESCORE_MCP_ALLOWED_ROOTS"] = os.pathsep.join(
            str(Path(folder).expanduser().resolve()) for folder in scores)
    return env


def codex_toml(root: Path, python_path: Path, env: dict[str, str]) -> str:
    def quote(value: object) -> str:
        return json.dumps(str(value), ensure_ascii=False)

    lines = [
        "[mcp_servers.musescore]",
        f"command = {quote(python_path)}",
        f"args = [{quote(root / 'server.py')}]",
        f"cwd = {quote(root)}",
        "required = true",
        "startup_timeout_sec = 20",
        "tool_timeout_sec = 240",
        'default_tools_approval_mode = "writes"',
    ]
    if env:
        lines += ["", "[mcp_servers.musescore.env]"]
        lines += [f"{key} = {quote(value)}" for key, value in env.items()]
    return "\n".join(lines)


def claude_code_command(root: Path, python_path: Path, env: dict[str, str]) -> str:
    # the server's name comes before -e, which takes every argument up to --
    values = ["claude", "mcp", "add", "--transport", "stdio", "--scope", "user", "musescore"]
    for key, value in env.items():
        values += ["-e", f"{key}={value}"]
    values += ["--", str(python_path), str(root / "server.py")]
    return " ".join(shlex.quote(value) for value in values)


def tunnel_commands(root: Path, python_path: Path, env: dict[str, str]) -> str:
    """OpenAI's tunnel-client wrapping the stdio server, for ChatGPT on the web."""
    if sys.platform == "win32":
        # PowerShell: the variables are set in the session that runs the tunnel
        command = " ".join(f'"{value}"' for value in (python_path, root / "server.py"))
        lines = [f'$env:{key} = "{value}"' for key, value in env.items()]
        quoted = f"'{command}'"
    else:
        # the variables go into the command through env(1), so they reach the
        # server whether or not tunnel-client passes its own environment on,
        # and they stay in the saved profile for every later run
        settings = [f"{key}={value}" for key, value in env.items()]
        words = [*(["env", *settings] if settings else []), str(python_path), str(root / "server.py")]
        lines = []
        quoted = shlex.quote(" ".join(shlex.quote(word) for word in words))
    lines += [
        "tunnel-client init --sample sample_mcp_stdio_local --profile musescore "
        f"--tunnel-id <your tunnel id> --mcp-command {quoted}",
        "tunnel-client doctor --profile musescore --explain",
        "tunnel-client run --profile musescore",
    ]
    return "\n".join(lines)


def mcp_servers_json(root: Path, python_path: Path, env: dict[str, str]) -> str:
    """The ``mcpServers`` form Claude Desktop, Cursor and Windsurf all read."""
    return json.dumps({"mcpServers": {"musescore": {
        "command": str(python_path), "args": [str(root / "server.py")],
        "cwd": str(root), "env": env}}}, ensure_ascii=False, indent=2)


def zed_json(root: Path, python_path: Path, env: dict[str, str]) -> str:
    return json.dumps({"context_servers": {"musescore": {
        "command": str(python_path), "args": [str(root / "server.py")], "env": env}}},
        ensure_ascii=False, indent=2)


def continue_yaml(root: Path, python_path: Path, env: dict[str, str]) -> str:
    lines = ["mcpServers:", "  - name: musescore",
             f"    command: {json.dumps(str(python_path))}",
             f"    args: [{json.dumps(str(root / 'server.py'))}]"]
    if env:
        lines.append("    env:")
        lines += [f"      {key}: {json.dumps(value)}" for key, value in env.items()]
    return "\n".join(lines)


def outputs(root: Path, python_path: Path, env: dict[str, str]) -> dict[str, str]:
    shared = mcp_servers_json(root, python_path, env)
    return {
        "claude-code": claude_code_command(root, python_path, env),
        "claude-desktop": shared,
        "chatgpt-desktop": codex_toml(root, python_path, env),
        "codex": codex_toml(root, python_path, env),
        "chatgpt-web": tunnel_commands(root, python_path, env),
        "cursor": shared,
        "windsurf": shared,
        "zed": zed_json(root, python_path, env),
        "continue": continue_yaml(root, python_path, env),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--client", choices=["all", *CLIENTS], default="all")
    parser.add_argument("--scores", action="append", default=[], metavar="FOLDER",
                        help="a folder of scores the tools may use; repeat for several")
    args = parser.parse_args()
    root, python_path = absolute_paths()
    every = outputs(root, python_path, environment(args.scores))
    selected = every if args.client == "all" else {args.client: every[args.client]}
    for index, (name, text) in enumerate(selected.items()):
        if index:
            print()
        print(f"# {name} - {WHERE[name]}")
        print(text)


if __name__ == "__main__":
    main()

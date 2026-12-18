#!/usr/bin/env python3
"""Install the QML bridge into the user's MuseScore plugin directory.

The installer also provisions the shared session token, by substituting it into
the installed copy of the plugin. A QML plugin cannot read a file at run time:
Qt 6 refuses XMLHttpRequest access to ``file://`` URLs unless the host
application opts in, and the synchronous form of that call is a no-op - send()
returns with the request still in state OPENED, and reading ``status`` throws
"Invalid state". Substituting the value at install time needs no file access,
behaves identically on every platform, and cannot fail silently at run time.

The installed copy therefore contains a secret and is restricted to the owner.
The Python server reads the same value from its workspace, which is how both
sides agree without the user copying anything.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.config import TOKEN_FILE_NAME, Settings  # noqa: E402

# The placeholder the plugin source ships with. Substituting it is what turns
# the bridge from trust-on-first-use into token authentication.
TOKEN_PLACEHOLDER = "@MCP_SESSION_TOKEN@"


def default_target() -> Path:
    """Return MuseScore's default user plugin directory for this platform."""
    home = Path.home()
    # MuseScore Studio 4 uses Documents/MuseScore4/Plugins on Windows, macOS,
    # and Linux. A custom location chosen in Preferences > Folders > Plugins can
    # be passed with --target.
    return home / "Documents" / "MuseScore4" / "Plugins"


def candidate_targets() -> list[Path]:
    home = Path.home()
    return [
        default_target(),
        home / "Documents" / "MuseScore4 Development" / "Plugins",
        home / "Documents" / "MuseScore3" / "Plugins",
    ]


def provision(source_text: str, token: str) -> str:
    """Return the plugin source with the session token substituted in."""
    if TOKEN_PLACEHOLDER not in source_text:
        raise SystemExit(
            f"The plugin source does not contain {TOKEN_PLACEHOLDER}; it cannot "
            "be provisioned with a session token."
        )
    if '"' in token or "\\" in token or "\n" in token:
        # The token is substituted into a QML string literal.
        raise SystemExit("The session token contains a character that cannot be quoted.")
    return source_text.replace(TOKEN_PLACEHOLDER, token)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=Path, default=None)
    parser.add_argument(
        "--no-token",
        action="store_true",
        help="skip provisioning the shared session token file",
    )
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    args = parser.parse_args()

    source = ROOT / "musescore-mcp-websocket.qml"
    if not source.exists():
        raise SystemExit(f"Plugin source not found: {source}")

    target_dir = (args.target or default_target()).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name

    source_text = source.read_text(encoding="utf-8")
    token: str | None = None
    if not args.no_token:
        token = Settings.from_env().session_token
        installed_text = provision(source_text, token)
    else:
        installed_text = source_text

    replaced = target.exists()
    backup: Path | None = None
    if replaced and target.read_text(encoding="utf-8") != installed_text:
        # Keep one backup so a user can compare or roll back deliberately.
        backup = target.with_suffix(".qml.previous")
        shutil.copy2(target, backup)
    target.write_text(installed_text, encoding="utf-8")
    if token and os.name != "nt":
        # The installed copy holds the session token.
        os.chmod(target, 0o600)

    stale_token_file = target_dir / ".musescore-mcp-token"
    if stale_token_file.exists():
        # A token file next to the plugin is never read by it. Remove it
        # rather than leaving a secret behind that nothing uses.
        stale_token_file.unlink()

    report = {
        "plugin_source": str(source),
        "plugin_installed": str(target),
        "plugin_directory": str(target_dir),
        "replaced_existing": replaced,
        "backup": str(backup) if backup else None,
        "token_provisioned": bool(token),
        "workspace_token_file": str(Settings.from_env().workspace_dir / TOKEN_FILE_NAME),
        "next_steps": [
            "Fully quit MuseScore Studio if it is running; reloading plugins is "
            "not sufficient after the QML file changes.",
            "Start MuseScore Studio 4.4 or newer.",
            "Open Plugins > Manage plugins and enable "
            "'MuseScore Scribe MCP Bridge'.",
            "Run Plugins > MuseScore Scribe MCP Bridge once per MuseScore "
            "session to start the local bridge.",
        ],
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(target)
        if backup:
            print(f"previous version backed up to {backup}")
        if token:
            print("session token provisioned into the installed plugin")
        else:
            print(
                "installed without a session token; the bridge will accept the "
                "first token it is offered"
            )
        print(
            "Requires MuseScore Studio 4.4+. Fully restart MuseScore, then open "
            "Plugins > Manage plugins, enable the bridge, and run it once per session."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

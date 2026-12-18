#!/usr/bin/env python3
"""Check a local MuseScore Scribe MCP installation without editing a score."""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_MUSESCORE_VERSION = "4.4.0+"
EXPECTED_PROTOCOL_VERSION = "1.0"
sys.path.insert(0, str(ROOT))
# The version the server should report is the one pyproject.toml declares,
# read here rather than repeated as a constant.
EXPECTED_SERVER_VERSION = __import__("re").search(  # tomllib is 3.11+; this runs on 3.10
    r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"),
    __import__("re").M).group(1)


def distribution_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def main() -> int:
    checks: list[dict[str, object]] = []
    dependencies = (
        ("pydantic", "pydantic"),
        ("websockets", "websockets"),
        ("mcp", "mcp"),
        ("mcp_types", "mcp-types"),
    )
    for module_name, distribution_name in dependencies:
        try:
            importlib.import_module(module_name)
            checks.append(
                {
                    "check": module_name,
                    "ok": True,
                    "version": distribution_version(distribution_name),
                }
            )
        except Exception as exc:
            checks.append({"check": module_name, "ok": False, "error": str(exc)})

    try:
        from mcp.server import MCPServer  # noqa: F401
        from mcp_types import ToolAnnotations  # noqa: F401

        checks.append({"check": "mcp_v2_api", "ok": True})
    except Exception as exc:
        checks.append({"check": "mcp_v2_api", "ok": False, "error": str(exc)})

    try:
        server_module = importlib.import_module("server")
        version = getattr(server_module, "SERVER_VERSION", None)
        checks.append(
            {
                "check": "server_registration",
                "ok": version == EXPECTED_SERVER_VERSION,
                "server_version": version,
            }
        )
    except Exception as exc:
        checks.append({"check": "server_registration", "ok": False, "error": str(exc)})

    qml = ROOT / "musescore-mcp-websocket.qml"
    qml_text = qml.read_text(encoding="utf-8") if qml.exists() else ""
    required_qml_markers = [
        "api.websocketserver",
        f'readonly property string protocolVersion: "{EXPECTED_PROTOCOL_VERSION}"',
        'property string provisionedToken:',
        "function applyLiveChunk",
        "function beginLiveSession",
        "function replaceInstrumentCommand",
        "curScore.replaceInstrument",
    ]
    checks.append(
        {
            "check": "qml_bridge",
            "ok": qml.exists() and all(marker in qml_text for marker in required_qml_markers),
            "path": str(qml),
            "protocol_version": EXPECTED_PROTOCOL_VERSION,
        }
    )
    checks.append(
        {
            "check": "qml_musescore_api_level",
            # The plugin states the oldest MuseScore it will run on; the value
            # here has to match it, or the doctor reports a problem that is only
            # a mismatch between two constants.
            "ok": f'property string minimumMuseScoreVersion: '
            f'"{REQUIRED_MUSESCORE_VERSION.rstrip("+")}"' in qml_text,
            "required_musescore_version": REQUIRED_MUSESCORE_VERSION,
        }
    )
    missing_markers = [item for item in required_qml_markers if item not in qml_text]
    if missing_markers:
        checks.append({"check": "qml_missing_markers", "ok": False, "missing": missing_markers})
    checks.append(
        {
            "check": "python",
            "ok": sys.version_info >= (3, 10),
            "version": platform.python_version(),
        }
    )

    try:
        from src.config import Settings

        workspace = Settings.from_env().workspace_dir
    except Exception:
        from src.config import default_workspace

        workspace = default_workspace()

    try:
        workspace.mkdir(parents=True, exist_ok=True)
        probe = workspace / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append({"check": "default_workspace_writable", "ok": True, "path": str(workspace)})
    except OSError as exc:
        checks.append(
            {
                "check": "default_workspace_writable",
                "ok": False,
                "path": str(workspace),
                "error": str(exc),
            }
        )

    # What the MCP tool check_musescore_setup reports, for the person setting
    # up. Advisory here: MuseScore or poppler may legitimately be absent where
    # this runs (CI, a server without a desktop), so it does not fail the run.
    try:
        import asyncio

        from src.config import Settings
        from src.diagnostics import setup_report

        advice = asyncio.run(setup_report(Settings.from_env()))
        checks.append({"check": "setup_advice", "ok": True,
                       "summary": advice["summary"], "to_fix": advice["to_fix"],
                       # the optional programs, found or not: Audiveris, copisteria
                       "optional": {item["check"]: bool(item.get("found"))
                                    for item in advice["checks"] if item.get("optional")}})
    except Exception as exc:
        checks.append({"check": "setup_advice", "ok": True, "unavailable": str(exc)})

    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(bool(item["ok"]) for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

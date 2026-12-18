#!/usr/bin/env python3
"""Run the repository's headless release checks.

This gate deliberately excludes a real MuseScore GUI session: use
``scripts/gui_runtime_test.py`` against a running MuseScore for that, and
``docs/GUI_TEST_CHECKLIST.md`` for the manual pass. Everything here runs on a
machine with no MuseScore at all, which is what CI has.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10, which the plugin supports, has no tomllib
    tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]


def run(name: str, command: list[str]) -> dict[str, object]:
    proc = subprocess.run(command, cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True)
    if proc.stdout:
        print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, end="", file=sys.stderr)
    result = {"check": name, "ok": proc.returncode == 0, "returncode": proc.returncode}
    if proc.returncode != 0:
        raise SystemExit(json.dumps(result))
    return result


def static_checks() -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    # Parse shipped JSON and TOML files.
    for path in sorted(ROOT.rglob("*.json")):
        if ".venv" in path.parts:
            continue
        json.loads(path.read_text(encoding="utf-8"))
    toml_checked = tomllib is not None
    for path in sorted(ROOT.rglob("*.toml")) if toml_checked else []:
        if ".venv" in path.parts:
            continue
        tomllib.loads(path.read_text(encoding="utf-8"))
    results.append({"check": "json_toml_parse", "ok": True,
                    **({} if toml_checked else {"toml": "skipped: no tomllib before 3.11"})})

    # the README is the short version; the topics a release must document can be
    # in it or in the guide it points to
    readme = "\n".join((ROOT / name).read_text(encoding="utf-8")
                        for name in ("README.md", "docs/GUIDE.md"))
    required = [
        "Offline mode",
        "Interactive quick start",
        "mode=\"adaptive\"",
        "Codex configuration",
        "Claude Code configuration",
        "Claude Desktop configuration",
        "import_musicxml",
        "generate_mxl",
        "create_score_checkpoint",
        "range_tier",
    ]
    missing = [item for item in required if item not in readme]
    if missing:
        raise SystemExit(f"README and docs/GUIDE.md are missing required release topics: {missing}")
    results.append({"check": "readme_release_topics", "ok": True})

    if (ROOT / "examples").exists():
        raise SystemExit("Generic release must not contain an examples directory")
    results.append({"check": "no_score_specific_examples", "ok": True})

    stale = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if ("musescore-" + "mcp-suite") in text or ("MuseScore MCP " + "Suite") in text:
            stale.append(str(path.relative_to(ROOT)))
    if stale:
        raise SystemExit(f"Stale package naming remains in: {stale}")
    results.append({"check": "release_naming", "ok": True})

    plugin = ROOT / "musescore-mcp-websocket.qml"
    plugin_bytes = plugin.read_bytes()
    if b"\x00" in plugin_bytes:
        # A NUL byte makes every text tool treat the plugin as binary: grep goes
        # silent, diffs stop working, and a review cannot read it.
        raise SystemExit("musescore-mcp-websocket.qml contains a NUL byte")
    plugin_text = plugin_bytes.decode("utf-8")
    if "@MCP_SESSION_TOKEN@" not in plugin_text:
        raise SystemExit(
            "musescore-mcp-websocket.qml is missing the @MCP_SESSION_TOKEN@ "
            "placeholder; an installed copy with a real token must never be "
            "committed or released."
        )
    results.append({"check": "plugin_is_text_and_unprovisioned", "ok": True})

    documents = [
        "README.md",
        "CHANGELOG.md",
        "COMPATIBILITY.md",
        "GUI_TEST_RESULTS.md",
    ]
    missing_documents = [name for name in documents if not (ROOT / name).is_file()]
    if missing_documents:
        raise SystemExit(f"release documents are missing: {missing_documents}")
    results.append({"check": "release_documents_present", "ok": True})

    return results


def main() -> int:
    results = static_checks()
    results.append(run("compileall", [sys.executable, "-m", "compileall", "-q", "server.py", "src", "scripts", "tests"]))
    results.append(run("ruff", [sys.executable, "-m", "ruff", "check", "."]))
    results.append(run("mypy", [sys.executable, "-m", "mypy"]))
    # subprocess helper intentionally inherits the current environment; ROOT is
    # also the current directory, which makes src importable for pytest.
    results.append(run("pytest", [sys.executable, "-m", "pytest", "-q"]))
    results.append(run("doctor", [sys.executable, "scripts/doctor.py"]))
    results.append(run("smoke_test", [sys.executable, "scripts/smoke_test.py"]))
    # The server is started for real, over stdio, with a tool call: importing the
    # module is not evidence that it runs.
    results.append(run("server_startup", [sys.executable, "scripts/check_server_startup.py"]))
    if os.name != "nt":
        results.append(run("shell_syntax_setup", ["sh", "-n", "setup.sh"]))
        results.append(run("shell_syntax_start", ["sh", "-n", "start_server.sh"]))
    print(json.dumps({"ok": True, "checks": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

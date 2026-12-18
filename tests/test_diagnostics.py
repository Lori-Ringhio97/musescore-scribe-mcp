"""The setup report says what works and what to change."""

from __future__ import annotations

import asyncio

from src.diagnostics import setup_report


def test_a_working_installation_reports_ready_except_what_is_missing(settings) -> None:
    report = asyncio.run(setup_report(settings))
    names = {check["check"]: check for check in report["checks"]}
    assert names["smoke_test"]["ok"] is True
    assert names["workspace_writable"]["ok"] is True
    assert "page_reading_tools" in names and "musescore_command_line" in names
    # every failed check carries a fix in words, and is listed under to_fix
    for check in report["checks"]:
        if not check["ok"]:
            assert check["fix"]
    assert [item["check"] for item in report["to_fix"]] == \
        [check["check"] for check in report["checks"] if not check["ok"]]
    assert report["ready"] == (not report["to_fix"])


def test_a_bridge_that_is_not_running_is_not_a_failure(settings) -> None:
    async def ping():
        raise ConnectionRefusedError("connection refused")

    report = asyncio.run(setup_report(settings, ping))
    [bridge] = [check for check in report["checks"] if check["check"] == "musescore_bridge"]
    assert bridge["ok"] is True and bridge["found"]["running"] is False
    assert "Plugins" in bridge["note"]


def test_a_running_bridge_reports_its_version(settings) -> None:
    async def ping():
        return {"bridgeVersion": "1.0.0"}

    report = asyncio.run(setup_report(settings, ping))
    [bridge] = [check for check in report["checks"] if check["check"] == "musescore_bridge"]
    assert bridge["found"] == {"running": True, "bridge_version": "1.0.0"}


def test_audiveris_is_optional_and_found_when_named(settings, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", str(tmp_path / "missing"))
    report = asyncio.run(setup_report(settings))
    [missing] = [check for check in report["checks"] if check["check"] == "audiveris"]
    assert missing["ok"] is True and missing["optional"] and "releases" in missing["note"]
    program = tmp_path / "Audiveris"
    program.write_text("")
    monkeypatch.setenv("AUDIVERIS_EXECUTABLE", str(program))
    report = asyncio.run(setup_report(settings))
    [found] = [check for check in report["checks"] if check["check"] == "audiveris"]
    assert found["found"] == {"command": str(program)}


def test_scores_out_of_reach_are_explained(make_settings, tmp_path) -> None:
    only_workspace = make_settings(allowed_roots=(tmp_path / "workspace",))
    report = asyncio.run(setup_report(only_workspace))
    [folders] = [check for check in report["checks"] if check["check"] == "score_folders"]
    assert folders["ok"] is False and "MUSESCORE_MCP_ALLOWED_ROOTS" in folders["fix"]


def test_without_numpy_the_server_starts_and_only_the_page_tools_are_missing(tmp_path) -> None:
    """numpy is an optional extra: the server and its setup report must run without it."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    from test_server_registration import EXPECTED_TOOLS

    root = Path(__file__).resolve().parents[1]
    script = r"""
import asyncio, json, sys

class NoNumpy:
    def find_spec(self, name, path=None, target=None):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("numpy is not installed")

sys.meta_path.insert(0, NoNumpy())
import server
from src.diagnostics import setup_report
from src.musescore_versions import Versions

Versions.candidates = lambda self: []      # this machine's MuseScores are not the point

async def main():
    tools = [tool.name for tool in await server.mcp.list_tools()]
    report = await setup_report(server.settings)
    checks = {check["check"]: check for check in report["checks"]}
    print(json.dumps({"tools": tools, "numpy": "numpy" in sys.modules,
                      "page_reading": checks["page_reading_tools"]}))

asyncio.run(main())
"""
    environment = dict(os.environ, MUSESCORE_MCP_WORKSPACE=str(tmp_path / "workspace"),
                       PYTHONPATH=str(root), MUSESCORE_MCP_DISCOVER="0")
    done = subprocess.run([sys.executable, "-c", script], cwd=root, env=environment,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    found = json.loads(done.stdout.strip().splitlines()[-1])
    assert found["numpy"] is False
    assert set(found["tools"]) == EXPECTED_TOOLS
    assert found["page_reading"]["ok"] is False
    assert "numpy" in found["page_reading"]["found"]["reason"]


def test_the_report_names_the_musescore_the_renderer_runs_without_discovery(
        make_settings, tmp_path, monkeypatch) -> None:
    """With MUSESCORE_MCP_DISCOVER=0 the exports run the first name found, not the
    newest MuseScore installed, and the report must say so."""
    import os
    import stat

    import pytest

    from src.diagnostics import musescore
    from src.musescore_versions import Versions

    if os.name == "nt":
        pytest.skip("the stand-in MuseScore is a shell script")
    folder = tmp_path / "bin"
    folder.mkdir()
    named = folder / "musescore4"
    named.write_text("#!/bin/sh\necho 'MuseScore4 4.7.6'\n", encoding="utf-8")
    named.chmod(named.stat().st_mode | stat.S_IXUSR)
    newer = folder / "MuseScore-4.7.8.AppImage"
    newer.write_text("#!/bin/sh\necho 'MuseScore4 4.7.8'\n", encoding="utf-8")
    newer.chmod(newer.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(Versions, "candidates", lambda self: [str(newer), str(named)])

    off = musescore(make_settings(discover_musescore=False, musescore_candidates=(str(named),)))
    assert off["found"]["path"] == str(named.resolve())
    assert off["found"]["version"] == "4.7.6"
    assert "MUSESCORE_MCP_DISCOVER=0" in off["found"]["chosen_by"]

    on = musescore(make_settings(discover_musescore=True, musescore_candidates=(str(named),)))
    assert on["found"]["path"] == str(newer.resolve())
    assert on["found"]["chosen_by"] == "newest installed"

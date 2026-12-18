"""The MCP surface, registered with the real SDK rather than a stand-in.

A stub in place of ``MCPServer`` would pass even when the real SDK rejects a
registration, so the surface is inspected through the installed SDK's own
listing calls.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {
    # connection
    "connect_to_musescore",
    "get_musescore_status",
    "get_musescore_capabilities",
    "ping_musescore",
    "get_musescore_mcp_configuration",
    # lifecycle
    "list_open_scores",
    "open_score_in_musescore",
    "save_current_score",
    "save_current_score_as",
    "export_current_score",
    "close_current_score",
    "set_musescore_concert_pitch",
    "set_musescore_score_metadata",
    # inspection
    "get_current_score_metadata",
    "get_current_score_range",
    # catalog
    "search_instruments",
    "get_instrument",
    "list_instrument_families",
    "list_percussion_sounds",
    "get_percussion_sound",
    # canonical documents
    "create_score",
    "initialize_score",
    "list_score_documents",
    "set_active_score",
    "get_score",
    "get_score_schema",
    "replace_score",
    "apply_score_patch",
    "enter_score_measures",
    "validate_score_document",
    "check_score_desks",
    "check_score_figures",
    "check_score_chords",
    "check_score_reprises",
    # an existing MuseScore file
    "get_musescore_installation",
    "read_score_file_staff",
    "read_score_file_notation",
    "correct_score_file_measures",
    "delete_score_file_bars",
    "edit_score_file_marks",
    "check_score_bars_against_page",
    "proof_score_against_page",
    "get_score_notation",
    "get_transcription_method",
    "get_musescore_selection",
    "check_musescore_setup",
    "compare_scores",
    "mark_score_differences",
    "check_score_transpositions",
    "check_score_courtesy_accidentals",
    "check_score_reading_risks",
    "add_score_courtesy_accidentals",
    "add_score_rehearsal_marks_to_parts",
    "clear_score_key_signature",
    "add_score_parts_from_musicxml",
    "lay_out_score_jumps",
    "lay_out_score_like_source",
    "set_score_drum_kit",
    "export_score",
    "export_score_parts",
    "list_score_parts",
    "divide_score_desk",
    "add_score_doubling",
    "generate_musicxml",
    "import_musicxml",
    "generate_mxl",
    "roundtrip_musicxml",
    # recovery
    "create_score_checkpoint",
    "list_score_checkpoints",
    "restore_score_checkpoint",
    "get_score_history",
    "get_workspace_integrity",
    # synchronization
    "sync_score_to_musescore",
    "refresh_live_score",
    "preview_live_replacement",
    "get_synchronization_capabilities",
    "get_live_score_status",
    # transposition and ranges
    "replace_score_instrument",
    "check_score_part_range",
    "suggest_score_part_octaves",
    "replace_current_musescore_instrument",
    # rendering and files
    "render_score_document",
    "save_score_document_file",
    "delete_score_document",
    # compact measure notation
    "parse_measure_notation",
    # low-level fallback
    "undo_musescore",
    "redo_musescore",
    "add_note_at",
    "add_rest_at",
    "append_measures_in_musescore",
    "select_measure_in_musescore",
    # a first draft from Audiveris, where the user has installed it
    "recognize_score_pages",
    "set_score_typography",
    "rename_score_part",
    "set_score_credits",
    # a PDF a notation program wrote, where mutool is installed to read it
    "read_engraved_pdf",
}

# Page measurement needs numpy and poppler's pdftoppm. The server registers
# these tools only where both are present, so the expected surface follows the
# machine rather than pretending: a build without them is a valid build.
PAGE_MEASUREMENT_TOOLS = {
    "evaluate_score_reading",
    "measure_score_page",
    "read_score_staff",
    "render_score_staff",
    "render_score_band",
    "measure_score_hairpin",
}

EXPECTED_RESOURCES = {
    "musescore://score/schema",
    "musescore://workflow/pdf-transcription",
    "musescore://notation/grammar",
    "musescore://instruments/catalog",
}

EXPECTED_PROMPTS = ["transcribe_pdf_score", "replace_instrument_prompt"]


def _surface(tmp_path: Path) -> dict[str, object]:
    """Import the server in a subprocess and list its real MCP surface."""
    script = r"""
import asyncio, json
import server

async def main():
    tools = await server.mcp.list_tools()
    resources = await server.mcp.list_resources()
    prompts = await server.mcp.list_prompts()
    print(json.dumps({
        "version": server.SERVER_VERSION,
        "name": server.mcp.name,
        "tools": [item.name for item in tools],
        "descriptions": {item.name: (item.description or "") for item in tools},
        "parameters": {item.name: {name: schema.get("description", "")
                                   for name, schema in item.input_schema.get(
                                       "properties", {}).items()}
                       for item in tools},
        "resources": [str(item.uri) for item in resources],
        "prompts": [item.name for item in prompts],
    }))

asyncio.run(main())
"""
    environment = dict(os.environ)
    environment["MUSESCORE_MCP_WORKSPACE"] = str(tmp_path / "workspace")
    environment["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def surface(tmp_path_factory) -> dict[str, object]:
    return _surface(tmp_path_factory.mktemp("registration"))


def test_server_identity(surface: dict[str, object]) -> None:
    assert surface["version"] == "1.0.0"
    assert surface["name"] == "MuseScore Scribe MCP"


def test_tool_surface_matches_exactly(surface: dict[str, object]) -> None:
    from src.tools import omr_available

    tools = list(surface["tools"])  # type: ignore[arg-type]
    assert len(tools) == len(set(tools)), "duplicate tool registration"
    expected = set(EXPECTED_TOOLS)
    ready, _reason = omr_available()
    if ready:
        expected |= PAGE_MEASUREMENT_TOOLS
    assert set(tools) == expected, {
        "unexpected": sorted(set(tools) - expected),
        "missing": sorted(expected - set(tools)),
    }


def test_every_tool_has_a_description(surface: dict[str, object]) -> None:
    descriptions: dict[str, str] = surface["descriptions"]  # type: ignore[assignment]
    empty = sorted(name for name, text in descriptions.items() if not text.strip())
    assert empty == []


def test_every_parameter_has_a_description(surface: dict[str, object]) -> None:
    """The SDK does not read docstrings into the schema; src/tools/parameters.py does."""
    parameters: dict[str, dict[str, str]] = surface["parameters"]  # type: ignore[assignment]
    bare = sorted(f"{tool}.{name}" for tool, names in parameters.items()
                  for name, text in names.items() if not text.strip())
    assert bare == [], "describe these in src/tools/parameters.py"


def test_the_parameter_table_describes_only_real_parameters(
        surface: dict[str, object]) -> None:
    from src.tools import omr_available
    from src.tools.parameters import DESCRIPTIONS, OVERRIDES

    parameters: dict[str, dict[str, str]] = surface["parameters"]  # type: ignore[assignment]
    ready, _reason = omr_available()
    # without numpy or poppler the page tools are not registered at all
    absent = set() if ready else PAGE_MEASUREMENT_TOOLS
    stale = sorted(f"{tool}.{name}" for tool, names in OVERRIDES.items()
                   if tool not in absent
                   for name in names if name not in parameters.get(tool, {}))
    assert stale == [], "overrides for parameters no tool has"
    if ready:
        used = {name for names in parameters.values() for name in names}
        assert sorted(set(DESCRIPTIONS) - used) == [], "descriptions no tool uses"


def test_resources_and_prompts(surface: dict[str, object]) -> None:
    assert set(surface["resources"]) == EXPECTED_RESOURCES  # type: ignore[arg-type]
    assert surface["prompts"] == EXPECTED_PROMPTS


def test_registration_uses_the_installed_sdk() -> None:
    """Guard against re-introducing a stubbed MCPServer in this test."""
    from mcp.server import MCPServer

    import server as server_module

    assert isinstance(server_module.mcp, MCPServer)
    assert server_module.mcp.__class__.__module__.startswith("mcp.")


def test_tool_callables_are_asynchronous_where_they_touch_the_bridge() -> None:
    """Bridge tools must be coroutines so the event loop is never blocked."""
    import inspect

    import server as server_module

    async def main():
        return await server_module.mcp.list_tools()

    tools = asyncio.run(main())
    names = {tool.name for tool in tools}
    assert "connect_to_musescore" in names
    # The registered callables live on the tool manager; the public listing only
    # exposes metadata, so the check is on the source modules instead.
    from src.tools import connection, inspection, legacy, lifecycle

    for module in (connection, inspection, legacy, lifecycle):
        source = inspect.getsource(module)
        assert "await client.send_command" in source

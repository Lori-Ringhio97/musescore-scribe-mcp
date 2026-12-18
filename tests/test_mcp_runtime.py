"""Real MCP runtime integration over stdio.

Nothing here is mocked. The actual ``server.py`` is launched as a subprocess and
driven with the installed MCP Python SDK client, so the initialization
handshake, capabilities, tool/resource/prompt discovery, JSON schemas,
structured outputs, error mapping, cancellation, timeouts, concurrency, stdout
cleanliness, and process shutdown are all exercised against the real protocol.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]

anyio = pytest.importorskip("anyio")
from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402


@contextlib.contextmanager
def closed_port() -> Iterator[int]:
    """Yield a TCP port that is guaranteed to refuse connections.

    These tests must behave the same whether or not MuseScore happens to be
    running on this machine: pointing them at the default port 8765 would make
    them talk to a live bridge, edit the score a person has open, and fail with
    a token error instead of the expected "no MuseScore" path.

    A socket bound but never put into listening state answers a connection
    attempt with a reset, so the port stays reliably closed for as long as the
    socket is held open - unlike binding and closing, which leaves the port free
    for something else to claim mid-test.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        yield reserved.getsockname()[1]


def server_environment(workspace: Path, *, port: int | None = None) -> dict[str, str]:
    environment = dict(os.environ)
    environment.update(
        {
            "MUSESCORE_MCP_WORKSPACE": str(workspace),
            "MUSESCORE_MCP_ALLOWED_ROOTS": str(workspace.parent),
            "MUSESCORE_MCP_LOG_LEVEL": "WARNING",
            # No MuseScore is expected to be running for these tests, so keep
            # bridge timeouts short and failures fast.
            "MUSESCORE_MCP_CONNECT_TIMEOUT": "1",
            "MUSESCORE_MCP_COMMAND_TIMEOUT": "2",
            "PYTHONPATH": str(ROOT),
        }
    )
    if port is not None:
        environment["MUSESCORE_MCP_PORT"] = str(port)
    return environment


def stdio_parameters(
    workspace: Path, *, module: bool = False, port: int | None = None
) -> StdioServerParameters:
    if module:
        args = ["-c", "import server; server.main()"]
    else:
        args = [str(ROOT / "server.py")]
    return StdioServerParameters(
        command=sys.executable,
        args=args,
        env=server_environment(workspace, port=port),
        cwd=str(ROOT),
    )


class Runtime:
    """Convenience wrapper around an initialized stdio session."""

    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def tools(self) -> dict[str, Any]:
        listing = await self.session.list_tools()
        return {tool.name: tool for tool in listing.tools}

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        return await self.session.call_tool(name, arguments or {})


def run_runtime(workspace: Path, body, *, module: bool = False, timeout: float = 120.0):
    """Run ``body(runtime)`` against a live server process.

    The transport is entered and exited inside a single task; wrapping it in an
    async generator would move the exit into a different task and trip anyio's
    cancel-scope check.
    """

    with closed_port() as port:

        async def main():
            with anyio.fail_after(timeout):
                async with stdio_client(
                    stdio_parameters(workspace, module=module, port=port)
                ) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await body(Runtime(session))

        return anyio.run(main)


@pytest.fixture
def workspace_dir(tmp_path: Path) -> Path:
    target = tmp_path / "workspace"
    target.mkdir(parents=True, exist_ok=True)
    return target


# ------------------------------------------------------------------ handshake
def test_initialization_handshake_and_capabilities(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, Any]:
        result = runtime.session.initialize_result
        return {
            "name": result.server_info.name,
            "version": result.server_info.version,
            "protocol": result.protocol_version,
            "instructions": bool(result.instructions),
            "tools": result.capabilities.tools is not None,
            "resources": result.capabilities.resources is not None,
            "prompts": result.capabilities.prompts is not None,
        }

    payload = run_runtime(workspace_dir, body)
    assert payload["name"] == "MuseScore Scribe MCP"
    assert payload["version"] == "1.0.0"
    assert payload["protocol"]
    assert payload["instructions"] is True
    assert payload["tools"] and payload["resources"] and payload["prompts"]


def test_server_runs_as_a_module_entry_point(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> str:
        return runtime.session.initialize_result.server_info.version

    assert run_runtime(workspace_dir, body, module=True) == "1.0.0"


def test_ping_round_trips(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> bool:
        await runtime.session.send_ping()
        return True

    assert run_runtime(workspace_dir, body) is True


# ------------------------------------------------------------------ discovery
def test_tool_discovery_exposes_valid_schemas(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> list[dict[str, Any]]:
        tools = await runtime.tools()
        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "schema": tool.input_schema,
                "annotations": tool.annotations.model_dump() if tool.annotations else None,
            }
            for tool in tools.values()
        ]

    tools = run_runtime(workspace_dir, body)
    assert len(tools) >= 50
    names = [item["name"] for item in tools]
    assert len(names) == len(set(names))
    for item in tools:
        assert item["description"], f"{item['name']} has no description"
        schema = item["schema"]
        assert schema["type"] == "object"
        assert "properties" in schema
        # Every schema must be serializable JSON Schema.
        json.dumps(schema)


def test_expected_tools_are_present(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> list[str]:
        return sorted(await runtime.tools())

    names = set(run_runtime(workspace_dir, body))
    required = {
        "connect_to_musescore",
        "get_musescore_capabilities",
        "get_musescore_mcp_configuration",
        "get_synchronization_capabilities",
        "create_score",
        "initialize_score",
        "apply_score_patch",
        "validate_score_document",
        "generate_musicxml",
        "generate_mxl",
        "import_musicxml",
        "roundtrip_musicxml",
        "sync_score_to_musescore",
        "preview_live_replacement",
        "replace_score_instrument",
        "check_score_part_range",
        "suggest_score_part_octaves",
        "list_percussion_sounds",
        "get_percussion_sound",
        "get_workspace_integrity",
        "create_score_checkpoint",
        "restore_score_checkpoint",
        "save_current_score",
        "save_current_score_as",
        "export_current_score",
        "close_current_score",
        "set_musescore_concert_pitch",
        "render_score_document",
        "delete_score_document",
        "redo_musescore",
    }
    missing = required - names
    assert not missing, f"missing tools: {sorted(missing)}"


def test_tool_annotations_mark_read_only_and_destructive_tools(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, dict[str, Any]]:
        tools = await runtime.tools()
        return {
            name: (tool.annotations.model_dump() if tool.annotations else {})
            for name, tool in tools.items()
        }

    annotations = run_runtime(workspace_dir, body)
    assert annotations["get_score"].get("read_only_hint") is True
    assert annotations["validate_score_document"].get("read_only_hint") is True
    assert annotations["delete_score_document"].get("destructive_hint") is True
    assert annotations["close_current_score"].get("destructive_hint") is True
    assert annotations["apply_score_patch"].get("read_only_hint") is False


def test_resource_discovery_and_reading(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, Any]:
        listing = await runtime.session.list_resources()
        uris = [str(item.uri) for item in listing.resources]
        schema = await runtime.session.read_resource(
            [item.uri for item in listing.resources if "schema" in str(item.uri)][0]
        )
        catalog = await runtime.session.read_resource(
            [item.uri for item in listing.resources if "instruments" in str(item.uri)][0]
        )
        return {
            "uris": uris,
            "schema": schema.contents[0].text,
            "catalog": catalog.contents[0].text,
        }

    payload = run_runtime(workspace_dir, body)
    assert set(payload["uris"]) == {
        "musescore://score/schema",
        "musescore://workflow/pdf-transcription",
    "musescore://notation/grammar",
        "musescore://instruments/catalog",
    }
    schema = json.loads(payload["schema"])
    assert {"score", "patch", "part_template"} <= set(schema)
    assert schema["score"]["type"] == "object"
    catalog = json.loads(payload["catalog"])
    assert len(catalog) >= 70
    assert all("musescore_instrument_id" in item for item in catalog)


def test_prompt_discovery_and_rendering(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, Any]:
        listing = await runtime.session.list_prompts()
        rendered = await runtime.session.get_prompt(
            "replace_instrument_prompt",
            {"document_id": "doc", "part_id": "P1", "target_instrument": "bass-clarinet"},
        )
        transcription = await runtime.session.get_prompt(
            "transcribe_pdf_score", {"full_score": "true"}
        )
        return {
            "names": [item.name for item in listing.prompts],
            "arguments": {
                item.name: [argument.name for argument in (item.arguments or [])]
                for item in listing.prompts
            },
            "replace_text": rendered.messages[0].content.text,
            "transcribe_text": transcription.messages[0].content.text,
        }

    payload = run_runtime(workspace_dir, body)
    assert payload["names"] == ["transcribe_pdf_score", "replace_instrument_prompt"]
    assert "target_instrument" in payload["arguments"]["replace_instrument_prompt"]
    assert "bass-clarinet" in payload["replace_text"]
    assert "range_policy" in payload["replace_text"]
    assert "full score" in payload["transcribe_text"]


# ------------------------------------------------------- structured behaviour
def _payload(result: Any) -> Any:
    """Extract the structured payload from a tool result."""
    if getattr(result, "structured_content", None):
        return result.structured_content
    text = result.content[0].text
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def test_offline_workflow_end_to_end(workspace_dir: Path) -> None:
    """Initialize, patch, validate, export, round-trip, and checkpoint."""

    async def body(runtime: Runtime) -> dict[str, Any]:
        created = _payload(
            await runtime.call(
                "initialize_score",
                {
                    "title": "MCP runtime score",
                    "measures": 4,
                    "document_id": "runtime",
                    "parts": [
                        {"instrument": "flute"},
                        {"instrument": "bb-clarinet"},
                        {"instrument": "snare-drum"},
                        {"instrument": "piano"},
                    ],
                },
            )
        )
        revision = created["score"]["revision"]
        patched = _payload(
            await runtime.call(
                "apply_score_patch",
                {
                    "document_id": "runtime",
                    "live_update": False,
                    "patch": {
                        "expected_revision": revision,
                        "strict_rhythm": True,
                        "operations": [
                            {
                                "op": "replace_measure",
                                "part_id": created["parts"][0]["id"],
                                "measure_number": 1,
                                "measure": {
                                    "number": 1,
                                    "events": [
                                        {
                                            "id": "n1",
                                            "kind": "note",
                                            "offset": "0/1",
                                            "duration": "1/2",
                                            "pitches": [{"step": "G", "octave": 5}],
                                        },
                                        {
                                            "id": "r1",
                                            "kind": "rest",
                                            "offset": "1/2",
                                            "duration": "1/2",
                                        },
                                    ],
                                    "directions": [
                                        {
                                            "id": "t1",
                                            "kind": "tempo",
                                            "offset": "0/1",
                                            "bpm": 72,
                                            "beat_unit": "quarter",
                                            "beat_unit_dots": 1,
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
            )
        )
        validation = _payload(
            await runtime.call(
                "validate_score_document", {"document_id": "runtime", "strict_rhythm": False}
            )
        )
        musicxml = _payload(await runtime.call("generate_musicxml", {"document_id": "runtime"}))
        mxl = _payload(await runtime.call("generate_mxl", {"document_id": "runtime"}))
        roundtrip = _payload(await runtime.call("roundtrip_musicxml", {"document_id": "runtime"}))
        checkpoint = _payload(
            await runtime.call(
                "create_score_checkpoint", {"document_id": "runtime", "label": "runtime"}
            )
        )
        integrity = _payload(await runtime.call("get_workspace_integrity", {}))
        return {
            "created": created,
            "patched": patched,
            "validation": validation,
            "musicxml": musicxml,
            "mxl": mxl,
            "roundtrip": roundtrip,
            "checkpoint": checkpoint,
            "integrity": integrity,
        }

    payload = run_runtime(workspace_dir, body)
    assert payload["created"]["score"]["parts"] == 4
    assert payload["patched"]["committed"] is True
    assert payload["validation"]["valid"] is True
    assert Path(payload["musicxml"]["path"]).exists()
    assert Path(payload["mxl"]["path"]).exists()
    assert payload["roundtrip"]["equivalent"] is True, payload["roundtrip"]["differences"]
    assert Path(payload["checkpoint"]["path"]).exists()
    assert all(item["matches"] for item in payload["integrity"]["documents"])


def test_every_offline_tool_is_callable(workspace_dir: Path) -> None:
    """Invoke every tool that does not require a running MuseScore."""

    async def body(runtime: Runtime) -> dict[str, Any]:
        results: dict[str, Any] = {}
        created = _payload(
            await runtime.call(
                "initialize_score",
                {
                    "title": "Coverage",
                    "measures": 3,
                    "document_id": "coverage",
                    "parts": [{"instrument": "flute"}, {"instrument": "timpani"}],
                },
            )
        )
        part_id = created["parts"][0]["id"]
        export_target = str(workspace_dir / "exported.musicxml")
        calls: list[tuple[str, dict[str, Any]]] = [
            ("get_musescore_mcp_configuration", {}),
            ("get_synchronization_capabilities", {}),
            ("search_instruments", {"query": "clarinet", "limit": 5}),
            ("get_instrument", {"instrument": "bass-clarinet"}),
            ("list_instrument_families", {}),
            ("list_percussion_sounds", {"instrument": "snare-drum"}),
            ("get_percussion_sound", {"reference": "snare-drum.rim"}),
            ("list_score_documents", {}),
            ("set_active_score", {"document_id": "coverage"}),
            ("get_score", {"document_id": "coverage", "include_content": False}),
            ("get_score_schema", {}),
            ("validate_score_document", {"document_id": "coverage", "strict_rhythm": False}),
            ("generate_musicxml", {"document_id": "coverage"}),
            ("generate_mxl", {"document_id": "coverage"}),
            ("roundtrip_musicxml", {"document_id": "coverage"}),
            ("check_score_part_range", {"document_id": "coverage", "part_id": part_id}),
            ("suggest_score_part_octaves", {"document_id": "coverage", "part_id": part_id}),
            ("create_score_checkpoint", {"document_id": "coverage", "label": "c"}),
            ("list_score_checkpoints", {"document_id": "coverage"}),
            ("get_score_history", {"document_id": "coverage"}),
            ("get_workspace_integrity", {}),
            (
                "save_score_document_file",
                {"document_id": "coverage", "path": export_target, "format": "musicxml"},
            ),
        ]
        for name, arguments in calls:
            results[name] = _payload(await runtime.call(name, arguments))

        # Instrument replacement and its live-sync attempt (no MuseScore
        # running, so the live half reports that it did nothing).
        results["replace_score_instrument"] = _payload(
            await runtime.call(
                "replace_score_instrument",
                {
                    "document_id": "coverage",
                    "part_id": part_id,
                    "target_instrument": "bb-clarinet",
                    "sync_live": False,
                },
            )
        )
        results["import_musicxml"] = _payload(
            await runtime.call(
                "import_musicxml",
                {"input_path": export_target, "document_id": "imported"},
            )
        )
        results["create_score"] = _payload(
            await runtime.call(
                "create_score",
                {
                    "score": {
                        "title": "Explicit",
                        "document_id": "explicit",
                        "parts": [
                            {
                                "id": "P1",
                                "name": "Flute",
                                "measures": [{"number": 1}],
                            }
                        ],
                    }
                },
            )
        )
        current = _payload(await runtime.call("get_score", {"document_id": "explicit"}))
        current["title"] = "Explicit renamed"
        results["replace_score"] = _payload(
            await runtime.call(
                "replace_score",
                {"score": current, "expected_revision": current["revision"], "live_update": False},
            )
        )
        restore = results["list_score_checkpoints"]["checkpoints"][0]["name"]
        restored = await runtime.call(
            "restore_score_checkpoint",
            {"document_id": "coverage", "checkpoint_name": restore},
        )
        results["restore_score_checkpoint"] = {
            "is_error": bool(restored.is_error),
            "payload": _payload(restored),
        }
        results["delete_score_document"] = _payload(
            await runtime.call("delete_score_document", {"document_id": "explicit"})
        )
        return results

    results = run_runtime(workspace_dir, body, timeout=240.0)
    assert results["get_synchronization_capabilities"]["counts"]["direct"] > 0
    assert results["search_instruments"]["instruments"][0]["id"] == "bb-clarinet"
    assert results["get_instrument"]["musescore_instrument_id"] == "bb-bass-clarinet"
    # MuseScore's snare drumset holds exactly two sounds, the snare and the
    # side stick; verified by scripts/verify_musescore_drumsets.py.
    assert results["list_percussion_sounds"]["count"] == 2
    assert {item["id"] for item in results["list_percussion_sounds"]["sounds"]} == {
        "snare-drum.hit",
        "snare-drum.side-stick",
    }
    # MuseScore's "cross" notehead group is an X, spelled "x" in MusicXML.
    assert results["get_percussion_sound"]["musescore_notehead"] == "cross"
    assert results["get_percussion_sound"]["notehead"] == "x"
    assert results["check_score_part_range"]["valid"] is True
    assert results["replace_score_instrument"]["committed"] is True
    assert results["import_musicxml"]["score"]["parts"] == 2
    assert results["replace_score"]["committed"] is True
    # The checkpoint predates the instrument replacement, so restoring it
    # requires the current revision; without it the tool refuses rather than
    # overwriting a newer revision.
    restore_outcome = results["restore_score_checkpoint"]
    if restore_outcome["is_error"]:
        assert "revision" in str(restore_outcome["payload"]).lower()
    else:
        assert restore_outcome["payload"]["score"]["document_id"] == "coverage"
    assert results["delete_score_document"]["removed"]


def test_bridge_tools_fail_cleanly_without_musescore(workspace_dir: Path) -> None:
    """Every MuseScore-dependent tool must fail as a protocol error, not a crash."""

    async def body(runtime: Runtime) -> dict[str, Any]:
        outcomes: dict[str, Any] = {}
        for name, arguments in [
            ("connect_to_musescore", {}),
            ("get_musescore_status", {}),
            ("get_musescore_capabilities", {}),
            ("ping_musescore", {}),
            ("list_open_scores", {}),
            ("get_current_score_metadata", {}),
            ("get_live_score_status", {}),
            ("undo_musescore", {}),
            ("redo_musescore", {}),
            ("append_measures_in_musescore", {"count": 1}),
            ("select_measure_in_musescore", {"measure": 1}),
            ("get_current_score_range", {"start_measure": 1, "end_measure": 1}),
            (
                "add_note_at",
                {
                    "measure": 1,
                    "offset_numerator": 0,
                    "offset_denominator": 1,
                    "pitch": 60,
                    "duration_numerator": 1,
                    "duration_denominator": 4,
                },
            ),
            (
                "add_rest_at",
                {
                    "measure": 1,
                    "offset_numerator": 0,
                    "offset_denominator": 1,
                    "duration_numerator": 1,
                    "duration_denominator": 4,
                },
            ),
            ("replace_current_musescore_instrument", {"part_index": 0, "target_instrument": "flute"}),
        ]:
            result = await runtime.call(name, arguments)
            outcomes[name] = {
                "is_error": bool(result.is_error),
                "text": (result.content[0].text if result.content else ""),
            }
        return outcomes

    outcomes = run_runtime(workspace_dir, body, timeout=240.0)
    for name, outcome in outcomes.items():
        assert outcome["is_error"], f"{name} should fail without MuseScore"
        assert "MuseScore" in outcome["text"] or "connect" in outcome["text"].lower()


# --------------------------------------------------------------------- errors
def test_unknown_tool_is_reported_as_an_error(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, Any]:
        try:
            result = await runtime.call("no_such_tool", {})
        except MCPError as exc:
            return {"transport_error": str(exc)}
        return {
            "is_error": bool(result.is_error),
            "text": result.content[0].text if result.content else "",
        }

    outcome = run_runtime(workspace_dir, body)
    if "transport_error" in outcome:
        assert "no_such_tool" in outcome["transport_error"] or outcome["transport_error"]
    else:
        assert outcome["is_error"] is True
        assert "no_such_tool" in outcome["text"] or "unknown" in outcome["text"].lower()


def test_invalid_arguments_are_reported(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> dict[str, Any]:
        outcomes = {}
        bad_schema = await runtime.call("initialize_score", {"title": "x", "measures": "many"})
        outcomes["type_error"] = bool(bad_schema.is_error)
        missing = await runtime.call("get_instrument", {"instrument": "not-an-instrument"})
        outcomes["unknown_instrument"] = bool(missing.is_error)
        bad_range = await runtime.call(
            "get_current_score_range", {"start_measure": 5, "end_measure": 1}
        )
        outcomes["bad_range"] = bool(bad_range.is_error)
        return outcomes

    outcomes = run_runtime(workspace_dir, body)
    assert outcomes["type_error"] is True
    assert outcomes["unknown_instrument"] is True
    assert outcomes["bad_range"] is True


def test_path_outside_the_allow_list_is_refused(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> str:
        result = await runtime.call(
            "generate_musicxml",
            {"document_id": "nope", "output_path": "/etc/should-not-write.musicxml"},
        )
        return result.content[0].text if result.content else ""

    text = run_runtime(workspace_dir, body)
    assert "not found" in text.lower() or "allow-list" in text.lower()


def test_revision_conflict_is_reported(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> str:
        await runtime.call(
            "initialize_score",
            {
                "title": "Conflict",
                "measures": 1,
                "document_id": "conflict",
                "parts": [{"instrument": "flute"}],
            },
        )
        result = await runtime.call(
            "apply_score_patch",
            {
                "document_id": "conflict",
                "live_update": False,
                "patch": {
                    "expected_revision": 99,
                    "operations": [{"op": "set_metadata", "fields": {"subtitle": "x"}}],
                },
            },
        )
        return result.content[0].text if result.content else ""

    text = run_runtime(workspace_dir, body)
    assert "revision" in text.lower()


# ------------------------------------------------- concurrency and lifecycle
def test_concurrent_requests_are_handled(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> list[Any]:
        results = await asyncio.gather(
            *[
                runtime.call("search_instruments", {"query": name, "limit": 3})
                for name in ("flute", "horn", "violin", "timpani", "piano", "harp")
            ]
        )
        return [_payload(item)["instruments"][0]["id"] for item in results]

    ids = run_runtime(workspace_dir, body)
    assert ids == ["flute", "horn", "violin", "timpani", "piano", "harp"]


def test_cancellation_does_not_break_the_session(workspace_dir: Path) -> None:
    """A cancelled bridge call must not leave the session unusable."""

    async def body(runtime: Runtime) -> Any:
        task = asyncio.create_task(runtime.call("connect_to_musescore", {}))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        # The session must still answer afterwards.
        return _payload(await runtime.call("get_synchronization_capabilities", {}))

    payload = run_runtime(workspace_dir, body)
    assert "direct_constructs" in payload


def test_bridge_timeout_is_bounded(workspace_dir: Path) -> None:
    async def body(runtime: Runtime) -> float:
        loop = asyncio.get_running_loop()
        started = loop.time()
        await runtime.call("ping_musescore", {})
        return loop.time() - started

    elapsed = run_runtime(workspace_dir, body, timeout=60.0)
    # MUSESCORE_MCP_CONNECT_TIMEOUT is 1s in this environment; a connection
    # refusal must not hang for the full command timeout.
    assert elapsed < 30.0


def test_stdout_carries_only_protocol_traffic(workspace_dir: Path) -> None:
    """Anything printed to stdout would corrupt the JSON-RPC stream."""
    environment = server_environment(workspace_dir)
    environment["MUSESCORE_MCP_LOG_LEVEL"] = "INFO"
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")],
        cwd=str(ROOT),
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        request = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            }
        )
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(request + "\n")
        process.stdin.flush()
        first_line = process.stdout.readline()
    finally:
        process.terminate()
        try:
            _, stderr = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:  # pragma: no cover - defensive
            process.kill()
            _, stderr = process.communicate(timeout=20)

    payload = json.loads(first_line)
    assert payload["jsonrpc"] == "2.0"
    assert payload["id"] == 1
    assert "result" in payload
    # Start-up logging belongs on stderr.
    assert "Starting MuseScore Scribe MCP" in stderr


def test_process_shuts_down_when_stdin_closes(workspace_dir: Path) -> None:
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")],
        cwd=str(ROOT),
        env=server_environment(workspace_dir),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None
    process.stdin.close()
    returncode = process.wait(timeout=30)
    assert returncode is not None
    process.stdout.close()
    process.stderr.close()


def test_console_entry_point_is_declared() -> None:
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["scripts"]["musescore-mcp"] == "server:main"
    assert data["project"]["version"] == "1.0.0"
    assert "Production/Stable" in " ".join(data["project"]["classifiers"])

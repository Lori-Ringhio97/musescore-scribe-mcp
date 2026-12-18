"""In-process exercise of every MCP tool module.

The MuseScore bridge is replaced by a scripted double so that the live and
fidelity code paths, the adaptive decision, ownership handling, and the error
mapping are all covered without a GUI. Everything else - the workspace, the
MusicXML writer, the range engine - is the real implementation.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from src.client import MuseScoreClient
from src.errors import (
    MuseScoreBridgeError,
    MuseScoreConnectionError,
    PostconditionError,
    RevisionConflictError,
)
from src.score.renderer import MuseScoreRenderer
from src.score.workspace import ScoreWorkspace
from src.tools import (
    setup_connection_tools,
    setup_document_tools,
    setup_inspection_tools,
    setup_instrument_tools,
    setup_legacy_tools,
)
from tests.conftest import build_score, note, tempo


class ScriptedBridge:
    """A MuseScore bridge double with per-action scripted behaviour."""

    def __init__(self, script: dict[str, Any] | None = None) -> None:
        self.script: dict[str, Any] = script or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.live_session: dict[str, Any] | None = None
        self.applied_chunks: list[dict[str, Any]] = []
        self.opened: list[str] = []
        self.metadata_tags: dict[str, str] = {}
        self._bridge_protocol = "1.0"

    @property
    def bridge_protocol(self) -> str | None:
        return self._bridge_protocol

    async def connect(self) -> dict[str, Any]:
        return {"connected": True, "uri": "ws://127.0.0.1:8765"}

    async def handshake(self) -> dict[str, Any]:
        return {
            "connected": True,
            "uri": "ws://127.0.0.1:8765",
            "server_protocol": "1.0",
            "bridge_protocol": "1.0",
            "capabilities": {"protocolVersion": "1.0"},
        }

    async def send_command(self, action, params=None, *, read_only=False, **kwargs):
        params = dict(params or {})
        self.calls.append((action, params))
        if action in self.script:
            value = self.script[action]
            if isinstance(value, Exception):
                raise value
            if callable(value):
                return value(params)
            return value
        return self._default(action, params)

    @staticmethod
    def _staff_count(path: str) -> int:
        """Count staves the way MuseScore would after importing the file."""
        from xml.etree import ElementTree as ET

        root = ET.fromstring(Path(path).read_text(encoding="utf-8").split("\n", 2)[2])
        total = 0
        for part in root.findall("part"):
            declared = part.find("measure/attributes/staves")
            total += int(declared.text) if declared is not None and declared.text else 1
        return total

    @staticmethod
    def _measure_count(path: str) -> int:
        from xml.etree import ElementTree as ET

        root = ET.fromstring(Path(path).read_text(encoding="utf-8").split("\n", 2)[2])
        first = root.find("part")
        return len(first.findall("measure")) if first is not None else 0

    def _current(self) -> dict[str, Any] | None:
        """The current score as MuseScore's status reports it."""
        if not self.opened:
            return None
        path = self.opened[-1]
        if not Path(path).is_file():
            return {"scoreName": Path(path).stem, "path": path}
        return {
            "scoreName": Path(path).stem,
            "path": path,
            "measures": self._measure_count(path),
            "staves": self._staff_count(path),
        }

    def _default(self, action: str, params: dict[str, Any]) -> Any:
        if action == "getStatus":
            return {
                "hasCurrentScore": bool(self.opened),
                "readScoreAvailable": True,
                "currentScore": self._current(),
                "liveSession": self.live_session,
            }
        if action == "getLiveSession":
            return self.live_session or {"active": False, "documentId": None}
        if action == "openScore":
            self.opened.append(params["path"])
            return {
                "opened": True,
                "score": self._current(),
            }
        if action == "closeCurrentScore":
            before = self._current()
            self.opened.clear()
            self.live_session = None
            return {"closeRequested": True, "closed": True,
                    "before": {"hasScore": True, **(before or {})},
                    "after": {"hasScore": False}}
        if action == "beginLiveSession":
            self.live_session = {
                "active": True,
                "documentId": params["documentId"],
                "revision": params["revision"],
            }
            return {"bound": True, **self.live_session}
        if action == "applyLiveChunk":
            self.applied_chunks.append(params)
            if params.get("dryRun"):
                return {
                    "applied": False,
                    "dryRun": True,
                    "chunkId": params["chunkId"],
                    "ownership": params.get("ownership"),
                    "foreignElementsInRange": {"chords": 2, "annotations": 1},
                }
            return {
                "applied": True,
                "chunkId": params["chunkId"],
                "ownership": params.get("ownership"),
                "insertedEvents": len(params.get("events", [])),
                "cleared": {
                    "mode": params.get("ownership"),
                    "preservedForeignElements": {"chords": 1, "annotations": 0},
                },
            }
        if action == "setScoreMetadata":
            self.metadata_tags.update(params.get("tags", {}))
            return {"applied": sorted(params.get("tags", {}))}
        if action == "replaceInstrument":
            return {"replaced": True, "instrumentId": params["targetInstrumentId"]}
        if action == "exportScore":
            Path(params["path"]).write_text("exported")
            return {"success": True}
        return {"ok": True, "action": action}


class Registry:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.resources: dict[str, Any] = {}
        self.prompts: dict[str, Any] = {}

    def tool(self, *args, **kwargs):
        def decorator(func):
            self.tools[func.__name__] = func
            return func

        return decorator

    def resource(self, uri, *args, **kwargs):
        def decorator(func):
            self.resources[uri] = func
            return func

        return decorator

    def prompt(self, *args, **kwargs):
        def decorator(func):
            self.prompts[func.__name__] = func
            return func

        return decorator


@pytest.fixture
def toolset(settings, workspace: ScoreWorkspace):
    bridge = ScriptedBridge()
    registry = Registry()
    renderer = MuseScoreRenderer(settings)
    setup_connection_tools(registry, bridge, settings)
    setup_inspection_tools(registry, bridge)
    setup_instrument_tools(registry)
    setup_legacy_tools(registry, bridge)
    setup_document_tools(registry, workspace, renderer, bridge, settings)
    return registry.tools, bridge, workspace


def _patch(payload: dict[str, Any]):
    """Coerce a patch dict the way the MCP SDK would before calling a tool."""
    from src.models import ScorePatch

    return ScorePatch.model_validate(payload)


def call(tool, *args, **kwargs):
    result = tool(*args, **kwargs)
    if asyncio.iscoroutine(result):
        return asyncio.run(result)
    return result


def seed(tools, document_id="doc", instruments=("flute", "bb-clarinet", "piano", "snare-drum")):
    # Calling a tool callable directly skips the SDK's argument coercion, so the
    # typed models are constructed here.
    from src.instruments import PartTemplate

    return call(
        tools["initialize_score"],
        title="Tool score",
        measures=4,
        document_id=document_id,
        parts=[PartTemplate(instrument=name) for name in instruments],
    )


# ------------------------------------------------------------------ connection
def test_connection_tools(toolset) -> None:
    tools, bridge, _ = toolset
    connected = call(tools["connect_to_musescore"])
    assert connected["bridge_protocol"] == "1.0"
    assert call(tools["get_musescore_status"])["hasCurrentScore"] is False
    assert call(tools["ping_musescore"])["ok"] is True
    assert call(tools["get_musescore_capabilities"])["ok"] is True
    configuration = call(tools["get_musescore_mcp_configuration"])
    assert configuration["loopback_only"] is True
    assert configuration["server_protocol"] == "1.0"
    assert "session_token" not in configuration


def test_inspection_tools(toolset) -> None:
    tools, bridge, _ = toolset
    assert call(tools["get_current_score_metadata"])["ok"] is True
    call(tools["get_current_score_range"], start_measure=1, end_measure=2)
    action, params = bridge.calls[-1]
    assert action == "getScoreRange"
    assert params["startMeasure"] == 1
    with pytest.raises(ValueError, match="Invalid measure range"):
        call(tools["get_current_score_range"], start_measure=3, end_measure=1)


def test_legacy_tools(toolset) -> None:
    tools, bridge, _ = toolset
    call(tools["undo_musescore"])
    call(tools["redo_musescore"])
    call(tools["add_note_at"], measure=1, offset_numerator=0, offset_denominator=1,
         pitch=60, duration_numerator=1, duration_denominator=4)
    call(tools["add_rest_at"], measure=1, offset_numerator=1, offset_denominator=4,
         duration_numerator=1, duration_denominator=4)
    call(tools["append_measures_in_musescore"], count=2)
    call(tools["select_measure_in_musescore"], measure=1)
    actions = [item[0] for item in bridge.calls]
    assert actions == [
        "undo", "redo", "addNoteAt", "addRestAt", "appendMeasures", "selectMeasure"
    ]
    with pytest.raises(ValueError, match="between 1 and 1000"):
        call(tools["append_measures_in_musescore"], count=0)


def test_instrument_tools(toolset) -> None:
    tools, _, _ = toolset
    found = call(tools["search_instruments"], query="clarinet", limit=5)
    assert found["instruments"][0]["id"] == "bb-clarinet"
    filtered = call(tools["search_instruments"], query="", family="brass", limit=100)
    assert filtered["count"] > 0
    assert all(item["family"] == "brass" for item in filtered["instruments"])
    assert call(tools["get_instrument"], instrument="organ")["staves"] == 3
    families = call(tools["list_instrument_families"])
    assert families["instruments"] >= 70
    sounds = call(tools["list_percussion_sounds"], instrument="cymbals")
    assert sounds["count"] >= 1
    assert call(tools["get_percussion_sound"], reference="triangle")["midi_note"] == 81


# ------------------------------------------------------------------- documents
def test_document_creation_and_reading(toolset) -> None:
    tools, _, workspace = toolset
    created = seed(tools)
    assert created["score"]["parts"] == 4
    assert Path(created["json_path"]).exists()
    listing = call(tools["list_score_documents"])
    assert listing["count"] == 1
    assert call(tools["set_active_score"], document_id="doc")["active_document_id"] == "doc"
    summary = call(tools["get_score"], document_id="doc", include_content=False)
    assert summary["measures"] == 4
    full = call(tools["get_score"], document_id="doc")
    assert len(full["parts"]) == 4
    ranged = call(tools["get_score"], document_id="doc", start_measure=2, end_measure=3)
    assert len(ranged["parts"][0]["measures"]) == 2
    schema = call(tools["get_score_schema"])
    assert "score_schema" in schema and "conventions" in schema


def test_create_score_from_an_explicit_spec(toolset) -> None:
    tools, _, _ = toolset
    score = build_score(instruments=["violin"], measures=2, document_id="explicit")
    created = call(tools["create_score"], score=score)
    assert created["score"]["document_id"] == "explicit"


def test_patch_and_validation(toolset) -> None:
    tools, _, _ = toolset
    created = seed(tools)
    part_id = created["parts"][0]["id"]
    patch = _patch({
        "expected_revision": created["score"]["revision"],
        "strict_rhythm": True,
        "operations": [
            {
                "op": "replace_measure",
                "part_id": part_id,
                "measure_number": 1,
                "measure": {
                    "number": 1,
                    "events": [
                        note("n1", "G", 5, duration="1/2").model_dump(mode="json"),
                        {"id": "r1", "kind": "rest", "offset": "1/2", "duration": "1/2"},
                    ],
                    "directions": [tempo("t1", 72, "quarter", 1).model_dump(mode="json")],
                },
            }
        ],
    })
    applied = call(tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False)
    assert applied["committed"] is True
    assert applied["validation"]["valid"] is True
    validation = call(tools["validate_score_document"], document_id="doc", strict_rhythm=False)
    assert validation["valid"] is True


def test_measures_entered_as_notation_are_checked_then_committed(toolset) -> None:
    tools, _, _ = toolset
    seed(tools, instruments=("flute",))
    current = call(tools["get_score"], document_id="doc")
    part_id = current["parts"][0]["id"]
    refused = call(tools["enter_score_measures"], part_id=part_id, document_id="doc",
                   measures={"1": "c5:1/4", "2-4": "r:1/1"},
                   expected_revision=current["revision"], live_update=False)
    assert refused["committed"] is False
    assert refused["problems"] == [{"measure": 1, "voice": "1",
                                    "problem": "does not fill the measure", "total": "1/4",
                                    "expected": "1/1", "short_by": "3/4"}]
    with pytest.raises(RevisionConflictError):
        call(tools["enter_score_measures"], part_id=part_id, document_id="doc",
             measures={"1": "c5:1/1"}, live_update=False)
    entered = call(tools["enter_score_measures"], part_id=part_id, document_id="doc",
                   measures={"1": "c5:1/2 d5:1/4 e5:1/4", "2-4": "r:1/1"},
                   expected_revision=current["revision"], live_update=False)
    assert entered["committed"] is True and entered["measures_entered"] == 4
    lines = call(tools["get_score_notation"], document_id="doc", end_measure=2)
    assert [row["voices"]["1"] for row in lines["parts"][0]["measures"]] == [
        "c5:1/2 d5:1/4 e5:1/4", "r:1/1"]


def test_patch_without_expected_revision_is_refused(toolset) -> None:
    tools, _, _ = toolset
    seed(tools)
    patch = _patch({"operations": [{"op": "set_metadata", "fields": {"subtitle": "x"}}]})
    with pytest.raises(RevisionConflictError):
        call(tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False)
    forced = call(
        tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False, force=True
    )
    assert forced["committed"] is True


def test_replace_score_requires_or_forces_a_revision(toolset) -> None:
    from src.models import ScoreSpec

    tools, _, _ = toolset
    seed(tools)
    current = ScoreSpec.model_validate(call(tools["get_score"], document_id="doc"))
    current.title = "Renamed"
    with pytest.raises(RevisionConflictError):
        call(tools["replace_score"], score=current, live_update=False)
    updated = call(
        tools["replace_score"],
        score=current,
        expected_revision=current.revision,
        live_update=False,
    )
    assert updated["committed"] is True
    forced = call(tools["replace_score"], score=current, live_update=False, force=True)
    assert forced["committed"] is True


def test_export_import_and_roundtrip(toolset, tmp_path: Path) -> None:
    tools, _, _ = toolset
    seed(tools)
    musicxml = call(tools["generate_musicxml"], document_id="doc")
    assert Path(musicxml["path"]).exists()
    ranged = call(tools["generate_musicxml"], document_id="doc", start_measure=2, end_measure=3)
    assert ranged["range"] == {"start_measure": 2, "end_measure": 3}
    mxl = call(tools["generate_mxl"], document_id="doc")
    assert Path(mxl["path"]).exists()
    roundtrip = call(tools["roundtrip_musicxml"], document_id="doc")
    assert roundtrip["equivalent"] is True
    assert roundtrip["difference_count"] == 0
    detailed = call(tools["roundtrip_musicxml"], document_id="doc", include_fingerprints=True)
    assert "source_fingerprint" in detailed
    imported = call(
        tools["import_musicxml"], input_path=musicxml["path"], document_id="imported"
    )
    assert imported["score"]["parts"] == 4
    replaced = call(
        tools["import_musicxml"],
        input_path=musicxml["path"],
        document_id="imported",
        replace_existing=True,
    )
    assert replaced["score"]["revision"] == 2


def test_save_score_document_file_in_both_formats(toolset, tmp_path: Path) -> None:
    tools, _, settings_workspace = toolset
    seed(tools)
    root = settings_workspace.root.parent
    as_json = call(
        tools["save_score_document_file"],
        path=str(root / "copy.json"),
        document_id="doc",
        format="json",
    )
    as_xml = call(
        tools["save_score_document_file"],
        path=str(root / "copy.musicxml"),
        document_id="doc",
        format="musicxml",
    )
    assert json.loads(Path(as_json["path"]).read_text())["title"] == "Tool score"
    assert "score-partwise" in Path(as_xml["path"]).read_text()


def test_checkpoint_lifecycle(toolset) -> None:
    tools, _, _ = toolset
    seed(tools)
    first = call(tools["create_score_checkpoint"], document_id="doc", label="a")
    second = call(tools["create_score_checkpoint"], document_id="doc", label="a")
    assert first["name"] != second["name"]
    listed = call(tools["list_score_checkpoints"], document_id="doc")
    assert len(listed["checkpoints"]) == 2
    restored = call(
        tools["restore_score_checkpoint"],
        checkpoint_name=listed["checkpoints"][0]["name"],
        document_id="doc",
        expected_revision=1,
    )
    assert restored["score"]["revision"] == 2
    history = call(tools["get_score_history"], document_id="doc")
    assert any(item["action"] == "checkpoint" for item in history["history"])
    integrity = call(tools["get_workspace_integrity"])
    assert all(item["matches"] for item in integrity["documents"])


def test_delete_document(toolset) -> None:
    tools, _, _ = toolset
    seed(tools)
    removed = call(tools["delete_score_document"], document_id="doc")
    assert removed["removed"]


# ------------------------------------------------------------- synchronization
def test_adaptive_selects_direct_when_the_range_is_direct_safe(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    result = call(tools["sync_score_to_musescore"], document_id="doc", mode="adaptive")
    assert result["selected_mode"] == "direct"
    assert result["support"]["direct_safe"] is True
    assert Path(result["scaffold_path"]).exists()
    assert bridge.applied_chunks
    assert all(chunk["ownership"] == "managed" for chunk in bridge.applied_chunks)


def test_adaptive_selects_fidelity_when_notation_is_deferred(toolset) -> None:
    tools, bridge, workspace = toolset
    created = seed(tools)
    patch = _patch({
        "expected_revision": created["score"]["revision"],
        "operations": [
            {
                "op": "upsert_event",
                "part_id": created["parts"][0]["id"],
                "measure_number": 1,
                "event": {
                    "id": "t1",
                    "kind": "note",
                    "offset": "0/1",
                    "duration": "1/12",
                    "notated_duration": "1/8",
                    "tuplet": {"actual_notes": 3, "normal_notes": 2},
                    "pitches": [{"step": "C", "octave": 5}],
                },
            }
        ],
    })
    call(tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False)
    result = call(tools["sync_score_to_musescore"], document_id="doc", mode="adaptive")
    assert result["selected_mode"] == "fidelity"
    assert "tuplet" in result["support"]["deferred_features"]
    assert Path(result["musicxml_path"]).exists()
    assert result["musicxml_path"].endswith(".fidelity.musicxml")
    # Fidelity import must preserve the document identity and title.
    assert bridge.metadata_tags["workTitle"] == "Tool score"
    assert bridge.metadata_tags["mcpDocumentId"] == "doc"


def test_fidelity_refuses_to_replace_an_open_score_without_permission(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    bridge.opened.append("/tmp/other.mscz")
    with pytest.raises(MuseScoreBridgeError, match="already has a score open"):
        call(tools["sync_score_to_musescore"], document_id="doc", mode="fidelity")
    result = call(
        tools["sync_score_to_musescore"],
        document_id="doc",
        mode="fidelity",
        replace_current=True,
    )
    assert result["selected_mode"] == "fidelity"


def test_direct_sync_refuses_to_replace_an_open_score_without_permission(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    bridge.opened.append("/tmp/other.mscz")
    with pytest.raises(MuseScoreBridgeError, match="already has a score open"):
        call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")


def test_direct_sync_rejects_an_unbound_fidelity_mismatch(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    bridge.script["openScore"] = {"opened": True, "score": {"measures": 4, "staves": 99}}
    with pytest.raises(PostconditionError, match="staff count"):
        call(tools["sync_score_to_musescore"], document_id="doc", mode="fidelity")


def test_refresh_and_preview_use_the_requested_ownership(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    bridge.applied_chunks.clear()
    refreshed = call(
        tools["refresh_live_score"], document_id="doc", start_measure=1, end_measure=2
    )
    assert refreshed["updated"] is True
    assert refreshed["ownership"] == "managed"
    assert refreshed["preserved_foreign_elements"]
    destructive = call(
        tools["refresh_live_score"],
        document_id="doc",
        ownership="range",
        replace_range=True,
    )
    assert destructive["ownership"] == "range"
    assert all(
        chunk["replaceRange"] for chunk in bridge.applied_chunks if chunk["ownership"] == "range"
    )
    preview = call(tools["preview_live_replacement"], document_id="doc")
    assert preview["dry_run"] is True
    assert preview["updated"] is False


def test_destructive_range_requires_confirmation(toolset) -> None:
    tools, _, _ = toolset
    seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    with pytest.raises(ValueError, match="replace_range=True"):
        call(tools["refresh_live_score"], document_id="doc", ownership="range")


def test_patch_live_update_reports_a_structural_change(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    current = call(tools["get_score"], document_id="doc", include_content=False)
    patch = _patch({
        "expected_revision": current["revision"],
        "operations": [{"op": "delete_measure", "measure_number": 4}],
    })
    applied = call(tools["apply_score_patch"], patch=patch, document_id="doc")
    assert applied["live_update"]["requires_full_resync"] is True


def test_patch_live_update_refreshes_a_bounded_range(toolset) -> None:
    tools, bridge, _ = toolset
    created = seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    bridge.applied_chunks.clear()
    current = call(tools["get_score"], document_id="doc", include_content=False)
    patch = _patch({
        "expected_revision": current["revision"],
        "operations": [
            {
                "op": "upsert_event",
                "part_id": created["parts"][0]["id"],
                "measure_number": 2,
                "event": note("n1", "A", 5).model_dump(mode="json"),
            }
        ],
    })
    applied = call(tools["apply_score_patch"], patch=patch, document_id="doc")
    assert applied["live_update"]["updated"] is True
    assert applied["live_update"]["range"] == {"start_measure": 2, "end_measure": 2}


def test_live_status_and_capabilities(toolset) -> None:
    tools, _, _ = toolset
    capabilities = call(tools["get_synchronization_capabilities"])
    assert capabilities["counts"]["direct"] > 10
    status = call(tools["get_live_score_status"])
    assert "active" in status


def test_live_update_errors_are_reported_not_raised(toolset) -> None:
    tools, bridge, _ = toolset
    created = seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    bridge.script["applyLiveChunk"] = MuseScoreConnectionError("bridge went away")
    current = call(tools["get_score"], document_id="doc", include_content=False)
    patch = _patch({
        "expected_revision": current["revision"],
        "operations": [
            {
                "op": "upsert_event",
                "part_id": created["parts"][0]["id"],
                "measure_number": 1,
                "event": note("n1", "A", 5).model_dump(mode="json"),
            }
        ],
    })
    applied = call(tools["apply_score_patch"], patch=patch, document_id="doc")
    assert applied["committed"] is True
    assert applied["live_update"]["updated"] is False
    assert applied["live_update"]["error"]["code"] == "MUSESCORE_CONNECTION_ERROR"


# ----------------------------------------------------- instruments and ranges
def test_replace_score_instrument_end_to_end(toolset) -> None:
    tools, bridge, _ = toolset
    created = seed(tools)
    part_id = created["parts"][1]["id"]
    patch = _patch({
        "expected_revision": created["score"]["revision"],
        "operations": [
            {
                "op": "upsert_event",
                "part_id": part_id,
                "measure_number": 1,
                "event": note("n1", "C", 5).model_dump(mode="json"),
            }
        ],
    })
    call(tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False)
    result = call(
        tools["replace_score_instrument"],
        part_id=part_id,
        target_instrument="bass-clarinet",
        document_id="doc",
        sync_live=False,
    )
    assert result["committed"] is True
    assert result["replacement"]["sounding_pitch_mismatches"] == 0
    assert result["replacement"]["clefs_updated"] is True


def test_replace_score_instrument_uses_the_native_api_when_bound(toolset) -> None:
    tools, bridge, _ = toolset
    created = seed(tools)
    call(tools["sync_score_to_musescore"], document_id="doc", mode="direct")
    result = call(
        tools["replace_score_instrument"],
        part_id=created["parts"][0]["id"],
        target_instrument="oboe",
        document_id="doc",
    )
    assert result["live_update"]["updated"] is True
    assert result["live_update"]["native"]["instrumentId"] == "oboe"


def test_replace_score_instrument_reports_a_revision_conflict(toolset) -> None:
    tools, _, _ = toolset
    created = seed(tools)
    with pytest.raises(RevisionConflictError):
        call(
            tools["replace_score_instrument"],
            part_id=created["parts"][0]["id"],
            target_instrument="oboe",
            document_id="doc",
            expected_revision=42,
        )


def test_replace_score_instrument_can_keep_written_pitch(toolset) -> None:
    tools, _, _ = toolset
    created = seed(tools)
    result = call(
        tools["replace_score_instrument"],
        part_id=created["parts"][1]["id"],
        target_instrument="alto-saxophone",
        document_id="doc",
        preserve="written_pitch",
        sync_live=True,
    )
    assert result["replacement"]["written_interval"] == {"diatonic": 0, "chromatic": 0}
    assert result["live_update"]["updated"] is False


def test_range_and_octave_tools(toolset) -> None:
    tools, _, _ = toolset
    created = seed(tools)
    part_id = created["parts"][0]["id"]
    patch = _patch({
        "expected_revision": created["score"]["revision"],
        "operations": [
            {
                "op": "upsert_event",
                "part_id": part_id,
                "measure_number": 1,
                "event": note("low", "C", 2).model_dump(mode="json"),
            }
        ],
    })
    call(tools["apply_score_patch"], patch=patch, document_id="doc", live_update=False)
    report = call(tools["check_score_part_range"], part_id=part_id, document_id="doc")
    assert report["valid"] is False
    assert report["violations_at_selected_tier"]
    suggestions = call(tools["suggest_score_part_octaves"], part_id=part_id, document_id="doc")
    assert suggestions["count"] >= 1


def test_replace_current_musescore_instrument(toolset) -> None:
    tools, bridge, _ = toolset
    result = call(
        tools["replace_current_musescore_instrument"], part_index=0, target_instrument="tuba"
    )
    assert result["target"]["musescore_instrument_id"] == "tuba"
    assert result["musescore"]["replaced"] is True
    with pytest.raises(ValueError, match="zero-based"):
        call(tools["replace_current_musescore_instrument"], part_index=-1, target_instrument="tuba")


# ---------------------------------------------------------------- rendering
def test_render_falls_back_to_the_bridge_when_no_binary_exists(toolset) -> None:
    tools, bridge, workspace = toolset
    seed(tools)
    result = call(
        tools["render_score_document"], document_id="doc", format="pdf", method="auto"
    )
    assert result["method"] == "bridge"
    assert result["cli_error"]["code"] == "MUSESCORE_EXECUTABLE_NOT_FOUND"
    assert result["exists"] is True


def test_render_cli_only_raises_without_a_binary(toolset) -> None:
    tools, _, _ = toolset
    seed(tools)
    from src.errors import MuseScoreExecutableNotFound

    with pytest.raises(MuseScoreExecutableNotFound):
        call(tools["render_score_document"], document_id="doc", format="pdf", method="cli")


def test_render_bridge_requires_no_open_score(toolset) -> None:
    tools, bridge, _ = toolset
    seed(tools)
    bridge.opened.append("/tmp/open.mscz")
    with pytest.raises(MuseScoreBridgeError, match="requires no score to be open"):
        call(tools["render_score_document"], document_id="doc", format="pdf", method="bridge")


def test_render_accepts_a_measure_range_and_explicit_output(toolset) -> None:
    tools, _, workspace = toolset
    seed(tools)
    target = workspace.root.parent / "excerpt.pdf"
    result = call(
        tools["render_score_document"],
        document_id="doc",
        format="pdf",
        method="bridge",
        start_measure=2,
        end_measure=3,
        output_path=str(target),
    )
    assert Path(result["output_path"]) == target


# --------------------------------------------------------- server resources
def test_server_resources_and_prompts_render(settings, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    import importlib

    import server as server_module

    module = importlib.reload(server_module)
    schema = json.loads(module.score_schema_resource())
    assert {"score", "patch", "part_template"} <= set(schema)
    workflow = module.pdf_transcription_workflow()
    assert "adaptive" in workflow
    catalog = json.loads(module.instrument_catalog_resource())
    assert len(catalog) >= 70
    prompt = module.transcribe_pdf_score(document_id="d", live=True, full_score=True)
    assert "full score" in prompt
    offline = module.transcribe_pdf_score(live=False)
    assert "disabled" in offline
    replacement = module.replace_instrument_prompt("d", "P1", "horn")
    assert "horn" in replacement

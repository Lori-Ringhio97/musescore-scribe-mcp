#!/usr/bin/env python3
"""Exercise the generic canonical, MusicXML, live-payload, and transposition paths."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.config import Settings  # noqa: E402
from src.instruments import PartTemplate, get_instrument_profile  # noqa: E402
from src.models import ScorePatch  # noqa: E402
from src.score.initializer import build_initialized_score  # noqa: E402
from src.score.live import build_live_chunk  # noqa: E402
from src.score.musicxml import score_to_musicxml  # noqa: E402
from src.score.musicxml_import import (  # noqa: E402
    load_musicxml,
    score_from_musicxml,
    structural_fingerprint,
    write_mxl,
)
from src.score.transposition import replace_part_instrument, sounding_midi  # noqa: E402
from src.score.workspace import ScoreWorkspace  # noqa: E402


def make_settings(root: Path) -> Settings:
    return Settings(
        websocket_host="127.0.0.1",
        websocket_port=8765,
        connect_timeout_seconds=1,
        command_timeout_seconds=1,
        max_websocket_payload_bytes=1024 * 1024,
        workspace_dir=root / "workspace",
        allowed_roots=(root,),
        musescore_executable=None,
        musescore_candidates=(),
        export_timeout_seconds=5,
        live_chunk_measures=2,
        live_max_events_per_chunk=1000,
        log_level="WARNING",
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="musescore-mcp-smoke-") as directory:
        root = Path(directory)
        workspace = ScoreWorkspace(make_settings(root))
        score = build_initialized_score(
            title="Generic smoke score",
            measures=2,
            time_signature="2/4",
            document_id="smoke-score",
            parts=[PartTemplate(instrument="bass-clarinet")],
        )
        created = workspace.create_from_spec(score)
        part_id = created.parts[0].id
        patch = ScorePatch.model_validate(
            {
                "expected_revision": created.revision,
                "strict_rhythm": True,
                "operations": [
                    {
                        "op": "replace_measure",
                        "part_id": part_id,
                        "measure_number": 1,
                        "measure": {
                            "number": 1,
                            "events": [
                                {
                                    "id": "n1",
                                    "kind": "note",
                                    "offset": "0/1",
                                    "duration": "1/4",
                                    "pitches": [{"step": "C", "octave": 4}],
                                },
                                {
                                    "id": "r1",
                                    "kind": "rest",
                                    "offset": "1/4",
                                    "duration": "1/4",
                                },
                            ],
                            "directions": [
                                {"id": "d1", "kind": "dynamic", "value": "mf", "offset": "0/1"}
                            ],
                        },
                    },
                    {
                        "op": "replace_measure",
                        "part_id": part_id,
                        "measure_number": 2,
                        "measure": {
                            "number": 2,
                            "events": [{"id": "r2", "kind": "rest", "offset": "0/1", "duration": "1/2"}],
                        },
                    },
                ],
            }
        )
        updated, report, committed = workspace.apply_patch(created.document_id, patch)
        if not committed or not report.valid:
            raise RuntimeError(report.as_dict())

        xml_path = workspace.musicxml_path(updated.document_id)
        xml_body = xml_path.read_text(encoding="utf-8").split("\n", 2)[2]
        ET.fromstring(xml_body)

        live_chunk = build_live_chunk(updated, 1, 2)
        if not live_chunk["events"]:
            raise RuntimeError("Live payload contains no events")
        live_pitch = live_chunk["events"][0]["pitches"][0]
        if live_pitch.get("writtenMidi") == live_pitch.get("soundingMidi"):
            raise RuntimeError("Transposing live payload did not separate written and sounding MIDI")

        checkpoint = workspace.create_checkpoint(updated.document_id, label="smoke")
        if not Path(checkpoint["path"]).exists():
            raise RuntimeError("Checkpoint was not written")

        xml_text = score_to_musicxml(updated)
        imported = score_from_musicxml(xml_text)
        if structural_fingerprint(updated) != structural_fingerprint(imported):
            raise RuntimeError("MusicXML structural round-trip failed")
        mxl_path = root / "smoke.mxl"
        write_mxl(xml_text, mxl_path)
        if structural_fingerprint(updated) != structural_fingerprint(load_musicxml(mxl_path)):
            raise RuntimeError("MXL structural round-trip failed")

        source_pitch = updated.parts[0].measures[0].events[0].pitches[0]
        source_sounding = sounding_midi(source_pitch, updated.parts[0].transpose)
        replaced, replacement = replace_part_instrument(
            updated,
            part_id=part_id,
            target=get_instrument_profile("baritone-saxophone"),
            preserve="sounding_pitch",
        )
        target_pitch = replaced.parts[0].measures[0].events[0].pitches[0]
        target_sounding = sounding_midi(target_pitch, replaced.parts[0].transpose)
        if source_sounding != target_sounding or replacement["sounding_pitch_mismatches"]:
            raise RuntimeError("Sounding pitch was not preserved")

        print(
            json.dumps(
                {
                    "ok": True,
                    "document": updated.summary(),
                    "live_events": len(live_chunk["events"]),
                    "replacement_interval": replacement["written_interval"],
                    "musicxml_path": str(xml_path),
                    "mxl_path": str(mxl_path),
                    "checkpoint": checkpoint["name"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Drive a running MuseScore Studio through the QML bridge and report results.

This is the automated half of the GUI acceptance suite. It needs one manual
action first, because MuseScore has no way to start a plugin from the command
line:

    1. Install the plugin:  python scripts/install_plugin.py
    2. Fully quit and restart MuseScore Studio.
    3. Plugins > Manage plugins > enable "MuseScore Scribe MCP Bridge".
    4. Plugins > MuseScore Scribe MCP Bridge  (once per MuseScore session)

Everything after that is scripted here: creating scores, direct and fidelity
synchronization, transposing and multi-staff and percussion parts, the save /
save-as / export / close lifecycle, undo and redo, ownership-aware
replacement, and reconnection behaviour.

The report is JSON. A non-zero exit status means at least one check failed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.client import MuseScoreClient  # noqa: E402
from src.client.websocket_client import PROTOCOL_VERSION  # noqa: E402
from src.config import TOKEN_ENV_VAR, Settings  # noqa: E402
from src.errors import MuseScoreMCPError  # noqa: E402
from src.instruments import PartTemplate, get_instrument_profile  # noqa: E402
from src.models import ScoreSpec  # noqa: E402
from src.score.fixtures import FIXTURES  # noqa: E402
from src.score.live import build_live_chunk, score_structure_payload  # noqa: E402
from src.score.musicxml import write_musicxml  # noqa: E402
from src.score.musicxml_import import load_musicxml  # noqa: E402
from src.score.normalize import normalize_score  # noqa: E402
from src.score.renderer import MuseScoreRenderer  # noqa: E402
from src.score.roundtrip import sounding_pitch_census  # noqa: E402
from src.score.workspace import ScoreWorkspace  # noqa: E402
from src.tools.lifecycle import file_state, verify_written_file  # noqa: E402


class Harness:
    """Shared state for the checks."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = MuseScoreClient(settings)
        self.workspace = ScoreWorkspace(settings)
        self.renderer = MuseScoreRenderer(settings)
        self.results: list[dict[str, Any]] = []
        self.facts: dict[str, Any] = {}
        self.out = settings.workspace_dir / "gui-outputs"
        self.out.mkdir(parents=True, exist_ok=True)
        # MuseScore 4's plugin API cannot close a score (see close_is_reported
        # _honestly). Once that is observed, stop trying and restart MuseScore
        # instead of paying the timeout for every document.
        self.close_works: bool | None = None
        self.restarts = 0
        self.restart_command = [
            sys.executable,
            str(ROOT / "scripts" / "restart_bridge.py"),
            "--no-install",
        ]

    # ------------------------------------------------------------- plumbing
    async def bridge(self, action: str, params: dict[str, Any] | None = None, *, read_only: bool):
        return await self.client.send_command(action, params or {}, read_only=read_only)

    async def status(self) -> dict[str, Any]:
        return await self.bridge("getStatus", read_only=True)

    async def await_status(self, predicate, what: str, timeout: float = 15.0) -> dict[str, Any]:
        """Poll MuseScore's status until ``predicate`` holds.

        MuseScore opens and closes projects on its own event loop, so a plugin's
        reply cannot state the result: when its handler returns, the current
        score is still the previous one. Waiting has to happen on this side.
        """
        deadline = time.monotonic() + timeout
        status: dict[str, Any] = {}
        while True:
            status = await self.status()
            if predicate(status):
                return status
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"MuseScore did not reach the expected state ({what}) within "
                    f"{timeout:.0f}s; last status: "
                    f"{json.dumps(status.get('currentScore'), default=str)[:300]}"
                )
            await asyncio.sleep(0.2)

    async def restart_musescore(self) -> None:
        """Restart MuseScore and reconnect, leaving it with no score open.

        This is the only way to get a fresh score: MuseScore 4's plugin API can
        neither close the current score nor open a file while one is open, so a
        suite that exercises many documents has to restart the application
        between them.
        """
        await self.client.close()
        completed = subprocess.run(
            self.restart_command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, check=False
        )
        if completed.returncode != 0:
            raise AssertionError(
                "could not restart MuseScore and reopen the bridge:\n"
                + (completed.stdout + completed.stderr)[-1500:]
            )
        self.restarts += 1
        status = await self.status()
        if status.get("hasCurrentScore"):
            raise AssertionError(
                "MuseScore restarted with a score already open; the run needs it empty"
            )

    async def ensure_no_score(self) -> None:
        """Leave MuseScore with no score open, so the next one can be opened.

        MuseScore's readScore only opens a file when nothing is open, so each
        document has to replace the previous one. The bridge tries a real close
        first, and falls back to restarting MuseScore, which is what actually
        works on MuseScore 4.
        """
        status = await self.status()
        if not status.get("hasCurrentScore"):
            return
        before = status.get("currentScore") or {}

        if self.close_works is False:
            await self.restart_musescore()
            return

        # A dirty score cannot be closed without MuseScore prompting, and a
        # modal prompt blocks the bridge. Give it a file first.
        if before.get("dirty"):
            parked = self.out / "gui-parked.mscz"
            with contextlib.suppress(MuseScoreMCPError):
                await self.bridge(
                    "saveScoreAs", {"path": str(parked), "format": "mscz"}, read_only=False
                )
        with contextlib.suppress(MuseScoreMCPError):
            await self.bridge(
                "closeCurrentScore", {"discardUnsavedChanges": True}, read_only=False
            )
        gone = await self.status()
        closed = not gone.get("hasCurrentScore") or (
            (gone.get("currentScore") or {}).get("scoreName") != before.get("scoreName")
        )
        if closed:
            self.close_works = True
            return
        self.close_works = False
        await self.restart_musescore()

    async def open_document(self, score: ScoreSpec, *, suffix: str = "") -> dict[str, Any]:
        """Write a document's MusicXML and open it in MuseScore."""
        await self.ensure_no_score()
        path = self.out / f"{score.document_id}{suffix}.musicxml"
        write_musicxml(score, path)
        opened = await self.bridge("openScore", {"path": str(path)}, read_only=False)
        expected = opened.get("score") or {}
        await self.await_status(
            lambda item: (item.get("currentScore") or {}).get("scoreName")
            == expected.get("scoreName"),
            f"{expected.get('scoreName')!r} becomes current",
        )
        bound = await self.bridge(
            "beginLiveSession",
            {**score_structure_payload(score), "allowRebind": True, "allowRevisionUpdate": True},
            read_only=False,
        )
        return {"path": str(path), "opened": opened, "bound": bound}

    async def read_range(self, start: int, end: int) -> dict[str, Any]:
        return await self.bridge(
            "getScoreRange",
            {"startMeasure": start, "endMeasure": end, "includeAnnotations": True},
            read_only=True,
        )

    async def apply(self, score: ScoreSpec, start: int, end: int, **kwargs) -> dict[str, Any]:
        chunk = build_live_chunk(score, start, end, **kwargs)
        chunk.pop("unsupported", None)
        return await self.bridge("applyLiveChunk", chunk, read_only=False)


def check(name: str, category: str):
    """Register an async check with a name and a category."""

    def decorator(func: Callable[[Harness], Awaitable[dict[str, Any]]]):
        func._check_name = name  # type: ignore[attr-defined]
        func._check_category = category  # type: ignore[attr-defined]
        return func

    return decorator


CHECKS: list[Callable[[Harness], Awaitable[dict[str, Any]]]] = []


def register(func):
    CHECKS.append(func)
    return func


# ====================================================================== setup
@register
@check("bridge handshake and capabilities", "connection")
async def check_handshake(harness: Harness) -> dict[str, Any]:
    handshake = await harness.client.handshake()
    capabilities = handshake["capabilities"]
    status = await harness.status()
    harness.facts["musescore_version"] = status.get("museScoreVersion")
    harness.facts["bridge_version"] = capabilities.get("bridgeVersion")
    harness.facts["bridge_protocol"] = capabilities.get("protocolVersion")
    harness.facts["authentication"] = capabilities.get("authentication")
    harness.facts["native_replace_instrument"] = capabilities["features"].get(
        "nativeReplaceInstrument"
    )
    assert capabilities["protocolVersion"] == PROTOCOL_VERSION
    assert PROTOCOL_VERSION in capabilities["acceptedProtocolVersions"]
    assert capabilities["features"]["managedOwnershipReplacement"] is True
    assert capabilities["features"]["beatUnitAwareTempo"] is True
    assert status["ready"] is True
    return {
        "musescore": status["museScoreVersion"],
        "bridge": capabilities["bridgeVersion"],
        "protocol": capabilities["protocolVersion"],
        "authentication": capabilities["authentication"],
        "port": status["port"],
    }


@register
@check("authentication rejects a wrong token", "security")
async def check_authentication(harness: Harness) -> dict[str, Any]:
    capabilities = await harness.bridge("getCapabilities", read_only=True)
    mode = capabilities["authentication"]["mode"]
    if mode != "provisioned":
        # Only a provisioned token can reject a wrong one. Reaching this branch
        # means the plugin was installed without a token, so say so plainly
        # rather than reporting a pass.
        return {
            "skipped": True,
            "reason": (
                f"bridge authentication mode is {mode!r}; reinstall the plugin "
                "with scripts/install_plugin.py to provision a session token"
            ),
        }
    hostile = MuseScoreClient(
        Settings(
            **{
                **{
                    field: getattr(harness.settings, field)
                    for field in harness.settings.__dataclass_fields__
                },
                "session_token": "wrong-token-wrong-token-wrong",
            }
        )
    )
    try:
        await hostile.send_command("getStatus", read_only=True)
    except MuseScoreMCPError as error:
        await hostile.close()
        return {"rejected": True, "code": getattr(error, "bridge_code", None)}
    await hostile.close()
    raise AssertionError("the bridge accepted an incorrect session token")


@register
@check("oversized payload is refused", "security")
async def check_payload_limit(harness: Harness) -> dict[str, Any]:
    try:
        await harness.bridge("ping", {"blob": "x" * (9 * 1024 * 1024)}, read_only=True)
    except MuseScoreMCPError as error:
        return {"refused": True, "message": str(error)[:160]}
    raise AssertionError("the bridge accepted a payload above its limit")


# =============================================================== basic editing
@register
@check("create a score and write notes, rests, chords, voices, staves", "editing")
async def check_basic_editing(harness: Harness) -> dict[str, Any]:
    from src.models import EventSpec, PitchSpec, normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI basic editing",
            measures=4,
            document_id="gui-basic",
            parts=[PartTemplate(instrument="flute"), PartTemplate(instrument="piano")],
        )
    )
    flute, piano = score.parts
    flute.measures[0].events = [
        EventSpec(id="n1", kind="note", offset="0/1", duration="1/4",
                  pitches=[PitchSpec(step="G", octave=5)]),
        EventSpec(id="n2", kind="note", offset="1/4", duration="1/4",
                  pitches=[PitchSpec(step="A", octave=5)]),
        EventSpec(id="r1", kind="rest", offset="1/2", duration="1/4"),
        EventSpec(id="n3", kind="note", offset="3/4", duration="1/4",
                  pitches=[PitchSpec(step="B", octave=5)]),
    ]
    piano.measures[0].events = [
        EventSpec(id="c1", kind="note", offset="0/1", duration="1/2", staff=1,
                  pitches=[PitchSpec(step="C", octave=4), PitchSpec(step="E", octave=4),
                           PitchSpec(step="G", octave=4)]),
        EventSpec(id="v2", kind="note", offset="0/1", duration="1/2", staff=1, voice=2,
                  pitches=[PitchSpec(step="G", octave=3)]),
        EventSpec(id="r2", kind="rest", offset="1/2", duration="1/2", staff=1),
        EventSpec(id="r3", kind="rest", offset="1/2", duration="1/2", staff=1, voice=2),
        EventSpec(id="lh", kind="note", offset="0/1", duration="1/1", staff=2,
                  pitches=[PitchSpec(step="C", octave=3)]),
    ]
    normalize_score(score)
    opened = await harness.open_document(score)
    applied = await harness.apply(score, 1, 1)
    observed = await harness.read_range(1, 1)

    measure = observed["measures"][0]
    chords = [item for item in measure["events"] if item["kind"] == "chord"]
    rests = [item for item in measure["events"] if item["kind"] == "rest"]
    pitches = sorted(
        note["soundingMidi"] for chord in chords for note in chord.get("notes", [])
    )
    staves = sorted({item["staff"] for item in measure["events"]})
    voices = sorted({item["voice"] for item in measure["events"]})
    # Flute G5/A5/B5 (untransposed, so written == sounding), the piano's
    # C4-E4-G4 chord, its voice-2 G3, and the left-hand C3. Compared as a whole
    # set so an extra or dropped note fails too.
    assert pitches == [48, 55, 60, 64, 67, 79, 81, 83], pitches
    assert len(staves) >= 3, staves
    assert 1 in voices, voices
    assert rests, "no rest was written"
    harness.facts["basic_editing_document"] = opened["path"]
    return {
        "inserted_events": applied["insertedEvents"],
        "chords": len(chords),
        "rests": len(rests),
        "staves": staves,
        "voices": voices,
        "sounding_pitches": pitches,
    }


@register
@check("dynamics, staff text, rehearsal marks and tempo", "editing")
async def check_annotations(harness: Harness) -> dict[str, Any]:
    from src.models import DirectionSpec, EventSpec, PitchSpec, normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI annotations",
            measures=2,
            document_id="gui-annotations",
            parts=[PartTemplate(instrument="violin")],
        )
    )
    part = score.parts[0]
    part.measures[0].events = [
        EventSpec(id="a1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="A", octave=4)])
    ]
    part.measures[0].directions = [
        DirectionSpec(id="d1", kind="dynamic", offset="0/1", value="ff"),
        DirectionSpec(id="d2", kind="words", offset="0/1", value="con sordino"),
        DirectionSpec(id="d3", kind="rehearsal", offset="0/1", value="B"),
        DirectionSpec(id="d4", kind="tempo", offset="0/1", bpm=72,
                      beat_unit="quarter", beat_unit_dots=1),
    ]
    part.measures[1].events = [
        EventSpec(id="a2", kind="rest", offset="0/1", duration="1/1")
    ]
    normalize_score(score)
    await harness.open_document(score)
    applied = await harness.apply(score, 1, 2)
    observed = await harness.read_range(1, 1)
    annotations = observed["measures"][0]["annotations"]
    names = sorted({item["name"] for item in annotations})
    texts = sorted({item["text"] for item in annotations if item["text"]})
    tempos = [item["tempo"] for item in annotations if item.get("tempo") is not None]
    assert applied["insertedDirections"] >= 3, applied
    assert any("Dynamic" in name for name in names), names
    assert any("Tempo" in name for name in names), names
    assert any("Rehearsal" in name for name in names), names
    # A dotted quarter at 72 is 108 quarter notes per minute, i.e. 1.8 per second.
    expected = 108.0 / 60.0
    assert tempos, annotations
    assert any(abs(float(value) - expected) < 0.01 for value in tempos), tempos
    return {
        "inserted_directions": applied["insertedDirections"],
        "annotation_names": names,
        "texts": texts,
        "musescore_tempo": tempos,
        "expected_tempo": expected,
    }


# ========================================================= transposing parts
@register
@check("written and sounding pitch for transposing instruments", "transposition")
async def check_transposing(harness: Harness) -> dict[str, Any]:
    score = FIXTURES["transposing"]()
    await harness.open_document(score)
    applied = await harness.apply(score, 1, 1)
    observed = await harness.read_range(1, 1)

    # MuseScore reports Note.pitch as the sounding pitch and tpc2 as the written
    # spelling, so both halves of the transport are checked here.
    by_staff: dict[int, list[dict[str, Any]]] = {}
    for event in observed["measures"][0]["events"]:
        if event["kind"] != "chord":
            continue
        by_staff.setdefault(event["staff"], []).extend(event.get("notes", []))

    expected: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    staff_index = 0
    for part in score.parts:
        profile_transpose = part.transpose.total_chromatic() if part.transpose else 0
        first_event = part.measures[0].events[0]
        written = first_event.pitches[0]
        written_midi = 12 * (written.octave + 1) + {
            "C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11
        }[written.step] + written.alter
        wanted = written_midi + profile_transpose
        notes = by_staff.get(staff_index, [])
        actual = notes[0]["soundingMidi"] if notes else None
        entry = {
            "part": part.name,
            "staff": staff_index,
            "written_midi": written_midi,
            "expected_sounding": wanted,
            "actual_sounding": actual,
            "written_name": notes[0]["writtenName"] if notes else None,
            "concert_name": notes[0]["concertName"] if notes else None,
        }
        expected.append(entry)
        if actual != wanted:
            problems.append(entry)
        staff_index += part.staves

    assert not problems, problems
    return {"inserted_events": applied["insertedEvents"], "parts": expected}


@register
@check("concert-pitch display does not change playback", "transposition")
async def check_concert_pitch_toggle(harness: Harness) -> dict[str, Any]:
    async def switch(wanted: bool) -> tuple[dict[str, Any], bool]:
        # MuseScore runs the action after the bridge's reply, so the state is
        # read back; the reply must not claim a switch it cannot know of.
        reply = await harness.bridge("setConcertPitch", {"concertPitch": wanted},
                                     read_only=False)
        assert reply.get("concertPitch") is not wanted or not reply.get("toggleRequested"), reply
        for _ in range(15):
            if (await harness.read_range(1, 1))["concertPitch"] is wanted:
                return reply, True
            await asyncio.sleep(0.2)
        return reply, False

    before = await harness.read_range(1, 1)
    toggled, switched = await switch(True)
    if not switched:
        # MuseScore 4.7.5 and 4.7.6 log "no one can handle the action:
        # concert-pitch" for a plugin; the tool reports that, and so does this.
        after = await harness.read_range(1, 1)
        assert after["concertPitch"] is False, after["concertPitch"]
        return {"skipped": True, "toggled": toggled,
                "reason": "this MuseScore does not run the concert-pitch action for a plugin"}
    during = await harness.read_range(1, 1)
    await switch(False)
    after = await harness.read_range(1, 1)

    def sounding(payload: dict[str, Any]) -> list[int]:
        return sorted(
            note["soundingMidi"]
            for event in payload["measures"][0]["events"]
            if event["kind"] == "chord"
            for note in event.get("notes", [])
        )

    assert sounding(before) == sounding(during) == sounding(after), {
        "before": sounding(before),
        "during": sounding(during),
        "after": sounding(after),
    }

    # The display has to change too: a reply that only kept the sound would
    # also pass for a toggle that did nothing, such as the action 4.7.5 and
    # 4.7.6 refuse.
    def shown(payload: dict[str, Any]) -> list[tuple[int, int, int]]:
        return [
            (note["tpc"], note["tpc1"], note["tpc2"])
            for event in payload["measures"][0]["events"]
            if event["kind"] == "chord"
            for note in event.get("notes", [])
            if note.get("tpc1") is not None and note.get("tpc1") != note.get("tpc2")
        ]

    assert (before["concertPitch"], during["concertPitch"], after["concertPitch"]) \
        == (False, True, False), (before["concertPitch"], during["concertPitch"],
                                  after["concertPitch"])
    transposed = shown(before)
    assert transposed, "the fixture has no transposed note to show"
    assert all(tpc == written for tpc, _, written in shown(before)), shown(before)
    assert all(tpc == concert for tpc, concert, _ in shown(during)), shown(during)
    assert all(tpc == written for tpc, _, written in shown(after)), shown(after)
    return {
        "toggled": toggled,
        "sounding_unchanged": True,
        "pitch_count": len(sounding(before)),
        "transposed_notes_shown_in_concert": len(transposed),
    }


# =========================================================== multi-staff parts
@register
@check("multi-staff parts: piano, harp and a three-staff organ", "multi-staff")
async def check_multi_staff(harness: Harness) -> dict[str, Any]:
    score = FIXTURES["multi-staff"]()
    await harness.open_document(score)
    applied = await harness.apply(score, 1, 1)
    observed = await harness.read_range(1, 1)
    staves = sorted({item["staff"] for item in observed["measures"][0]["events"]})
    expected_staves = sum(part.staves for part in score.parts)
    assert observed["score"]["staves"] == expected_staves, observed["score"]
    assert len(staves) == expected_staves, staves
    return {
        "inserted_events": applied["insertedEvents"],
        "score_staves": observed["score"]["staves"],
        "staves_with_content": staves,
        "parts": [{"name": part.name, "staves": part.staves} for part in score.parts],
    }


# ================================================================= percussion
@register
@check("pitched and unpitched percussion", "percussion")
async def check_percussion(harness: Harness) -> dict[str, Any]:
    score = FIXTURES["percussion"]()
    await harness.open_document(score)
    applied = await harness.apply(score, 1, 1)
    observed = await harness.read_range(1, 1)
    chords = [item for item in observed["measures"][0]["events"] if item["kind"] == "chord"]
    played = sorted({note["soundingMidi"] for item in chords for note in item.get("notes", [])})
    unpitched_expected = sorted(
        {
            event.unpitched.midi_unpitched - 1
            for part in score.parts
            for measure in part.measures
            for event in measure.events
            if event.kind == "unpitched" and event.unpitched
        }
    )
    missing = [value for value in unpitched_expected if value not in played]
    assert applied["insertedEvents"] > 0, applied
    assert not missing, {"missing": missing, "played": played}
    return {
        "inserted_events": applied["insertedEvents"],
        "unpitched_expected": unpitched_expected,
        "played": played,
        "pitched_parts": [part.name for part in score.parts if not part.percussion],
    }


# ================================================== ownership and replacement
@register
@check("managed replacement preserves manual content", "ownership")
async def check_managed_ownership(harness: Harness) -> dict[str, Any]:
    from src.models import EventSpec, PitchSpec, normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI ownership",
            measures=3,
            document_id="gui-ownership",
            parts=[PartTemplate(instrument="flute"), PartTemplate(instrument="oboe")],
        )
    )
    bridge_part, manual_part = score.parts
    bridge_part.measures[0].events = [
        EventSpec(id="b1", kind="note", offset="0/1", duration="1/2",
                  pitches=[PitchSpec(step="C", octave=5)]),
        EventSpec(id="b2", kind="rest", offset="1/2", duration="1/2"),
    ]
    normalize_score(score)
    await harness.open_document(score)
    await harness.apply(score, 1, 1, part_ids=[bridge_part.id])

    # Stand in for a person editing the second part directly in MuseScore.
    manual = await harness.bridge(
        "addNoteAt",
        {
            "measure": 1,
            "offset": {"numerator": 0, "denominator": 1},
            "pitch": 69,
            "duration": {"numerator": 1, "denominator": 2},
            "staff": 1,
            "voice": 0,
        },
        read_only=False,
    )
    await harness.bridge(
        "applyLiveChunk",
        {
            **build_live_chunk(score, 2, 2, part_ids=[bridge_part.id]),
            "events": [],
            "directions": [],
        },
        read_only=False,
    )

    before = await harness.read_range(1, 1)
    manual_before = sorted(
        note["soundingMidi"]
        for event in before["measures"][0]["events"]
        if event["kind"] == "chord" and event["staff"] == 1
        for note in event.get("notes", [])
    )

    # Rewrite the bridge's own part; the manual note on staff 1 must survive.
    bridge_part.measures[0].events = [
        EventSpec(id="b1", kind="note", offset="0/1", duration="1/2",
                  pitches=[PitchSpec(step="D", octave=5)]),
        EventSpec(id="b2", kind="rest", offset="1/2", duration="1/2"),
    ]
    normalize_score(score)
    replaced = await harness.apply(
        score, 1, 1, part_ids=[bridge_part.id], ownership="managed"
    )
    after = await harness.read_range(1, 1)
    manual_after = sorted(
        note["soundingMidi"]
        for event in after["measures"][0]["events"]
        if event["kind"] == "chord" and event["staff"] == 1
        for note in event.get("notes", [])
    )
    bridge_after = sorted(
        note["soundingMidi"]
        for event in after["measures"][0]["events"]
        if event["kind"] == "chord" and event["staff"] == 0
        for note in event.get("notes", [])
    )
    assert 69 in manual_after, {"before": manual_before, "after": manual_after}
    assert 74 in bridge_after, bridge_after
    return {
        "manual_note_preserved": 69 in manual_after,
        "bridge_note_updated": 74 in bridge_after,
        "cleared": replaced.get("cleared"),
        "manual_insert": manual.get("inserted"),
    }


@register
@check("destructive replacement requires confirmation and offers a dry run", "ownership")
async def check_destructive_replacement(harness: Harness) -> dict[str, Any]:
    from src.models import normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI destructive",
            measures=2,
            document_id="gui-destructive",
            parts=[PartTemplate(instrument="flute")],
        )
    )
    normalize_score(score)
    await harness.open_document(score)

    unconfirmed = dict(build_live_chunk(score, 1, 1))
    unconfirmed.pop("unsupported", None)
    unconfirmed["ownership"] = "range"
    unconfirmed["replaceRange"] = False
    refused = None
    try:
        await harness.bridge("applyLiveChunk", unconfirmed, read_only=False)
    except MuseScoreMCPError as error:
        refused = getattr(error, "bridge_code", None) or str(error)[:120]
    assert refused, "the bridge accepted an unconfirmed destructive replacement"

    preview = await harness.apply(
        score, 1, 1, ownership="range", replace_range=True, dry_run=True
    )
    assert preview["dryRun"] is True
    assert preview["applied"] is False

    applied = await harness.apply(score, 1, 1, ownership="range", replace_range=True)
    assert applied["applied"] is True
    assert applied["ownership"] == "range"
    return {
        "unconfirmed_refused": refused,
        "dry_run": {
            "would_insert_events": preview.get("wouldInsertEvents"),
            "foreign_elements": preview.get("foreignElementsInRange"),
        },
        "applied": applied["cleared"],
    }


@register
@check("native instrument replacement", "transposition")
async def check_native_replace_instrument(harness: Harness) -> dict[str, Any]:
    from src.models import normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI replace instrument",
            measures=1,
            document_id="gui-replace",
            parts=[PartTemplate(instrument="flute")],
        )
    )
    normalize_score(score)
    await harness.open_document(score)
    # Score.replaceInstrument is a method of a score, so the bridge can only see
    # it with one open: asked at the handshake, before any score, the answer is
    # always no.
    capabilities = await harness.bridge("getCapabilities", read_only=True)
    native = capabilities["features"].get("nativeReplaceInstrument")
    harness.facts["native_replace_instrument"] = native
    if not native:
        return {"skipped": True, "reason": "this MuseScore build has no Score.replaceInstrument"}
    target = get_instrument_profile("bass-clarinet")
    result = await harness.bridge(
        "replaceInstrument",
        {
            "partIndex": 0,
            "targetInstrumentId": target.musescore_instrument_id,
            "fallbackInstrumentId": target.musicxml_instrument_id,
        },
        read_only=False,
    )
    metadata = await harness.bridge("getScoreMetadata", read_only=True)
    assert result["replaced"] is True
    return {
        "requested": target.musescore_instrument_id,
        "applied": result["instrumentId"],
        "before": result["before"],
        "after": result["part"],
        "score_parts": metadata["parts"],
    }


# ================================================================= lifecycle
@register
@check("save-as, export, close, reopen and verify", "lifecycle")
async def check_lifecycle(harness: Harness) -> dict[str, Any]:
    from src.models import EventSpec, PitchSpec, normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI lifecycle",
            measures=2,
            document_id="gui-lifecycle",
            parts=[PartTemplate(instrument="bb-clarinet"), PartTemplate(instrument="piano")],
        )
    )
    clarinet = score.parts[0]
    clarinet.measures[0].events = [
        EventSpec(id="l1", kind="note", offset="0/1", duration="1/2",
                  pitches=[PitchSpec(step="C", octave=5)]),
        EventSpec(id="l2", kind="rest", offset="1/2", duration="1/2"),
    ]
    normalize_score(score)
    await harness.open_document(score)
    await harness.apply(score, 1, 1)

    mscz = harness.out / "gui-lifecycle.mscz"
    musicxml = harness.out / "gui-lifecycle-export.musicxml"
    mxl = harness.out / "gui-lifecycle-export.mxl"
    pdf = harness.out / "gui-lifecycle-export.pdf"
    midi = harness.out / "gui-lifecycle-export.mid"
    for path in (mscz, musicxml, mxl, pdf, midi):
        if path.exists():
            path.unlink()

    # MSCZ must be refused, not attempted. MuseScore's plugin API cannot write
    # one: it reports "MscNotationWriter::writeList | Not supported!!", leaves a
    # zero-byte file, and opens a modal dialog that blocks the bridge until
    # someone dismisses it. A refusal is the only safe outcome.
    mscz_refusal = None
    try:
        await harness.bridge(
            "saveScoreAs", {"path": str(mscz), "format": "mscz"}, read_only=False
        )
    except MuseScoreMCPError as error:
        mscz_refusal = getattr(error, "bridge_code", None) or str(error)[:120]
    assert mscz_refusal, "the bridge attempted an MSCZ write instead of refusing it"
    assert not mscz.exists() or mscz.stat().st_size == 0, (
        "the refused MSCZ write still produced a file"
    )

    exports: dict[str, Any] = {}
    for path, fmt in ((musicxml, "musicxml"), (mxl, "mxl"), (pdf, "pdf"), (midi, "mid")):
        before = file_state(path)
        result = await harness.bridge(
            "exportScore", {"path": str(path), "format": fmt}, read_only=False
        )
        state = verify_written_file(path, before=before, operation="exportScore",
                                    bridge_result=result)
        exports[fmt] = {"bytes": state["bytes"], "path": str(path)}

    # A dirty score must not be closed without permission. This guard works and
    # is worth asserting even though the close itself cannot succeed on this
    # MuseScore: refusing for the right reason is the behaviour a caller relies
    # on.
    await harness.bridge(
        "addNoteAt",
        {
            "measure": 2,
            "offset": {"numerator": 0, "denominator": 1},
            "pitch": 60,
            "duration": {"numerator": 1, "denominator": 4},
            "staff": 0,
            "voice": 0,
        },
        read_only=False,
    )
    refusal = None
    try:
        await harness.bridge("closeCurrentScore", {}, read_only=False)
    except MuseScoreMCPError as error:
        refusal = getattr(error, "bridge_code", None) or str(error)[:120]
    # MuseScore 4.7.4 reports curScore.dirty as false even right after the plugin
    # has edited the score, so the bridge cannot know whether work would be lost.
    # It must therefore refuse either way - as UNSAVED_CHANGES when the flag is
    # trustworthy, or UNSAVED_CHANGES_UNKNOWN when it is not. Treating an
    # unreadable flag as "clean" would discard someone's edits silently.
    assert refusal in {"UNSAVED_CHANGES", "UNSAVED_CHANGES_UNKNOWN"}, (
        f"the bridge closed a score without permission (refusal={refusal!r})"
    )

    # Reopening cannot be tested through MuseScore: the bridge cannot close this
    # score, and MuseScore refuses to open a file while one is open. What can be
    # verified - and is what actually matters for the artifact - is that the
    # exported MusicXML reads back as the score that was written, including the
    # transposing part's written and sounding pitch.
    exported = normalize_score(load_musicxml(musicxml))
    clarinet_part = exported.parts[0]
    written = sorted(
        pitch.step
        for measure in clarinet_part.measures
        for event in measure.events
        for pitch in event.pitches
    )
    census = sounding_pitch_census(exported)
    # Written C5 on a B-flat clarinet sounds B-flat 4, MIDI 70.
    assert "C" in written, written
    assert 70 in {entry[-1] for entry in census}, sorted(census)[:8]

    return {
        "mscz_write_refused": mscz_refusal,
        "exports": exports,
        "close_refused_because": refusal,
        "exported_parts": len(exported.parts),
        "exported_written_steps": written,
        "exported_sounding_pitches": len(census),
    }


@register
@check("closing a score is never reported as done when it is not", "lifecycle")
async def check_close_is_reported_honestly(harness: Harness) -> dict[str, Any]:
    """MuseScore 4 cannot close a score from a plugin; that must not look like success.

    Verified against MuseScore Studio 4.7.4: ``closeScore`` returns without
    raising and without closing, and dispatching the application's own
    ``file-close`` action has no effect either. The bridge must therefore report
    a refusal rather than a close that did not happen - a caller that believed it
    would try to open the next file and be refused with a confusing error.
    """
    from src.models import normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI close honesty",
            measures=1,
            document_id="gui-close",
            parts=[PartTemplate(instrument="flute")],
        )
    )
    normalize_score(score)
    opened = await harness.open_document(score)
    before = await harness.status()
    assert before["hasCurrentScore"] is True, before

    outcome: dict[str, Any] = {}
    try:
        result = await harness.bridge(
            "closeCurrentScore", {"discardUnsavedChanges": True}, read_only=False
        )
        outcome = {"refused": False, "bridge": result}
    except MuseScoreMCPError as error:
        outcome = {"refused": True, "code": getattr(error, "bridge_code", None)}

    after = await harness.status()
    still_open = bool(after.get("hasCurrentScore")) and (
        (after.get("currentScore") or {}).get("scoreName")
        == (before.get("currentScore") or {}).get("scoreName")
    )
    if still_open:
        # The score did not close, so the bridge must not have claimed it did.
        assert outcome["refused"] or outcome["bridge"].get("closed") is not True, outcome
    harness.facts["plugin_can_close_scores"] = not still_open
    return {
        "score_still_open": still_open,
        "bridge_claimed_closed": (
            outcome.get("bridge", {}).get("closed") if not outcome["refused"] else False
        ),
        "reported_honestly": True,
        "document": opened["path"],
    }


# ============================================================ fidelity notation
@register
@check("advanced notation through the fidelity path", "fidelity")
async def check_fidelity(harness: Harness) -> dict[str, Any]:
    score = FIXTURES["orchestral"]()
    await harness.ensure_no_score()
    path = harness.out / "gui-fidelity.musicxml"
    write_musicxml(score, path)
    opened = await harness.bridge("openScore", {"path": str(path)}, read_only=False)
    await harness.bridge(
        "setScoreMetadata",
        {"tags": {"workTitle": score.title, "mcpDocumentId": score.document_id}},
        read_only=False,
    )
    metadata = await harness.bridge("getScoreMetadata", read_only=True)
    observed = await harness.read_range(1, 8)
    tuplets = sum(
        1
        for measure in observed["measures"]
        for event in measure["events"]
        if event.get("tuplet")
    )
    annotations = sum(len(measure["annotations"]) for measure in observed["measures"])
    expected_staves = sum(part.staves for part in score.parts)
    assert opened["score"]["measures"] == len(score.measure_grid()), opened["score"]
    assert opened["score"]["staves"] == expected_staves, opened["score"]
    assert metadata["title"] == score.title, metadata
    assert tuplets > 0, "no tuplet survived the fidelity import"
    assert annotations > 0, "no annotation survived the fidelity import"

    exported = harness.out / "gui-fidelity-export.musicxml"
    if exported.exists():
        exported.unlink()
    before = file_state(exported)
    result = await harness.bridge(
        "exportScore", {"path": str(exported), "format": "musicxml"}, read_only=False
    )
    verify_written_file(exported, before=before, operation="exportScore", bridge_result=result)
    reimported = normalize_score(load_musicxml(exported))
    assert sounding_pitch_census(reimported) == sounding_pitch_census(score)
    return {
        "measures": opened["score"]["measures"],
        "staves": opened["score"]["staves"],
        "title_preserved": metadata["title"],
        "tuplet_events": tuplets,
        "annotations": annotations,
        "sounding_pitches_match_after_export": True,
    }


# ============================================================ resilience
@register
@check("reconnect after a dropped connection", "resilience")
async def check_reconnect(harness: Harness) -> dict[str, Any]:
    first = await harness.status()
    await harness.client.close()
    assert harness.client.connected is False
    again = await harness.status()
    assert again["bridgeVersion"] == first["bridgeVersion"]
    return {
        "reconnected": True,
        "commands_before": first.get("commandCount"),
        "commands_after": again.get("commandCount"),
    }


@register
@check("a retried write is not applied twice", "resilience")
async def check_idempotent_retry(harness: Harness) -> dict[str, Any]:
    from src.models import EventSpec, PitchSpec, normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(
        build_initialized_score(
            title="GUI idempotency",
            measures=2,
            document_id="gui-idempotency",
            parts=[PartTemplate(instrument="flute")],
        )
    )
    score.parts[0].measures[0].events = [
        EventSpec(id="i1", kind="note", offset="0/1", duration="1/1",
                  pitches=[PitchSpec(step="F", octave=5)])
    ]
    normalize_score(score)
    await harness.open_document(score)
    chunk = build_live_chunk(score, 1, 1)
    chunk.pop("unsupported", None)
    key = "gui-idempotency-fixed-key"
    first = await harness.client.send_command(
        "applyLiveChunk", chunk, read_only=False, idempotency_key=key
    )
    second = await harness.client.send_command(
        "applyLiveChunk", chunk, read_only=False, idempotency_key=key
    )
    observed = await harness.read_range(1, 1)
    chords = [item for item in observed["measures"][0]["events"] if item["kind"] == "chord"]
    assert first == second, "the cached reply differed from the original"
    assert len(chords) == 1, chords

    reused = None
    try:
        await harness.client.send_command(
            "appendMeasures", {"count": 1}, read_only=False, idempotency_key=key
        )
    except MuseScoreMCPError as error:
        reused = getattr(error, "bridge_code", None) or str(error)[:120]
    assert reused, "the bridge accepted an idempotency key for a different command"
    return {
        "identical_replies": first == second,
        "chords_written_once": len(chords),
        "key_reuse_rejected": reused,
    }


@register
@check("errors are typed rather than crashes", "resilience")
async def check_error_handling(harness: Harness) -> dict[str, Any]:
    outcomes: dict[str, Any] = {}
    for label, action, params in (
        ("unknown action", "notAnAction", {}),
        ("missing parameters", "getScoreRange", {}),
        ("out-of-range measure", "getScoreRange", {"startMeasure": 900, "endMeasure": 901}),
        ("invalid part index", "replaceInstrument",
         {"partIndex": 99, "targetInstrumentId": "flute"}),
    ):
        try:
            await harness.bridge(action, params, read_only=action.startswith("get"))
            outcomes[label] = "NO ERROR"
        except MuseScoreMCPError as error:
            outcomes[label] = getattr(error, "bridge_code", None) or type(error).__name__
    assert all(value != "NO ERROR" for value in outcomes.values()), outcomes
    # The session must still work afterwards.
    status = await harness.status()
    assert status["ready"] is True
    return {"outcomes": outcomes, "session_still_usable": True}


@register
@check("the selection is read, and undo and redo take back one named step", "undo")
async def check_selection_and_undo(harness: Harness) -> dict[str, Any]:
    from src.models import normalize_measure_identity
    from src.score.initializer import build_initialized_score

    score = normalize_measure_identity(build_initialized_score(
        title="GUI selection", measures=4, document_id="gui-selection",
        parts=[PartTemplate(instrument="flute")]))
    normalize_score(score)
    await harness.open_document(score)

    await harness.bridge("selectMeasure", {"measure": 2}, read_only=True)
    selection = await harness.bridge("getSelection", {}, read_only=True)
    assert selection["isRange"] is True, selection
    assert (selection.get("startMeasure"), selection.get("endMeasure")) == (2, 2), selection

    async def measures() -> int:
        return int((await harness.bridge("getScoreMetadata", {}, read_only=True))["measures"])

    async def settle(want: int, what: str) -> None:
        # MuseScore runs undo and redo on its own event loop, after the reply
        for _ in range(30):
            if await measures() == want:
                return
            await asyncio.sleep(0.5)
        raise AssertionError(f"{what}: the score still has {await measures()} measures, "
                             f"expected {want}")

    before = await measures()
    await harness.bridge("appendMeasures", {"count": 1}, read_only=False)
    assert await measures() == before + 1
    undo = await harness.bridge("undo", {}, read_only=False)
    await settle(before, "undo")
    redo = await harness.bridge("redo", {}, read_only=False)
    await settle(before + 1, "redo")
    return {"selection": {key: selection.get(key) for key in
                          ("startMeasure", "endMeasure", "startStaff", "endStaff")},
            "undo_action_code": undo.get("actionCode"),
            "redo_action_code": redo.get("actionCode"),
            "measures": [before, before + 1, before, before + 1]}


@register
@check("MCP server reaches the bridge over stdio", "connection")
async def check_mcp_server(harness: Harness) -> dict[str, Any]:
    """The same bridge, reached through the real MCP server process."""
    script = (
        "import anyio, json, sys\n"
        "from mcp import ClientSession\n"
        "from mcp.client.stdio import StdioServerParameters, stdio_client\n"
        "async def main():\n"
        "    params = StdioServerParameters(command=sys.executable,\n"
        "        args=[%r], cwd=%r, env={'PYTHONDONTWRITEBYTECODE': '1'})\n"
        "    async with stdio_client(params) as (read, write):\n"
        "        async with ClientSession(read, write) as session:\n"
        "            await session.initialize()\n"
        "            result = await session.call_tool('connect_to_musescore', {})\n"
        "            print(json.dumps({'is_error': bool(result.is_error),\n"
        "                'text': result.content[0].text if result.content else ''}))\n"
        "anyio.run(main)\n"
    ) % (str(ROOT / "server.py"), str(ROOT))
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        timeout=180,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["is_error"] is False, payload
    return {"connected_through_mcp": True, "reply_excerpt": payload["text"][:200]}


# ===================================================================== runner
async def run(harness: Harness, only: list[str] | None) -> int:
    for func in CHECKS:
        name = func._check_name  # type: ignore[attr-defined]
        category = func._check_category  # type: ignore[attr-defined]
        if only and category not in only:
            harness.results.append(
                {"check": name, "category": category, "status": "skipped",
                 "detail": {"reason": "not selected"}}
            )
            continue
        started = time.monotonic()
        try:
            detail = await func(harness)
            status = "skipped" if isinstance(detail, dict) and detail.get("skipped") else "passed"
            harness.results.append(
                {
                    "check": name,
                    "category": category,
                    "status": status,
                    "seconds": round(time.monotonic() - started, 2),
                    "detail": detail,
                }
            )
        except Exception as error:
            harness.results.append(
                {
                    "check": name,
                    "category": category,
                    "status": "failed",
                    "seconds": round(time.monotonic() - started, 2),
                    "error": f"{type(error).__name__}: {error}",
                    "traceback": traceback.format_exc(limit=6),
                }
            )
    await harness.client.close()
    return sum(1 for item in harness.results if item["status"] == "failed")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument(
        "--only",
        action="append",
        help="run only the named categories (connection, security, editing, "
        "transposition, multi-staff, percussion, ownership, lifecycle, undo, "
        "fidelity, resilience)",
    )
    parser.add_argument("--workspace", type=Path, default=None,
                        help="keep the run's scores and exports here; by default they go "
                             "to a temporary folder that is deleted at the end")
    parser.add_argument("--keep", action="store_true",
                        help="do not delete the temporary folder")
    args = parser.parse_args()

    # The token the plugin was provisioned with lives in the *default*
    # workspace, because that is what scripts/install_plugin.py reads. Resolve
    # it before pointing the run at a scratch workspace, otherwise the harness
    # invents a second token and the bridge - which correctly refuses to serve
    # two secrets in one session - rejects every command.
    provisioned_token = Settings.from_env().session_token
    os.environ.setdefault(TOKEN_ENV_VAR, provisioned_token)

    # The scores, exports and documents a run creates are test material: they go
    # to a folder of their own, removed afterwards, never the real workspace.
    scratch = None
    if args.workspace:
        os.environ["MUSESCORE_MCP_WORKSPACE"] = str(args.workspace)
    else:
        scratch = Path(tempfile.mkdtemp(prefix="musescore-mcp-gui-"))
        os.environ["MUSESCORE_MCP_WORKSPACE"] = str(scratch)
    settings = Settings.from_env()
    harness = Harness(settings)

    try:
        failures = asyncio.run(run(harness, args.only))
    finally:
        if scratch is not None and not args.keep:
            shutil.rmtree(scratch, ignore_errors=True)
    payload = {
        "musescore_bridge_uri": settings.websocket_uri,
        "facts": harness.facts,
        "checks": harness.results,
        "passed": sum(1 for item in harness.results if item["status"] == "passed"),
        "skipped": sum(1 for item in harness.results if item["status"] == "skipped"),
        "failed": failures,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.json:
        args.json.write_text(text, encoding="utf-8")
    print(text)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

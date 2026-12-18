"""A score read from a PDF that a notation program wrote.

Such a PDF is no picture: it says which symbol of the music font stands where,
so its notes can be read instead of recognised (see :mod:`src.omr.engraved`).
One call without ``parts`` lists the staves; a second says which instrument
each is for and makes the document.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Context
from pydantic import BaseModel, ConfigDict, Field

from ..config import Settings
from ..instruments import PartTemplate
from ..omr.engraved import Reading, clef_spec, read_engraved
from ..omr.engraved_score import StaffSource, build_score, divided, without_opening
from ..score.normalize import normalize_score
from ..score.validator import validate_score
from ..score.workspace import ScoreWorkspace
from .common import WRITE, keep_alive

MAX_PROBLEMS = 200


class EngravedPart(BaseModel):
    """One part of the new score and the staff of the PDF it is read from."""

    model_config = ConfigDict(extra="forbid")

    staff: int = Field(ge=1, description="The staff of the PDF's system, from 1 at the top")
    instrument: str = Field(description="Catalog ID, MuseScore ID, or unique alias")
    name: str | None = None
    abbreviation: str | None = None
    player: Literal["upper", "lower"] | None = Field(
        default=None, description="Take one player's line of a staff two players share")
    changes: dict[int, str] = Field(
        default_factory=dict,
        description="Bars at which the player takes another instrument: bar -> catalog ID")
    percussion_note: int | None = Field(
        default=None, ge=1, le=128,
        description="MIDI percussion note, from 1, where the instrument's own is not meant")


def staves_found(reading: Reading) -> list[dict[str, Any]]:
    """What each staff of the PDF is, to say which instrument it is for."""
    found = []
    for number, (bars, name) in enumerate(zip(reading.staves, reading.names, strict=True), 1):
        sign, line, octave = clef_spec(bars[0].clef)
        chords = [c for bar in bars for c in bar.chords if not c.rest]
        entry: dict[str, Any] = {
            "staff": number, "name": name, "bars": sum(bar.many for bar in bars),
            "clef": f"{sign}{line or ''}" + (f"{octave:+d}" if octave else ""),
            "key_fifths": bars[0].key, "notes": len(chords),
            "bars_with_two_voices": sum(1 for bar in bars if len(bar.voices) > 1),
            "chords": sum(1 for c in chords if len(c.steps) > 1)}
        silent = 0
        for bar in bars:
            if any(not c.rest for c in bar.chords):
                break
            silent += bar.many
        if silent:
            entry["silent_opening_bars"] = silent
        found.append(entry)
    return found


def sources_of(reading: Reading, parts: list[EngravedPart], skip: int) -> list[StaffSource]:
    """The parts asked for, each with the bars of its staff."""
    sources = []
    for part in parts:
        if part.staff > len(reading.staves):
            raise ValueError(f"staff {part.staff}: the PDF's systems have "
                             f"{len(reading.staves)} staves")
        template = PartTemplate(instrument=part.instrument, name=part.name,
                                abbreviation=part.abbreviation)
        source = StaffSource.of(reading, part.staff - 1, template, part.changes,
                                part.percussion_note)
        if part.player is not None:
            source.bars = divided(source.bars)[0 if part.player == "upper" else 1]
        sources.append(without_opening(source, skip) if skip else source)
    return sources


def setup_engraved_tools(mcp: Any, workspace: ScoreWorkspace, settings: Settings) -> None:
    @mcp.tool(title="Read a PDF that a notation program wrote", annotations=WRITE)
    async def read_engraved_pdf(
        source: str,
        parts: list[EngravedPart] | None = None,
        pages: list[int] | None = None,
        title: str | None = None,
        composer: str | None = None,
        document_id: str | None = None,
        skip_opening_bars: int = 0,
        staff_height_mm: float = 4.4,
        replace_existing: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Read the notes of a PDF exported by a notation program, without recognition.

        A PDF written by MuseScore, Dorico or another program with a SMuFL
        music font holds every symbol and its exact place. This reads them:
        notes, rhythm, voices, tuplets, ties, slurs, articulations, dynamics,
        hairpins, words, keys, metres and repeats. It is far more reliable
        than recognising a picture; use ``recognize_score_pages`` for a scan,
        which this refuses.

        Call it first without ``parts``: it lists the staves of the systems
        with their printed names, clefs and bars, and the ``problems`` - the
        places where a symbol could not be placed or a bar does not add up.
        Then call it with ``parts``, one for each part of the new score in
        score order, to make the document. A staff that two players share can
        be named twice, with ``player`` "upper" and "lower". The notes are
        taken as written for the instrument named: a full score is often
        printed at concert pitch, where a transposing instrument would sound
        wrong, so read the part's own PDF instead. Needs mutool (mupdf-tools).
        """
        path = settings.resolve_allowed_path(source, must_exist=True)
        wanted = sorted(set(pages)) if pages else None
        if wanted and wanted[0] < 1:
            raise ValueError("pages count from 1")

        def run() -> dict[str, Any]:
            reading = read_engraved(path, wanted)
            result: dict[str, Any] = {
                "source_path": str(path), "staves": staves_found(reading),
                "problems": reading.problems[:MAX_PROBLEMS],
                "problem_count": len(reading.problems)}
            if not parts:
                result["created"] = False
                result["next"] = ("call again with parts, one for each part of the score: "
                                  "the staff it is read from and its instrument")
                return result
            name = document_id or re.sub(r"[^A-Za-z0-9_.-]+", "-", Path(path).stem).strip("-.")
            exists = workspace.json_path(name).exists()
            if exists and not replace_existing:
                raise ValueError(f"document {name!r} exists; pass replace_existing=true or "
                                 "another document_id")
            score = build_score(sources_of(reading, parts, skip_opening_bars),
                                title=title or Path(path).stem, composer=composer,
                                document_id=name, staff_height=staff_height_mm)
            normalize_score(score)
            if exists:
                current = workspace.load(name)
                score, report = workspace.replace(score, expected_revision=current.revision)
            else:
                score = workspace.create_from_spec(score)
                report = validate_score(score)
            return {**result, "created": True, "score": score.summary(),
                    "json_path": str(workspace.json_path(name)),
                    "musicxml_path": str(workspace.musicxml_path(name)),
                    "validation": report.as_dict()}

        return await keep_alive(ctx, asyncio.to_thread(run), "reading the PDF's drawing")

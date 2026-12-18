"""Export a score, and export the part every player actually reads from.

A conductor's score and a player's part are different documents. The score puts
twenty-three staves on a page; the part puts one, with the other twenty-two
turned into multi-bar rests, its own page turns, and its own cues. MuseScore
builds those itself, from the instruments in the score, and ``--score-parts``
hands them back as complete MuseScore files - which means a part carries the
score's style sheet and looks like the score it came from, instead of like a
MusicXML round trip.

That is the whole reason this goes through MuseScore rather than through the
canonical model. A one-instrument :class:`~src.models.ScoreSpec` written out as
MusicXML would be a one-staff score, not a part: no multi-bar rests, no part
layout, and the style sheet gone. See ``docs/TRANSCRIBING.md`` on why a round
trip is never the way to produce something a reader will hold.

Both audio and paper come out of the same two calls. MuseScore synthesises the
same file it engraves, so a part exported to ``.mp3`` is that one player's line,
which is what a player wants to practise against and what no printed part can
give them.
"""

from __future__ import annotations

import asyncio
import base64
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import MuseScoreExportError
from .renderer import AUDIO_FORMATS, MuseScoreRenderer

#: What a part file may be called. Instrument names carry flat signs, slashes
#: and full stops - "Clarinetto 1 (B♭)", "Trombone 3 / Tuba" - and a file name
#: has to survive all three without two parts colliding.
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ScorePart:
    """One instrument's part, as MuseScore built it."""

    index: int
    name: str
    path: Path

    def as_dict(self) -> dict[str, Any]:
        return {"index": self.index, "name": self.name, "path": str(self.path),
                "bytes": self.path.stat().st_size if self.path.exists() else 0}


def file_name_for(name: str, *, index: int) -> str:
    """A file name for a part, unique even when two instruments share a name.

    The index is always present because "Flauto 1" and "Flauto 2" differ but
    "Violino 1" and "Violino 1" - two players on one printed name - do not.
    """
    folded = unicodedata.normalize("NFKD", name)
    folded = folded.replace("♭", "b").replace("♯", "#")
    safe = _UNSAFE.sub("_", folded).strip("._-")
    return f"{index:02d}-{safe or 'part'}"


async def extract_parts(renderer: MuseScoreRenderer, source: Path,
                        into: Path) -> list[ScorePart]:
    """Write one MuseScore file per instrument and return them in score order."""
    data = await renderer.score_parts(source)
    return await asyncio.to_thread(write_parts, data, source, into)


def write_parts(data: dict[str, Any], source: Path, into: Path) -> list[ScorePart]:
    """Turn MuseScore's parts payload into files on disk."""
    names = data.get("parts") or []
    blobs = data.get("partsBin") or []
    if not names or len(names) != len(blobs):
        raise MuseScoreExportError(
            "MuseScore returned no usable parts for this score.",
            details={"source": str(source), "names": len(names),
                     "files": len(blobs)},
        )
    into.mkdir(parents=True, exist_ok=True)
    parts: list[ScorePart] = []
    for index, (name, blob) in enumerate(zip(names, blobs, strict=True), start=1):
        path = into / f"{file_name_for(name, index=index)}.mscz"
        path.write_bytes(base64.b64decode(blob))
        parts.append(ScorePart(index=index, name=name, path=path))
    return parts


def select(parts: list[ScorePart], wanted: list[str] | None) -> list[ScorePart]:
    """The parts a caller asked for, by name or by index, in score order.

    Matching is case-insensitive and ignores the decorations that make an
    instrument name hard to type: "clarinetto 1" finds "Clarinetto 1 (B♭)".
    """
    if not wanted:
        return parts
    chosen: list[ScorePart] = []
    missing: list[str] = []
    for request in wanted:
        text = request.strip()
        found = [part for part in parts if _matches(part, text)]
        if not found:
            missing.append(request)
        for part in found:
            if part not in chosen:
                chosen.append(part)
    if missing:
        raise MuseScoreExportError(
            "No part of this score matches what was asked for.",
            details={"not_found": missing,
                     "available": [part.name for part in parts]},
        )
    return sorted(chosen, key=lambda part: part.index)


def _matches(part: ScorePart, text: str) -> bool:
    if text.isdigit() and int(text) == part.index:
        return True
    name = _loose(part.name)
    wanted = _loose(text)
    return wanted == name or (len(wanted) >= 3 and name.startswith(wanted))


def _loose(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).casefold()
    return _UNSAFE.sub(" ", folded).strip()


def is_audio(export_format: str) -> bool:
    return export_format.lower().lstrip(".") in AUDIO_FORMATS

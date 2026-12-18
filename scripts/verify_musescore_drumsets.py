#!/usr/bin/env python3
"""Verify the percussion mapping against a real MuseScore installation.

MuseScore defines, per percussion instrument, a *drumset*: for each playable
sound a MIDI playback note, a staff line, a notehead and a stem direction. Those
values are the ones a score has to use for a percussion part to look and sound
the way MuseScore's own palettes produce it, and they are not guessable - the
crash pair sits on a different line than the suspended cymbal, and the wood
blocks sit off the staff.

This script reads them out of MuseScore instead of trusting a hand-written
table. It builds a MusicXML score with one part per percussion instrument in the
catalog, has MuseScore convert it to uncompressed ``.mscx``, and reads the
``<Drum>`` elements MuseScore writes for each part. Those elements are then
compared with :mod:`src.percussion`.

``line`` is MuseScore's own unit: half-spaces measured downwards from the top
staff line, so on a five-line staff 0 is the top line and 8 the bottom one.
:mod:`src.percussion` stores exactly that number, so the comparison is direct.

Exit status is 0 when every catalog sound matches a MuseScore drum entry.

Usage:

    python scripts/verify_musescore_drumsets.py
    python scripts/verify_musescore_drumsets.py --json drumsets.json --report
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.instruments import INSTRUMENT_PROFILES
from src.musescore_versions import launcher
from src.percussion import (
    PERCUSSION_SOUNDS,
    sounds_for_musescore_instrument,
)

# MuseScore writes the stem direction as its DirectionV enum, which is
# AUTO = 0, UP = 1, DOWN = 2. A drumset entry practically always states an
# explicit direction, because that is what separates a hi-hat played with the
# foot from one played with a stick.
MUSESCORE_STEM = {"0": "auto", "1": "up", "2": "down"}


def find_musescore(explicit: str | None) -> str:
    if explicit:
        return explicit
    from_env = os.environ.get("MUSESCORE_EXECUTABLE")
    if from_env and Path(from_env).exists():
        return from_env
    for candidate in ("mscore4portable", "mscore", "musescore4", "musescore"):
        located = shutil.which(candidate)
        if located:
            return launcher(located)
    raise SystemExit("No MuseScore command line found; set MUSESCORE_EXECUTABLE.")


def percussion_profiles() -> list[Any]:
    """Percussion instruments in the catalog, one entry per MuseScore id.

    Several catalog entries share a MuseScore id on purpose (an alias, or a
    variant), and MuseScore would collapse them into one part, so the score is
    built from distinct MuseScore ids.
    """
    by_musescore: dict[str, Any] = {}
    for profile in INSTRUMENT_PROFILES.values():
        if not profile.percussion or not profile.musescore_instrument_id:
            continue
        by_musescore.setdefault(profile.musescore_instrument_id, profile)
    return [by_musescore[key] for key in sorted(by_musescore)]


def build_score(profiles: list[Any]) -> str:
    """A minimal MusicXML score: one whole-measure rest per percussion part."""
    parts = []
    bodies = []
    for index, profile in enumerate(profiles, start=1):
        part_id = f"P{index}"
        sound = f"<instrument-sound>{profile.instrument_sound}</instrument-sound>" if (
            profile.instrument_sound
        ) else ""
        parts.append(
            f'    <score-part id="{part_id}">'
            f"<part-name>{profile.name}</part-name>"
            f'<score-instrument id="{part_id}-I1">'
            f"<instrument-name>{profile.name}</instrument-name>{sound}"
            f"</score-instrument></score-part>"
        )
        bodies.append(
            f'  <part id="{part_id}"><measure number="1"><attributes>'
            f"<divisions>4</divisions><key><fifths>0</fifths></key>"
            f"<time><beats>4</beats><beat-type>4</beat-type></time>"
            f"<clef><sign>percussion</sign><line>2</line></clef></attributes>"
            f"<note><rest measure=\"yes\"/><duration>16</duration></note>"
            f"</measure></part>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<score-partwise version="4.0">\n'
        "  <part-list>\n" + "\n".join(parts) + "\n  </part-list>\n"
        + "\n".join(bodies)
        + "\n</score-partwise>\n"
    )


def read_drumsets(mscx: Path) -> dict[str, list[dict[str, Any]]]:
    """Every ``<Drum>`` MuseScore wrote, keyed by MuseScore instrument id."""
    root = ET.parse(mscx).getroot()
    observed: dict[str, list[dict[str, Any]]] = {}
    for part in root.iter("Part"):
        instrument = part.find("Instrument")
        if instrument is None:
            continue
        instrument_id = instrument.get("id")
        if not instrument_id:
            continue
        drums = []
        for drum in instrument.findall("Drum"):
            pitch = drum.get("pitch")
            if pitch is None:
                continue
            line = drum.findtext("line")
            drums.append(
                {
                    "midi_note": int(pitch),
                    "name": drum.findtext("name"),
                    "staff_line": int(line) if line is not None else 0,
                    "notehead": drum.findtext("head") or "normal",
                    "stem": MUSESCORE_STEM.get(drum.findtext("stem") or "0", "up"),
                    "voice": int(drum.findtext("voice") or 0) + 1,
                }
            )
        if drums:
            observed[instrument_id] = drums
    return observed


def compare(observed: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Compare every catalog sound with MuseScore's drumset for its instrument."""
    entries: list[dict[str, Any]] = []
    mismatches = 0
    for sound in PERCUSSION_SOUNDS.values():
        musescore_id = sound.musescore_instrument_id
        drums = observed.get(musescore_id or "", [])
        match = next(
            (item for item in drums if item["midi_note"] == sound.midi_note), None
        )
        differences: list[str] = []
        if not drums:
            differences.append(
                f"MuseScore reported no drumset for instrument id {musescore_id!r}"
            )
        elif match is None:
            available = sorted(item["midi_note"] for item in drums)
            differences.append(
                f"MIDI note {sound.midi_note} is not in MuseScore's drumset "
                f"for {musescore_id!r} (available: {available})"
            )
        else:
            # musescore_notehead is the verified field; the MusicXML
            # notehead is derived from it inside PercussionSound.
            for field, observed_key in (
                ("staff_line", "staff_line"),
                ("musescore_notehead", "notehead"),
                ("stem", "stem"),
            ):
                expected = getattr(sound, field)
                actual = match[observed_key]
                if expected != actual:
                    differences.append(f"{field}: catalog {expected!r} != MuseScore {actual!r}")
        if differences:
            mismatches += 1
        entries.append(
            {
                "sound_id": sound.id,
                "musescore_instrument_id": musescore_id,
                "catalog": {
                    "midi_note": sound.midi_note,
                    "staff_line": sound.staff_line,
                    "musescore_notehead": sound.musescore_notehead,
                    "musicxml_notehead": sound.notehead,
                    "stem": sound.stem,
                },
                "musescore": match,
                "differences": differences,
            }
        )

    # Sounds MuseScore knows about that the catalog does not expose. This is
    # reported, not failed: the catalog deliberately covers concert percussion
    # rather than every drumset entry MuseScore ships.
    uncovered: list[dict[str, Any]] = []
    for musescore_id, drums in sorted(observed.items()):
        covered = {
            item.midi_note
            for item in sounds_for_musescore_instrument(musescore_id)
        }
        for drum in drums:
            if drum["midi_note"] not in covered:
                uncovered.append({"musescore_instrument_id": musescore_id, **drum})

    return {
        "sounds_checked": len(entries),
        "mismatches": mismatches,
        "entries": entries,
        "musescore_sounds_not_in_catalog": uncovered,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--musescore", default=None)
    parser.add_argument("--json", default=None)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument(
        "--report", action="store_true", help="print MuseScore's drumsets verbatim"
    )
    args = parser.parse_args()

    musescore = find_musescore(args.musescore)
    profiles = percussion_profiles()
    if not profiles:
        raise SystemExit("The catalog contains no percussion instruments.")

    with tempfile.TemporaryDirectory(prefix="drumsets-") as directory:
        work = Path(directory)
        source = work / "percussion.musicxml"
        target = work / "percussion.mscx"
        source.write_text(build_score(profiles), encoding="utf-8")
        environment = dict(os.environ)
        environment.setdefault("QT_QPA_PLATFORM", "offscreen")
        completed = subprocess.run(
            [musescore, "-o", str(target), str(source)],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=args.timeout,
            env=environment,
            check=False,
        )
        if not target.exists():
            raise SystemExit(
                f"MuseScore did not convert the probe score: rc={completed.returncode}\n"
                f"{completed.stderr[-2000:]}"
            )
        observed = read_drumsets(target)

    result = compare(observed)
    result["musescore_executable"] = musescore
    result["instruments_probed"] = [profile.musescore_instrument_id for profile in profiles]
    result["drumsets_observed"] = observed if args.report else {
        key: len(value) for key, value in sorted(observed.items())
    }

    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2), encoding="utf-8")

    for entry in result["entries"]:
        if entry["differences"]:
            print(f"MISMATCH {entry['sound_id']}")
            for difference in entry["differences"]:
                print(f"    {difference}")
    print(
        f"checked {result['sounds_checked']} sounds, "
        f"{result['mismatches']} mismatch(es), "
        f"{len(result['musescore_sounds_not_in_catalog'])} MuseScore sound(s) "
        "not exposed by the catalog"
    )
    if args.report:
        for musescore_id, drums in sorted(observed.items()):
            print(f"\n{musescore_id}:")
            for drum in drums:
                print(
                    f"    midi={drum['midi_note']:3} line={drum['staff_line']:3} "
                    f"head={drum['notehead']:12} stem={drum['stem']:5} {drum['name']}"
                )
    return 1 if result["mismatches"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

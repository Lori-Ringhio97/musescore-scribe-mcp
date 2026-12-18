#!/usr/bin/env python3
"""Verify the built-in instrument catalog against an installed MuseScore build.

The script writes one MusicXML document containing a part for every catalog
profile, converts it with the MuseScore command line, and reads back the
``<Instrument>`` blocks MuseScore produced. MuseScore resolves the MusicXML
``instrument-sound`` value plus the written transposition to one of its own
instrument definitions, so the converted file is an authoritative record of

* the MuseScore instrument id MuseScore itself selects,
* MuseScore's canonical ``instrumentId`` (MusicXML sound) string,
* MuseScore's professional (``minPitchP``/``maxPitchP``) and amateur
  (``minPitchA``/``maxPitchA``) ranges,
* MuseScore's written transposition,
* the staff count and clefs MuseScore assigns.

Run it with ``--json report.json`` to store a machine-readable comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.instruments import INSTRUMENT_CATALOG  # noqa: E402
from src.musescore_versions import launcher  # noqa: E402


def find_musescore(explicit: str | None) -> str:
    candidates = [explicit] if explicit else []
    candidates += [
        os.environ.get("MUSESCORE_EXECUTABLE"),
        "mscore4portable",
        "musescore4portable",
        "mscore",
        "musescore4",
        "musescore",
        "MuseScore4",
        "/usr/local/bin/mscore4portable",
        "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
        r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if path.is_file():
            return launcher(str(path))
        located = shutil.which(candidate)
        if located:
            return launcher(located)
    raise SystemExit("MuseScore executable not found; pass --musescore /path/to/mscore")


def probe_document(*, declare_transposition: bool = True) -> tuple[str, list[str]]:
    root = ET.Element("score-partwise", {"version": "4.0"})
    part_list = ET.SubElement(root, "part-list")
    order: list[str] = []
    for profile in INSTRUMENT_CATALOG:
        part_id = f"P{len(order) + 1}"
        order.append(profile.id)
        score_part = ET.SubElement(part_list, "score-part", {"id": part_id})
        ET.SubElement(score_part, "part-name").text = profile.name
        instrument = ET.SubElement(score_part, "score-instrument", {"id": f"{part_id}-I1"})
        ET.SubElement(instrument, "instrument-name").text = profile.name
        if profile.instrument_sound:
            ET.SubElement(instrument, "instrument-sound").text = profile.instrument_sound
        midi = ET.SubElement(score_part, "midi-instrument", {"id": f"{part_id}-I1"})
        ET.SubElement(midi, "midi-channel").text = str(profile.midi_channel or 1)
        if profile.midi_program:
            ET.SubElement(midi, "midi-program").text = str(profile.midi_program)
        if profile.percussion:
            ET.SubElement(midi, "midi-unpitched").text = "39"

    for index, profile in enumerate(INSTRUMENT_CATALOG, start=1):
        part = ET.SubElement(root, "part", {"id": f"P{index}"})
        measure = ET.SubElement(part, "measure", {"number": "1"})
        attributes = ET.SubElement(measure, "attributes")
        ET.SubElement(attributes, "divisions").text = "480"
        key = ET.SubElement(attributes, "key")
        ET.SubElement(key, "fifths").text = "0"
        time = ET.SubElement(attributes, "time")
        ET.SubElement(time, "beats").text = "4"
        ET.SubElement(time, "beat-type").text = "4"
        if profile.staves > 1:
            ET.SubElement(attributes, "staves").text = str(profile.staves)
        for clef in profile.clefs:
            clef_el = ET.SubElement(
                attributes,
                "clef",
                {"number": str(clef.staff)} if profile.staves > 1 else {},
            )
            ET.SubElement(clef_el, "sign").text = clef.sign
            if clef.line is not None:
                ET.SubElement(clef_el, "line").text = str(clef.line)
            if clef.octave_change:
                ET.SubElement(clef_el, "clef-octave-change").text = str(clef.octave_change)
        transpose = profile.transpose
        if declare_transposition and (
            transpose.diatonic or transpose.chromatic or transpose.octave_change
        ):
            transpose_el = ET.SubElement(attributes, "transpose")
            ET.SubElement(transpose_el, "diatonic").text = str(transpose.diatonic)
            ET.SubElement(transpose_el, "chromatic").text = str(transpose.chromatic)
            if transpose.octave_change:
                ET.SubElement(transpose_el, "octave-change").text = str(transpose.octave_change)
        for staff in range(1, profile.staves + 1):
            if staff > 1:
                backup = ET.SubElement(measure, "backup")
                ET.SubElement(backup, "duration").text = "1920"
            note = ET.SubElement(measure, "note")
            ET.SubElement(note, "rest", {"measure": "yes"})
            ET.SubElement(note, "duration").text = "1920"
            ET.SubElement(note, "voice").text = "1"
            ET.SubElement(note, "type").text = "whole"
            ET.SubElement(note, "staff").text = str(staff)

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    header = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n'
    )
    return header + body + "\n", order


def _int_text(parent: ET.Element, tag: str) -> int | None:
    node = parent.find(tag)
    if node is None or not (node.text or "").strip():
        return None
    try:
        return int(node.text.strip())
    except ValueError:
        return None


def parse_mscx(path: Path) -> dict[str, dict[str, object]]:
    tree = ET.parse(path)
    root = tree.getroot()
    score = root.find("Score") if root.tag == "museScore" else root
    if score is None:
        score = root
    results: dict[str, dict[str, object]] = {}
    for index, part in enumerate(score.findall("Part"), start=1):
        instrument = part.find("Instrument")
        if instrument is None:
            continue
        part_key = f"P{index}"
        staves = part.findall("Staff")
        clefs: list[str] = []
        for staff in staves:
            clef = staff.find("defaultClef")
            clefs.append((clef.text or "").strip() if clef is not None else "G")
        results[part_key] = {
                "musescore_instrument_id": instrument.get("id"),
                "instrument_sound": (
                    instrument.findtext("instrumentId") or ""
                ).strip() or None,
                "long_name": (instrument.findtext("longName") or "").strip() or None,
                "short_name": (instrument.findtext("shortName") or "").strip() or None,
                "transpose_diatonic": _int_text(instrument, "transposeDiatonic") or 0,
                "transpose_chromatic": _int_text(instrument, "transposeChromatic") or 0,
                "min_pitch_professional": _int_text(instrument, "minPitchP"),
                "max_pitch_professional": _int_text(instrument, "maxPitchP"),
                "min_pitch_amateur": _int_text(instrument, "minPitchA"),
                "max_pitch_amateur": _int_text(instrument, "maxPitchA"),
                "staves": len(staves) or 1,
                "clefs": clefs,
                "use_drumset": instrument.find("Drum") is not None,
        }
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--musescore", default=None)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--musescore-defaults", action="store_true", help="omit <transpose> so MuseScore reports its own instrument defaults")
    args = parser.parse_args()

    executable = find_musescore(args.musescore)
    xml_text, order = probe_document(declare_transposition=not args.musescore_defaults)
    with tempfile.TemporaryDirectory(prefix="musescore-instrument-probe-") as directory:
        work = Path(directory)
        source = work / "probe.musicxml"
        source.write_text(xml_text, encoding="utf-8")
        target = work / "probe.mscx"
        env = dict(os.environ)
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        completed = subprocess.run(
            [executable, "-o", str(target), str(source)],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=args.timeout,
            env=env,
            check=False,
        )
        if not target.exists():
            print(completed.stdout[-4000:], file=sys.stderr)
            print(completed.stderr[-4000:], file=sys.stderr)
            raise SystemExit("MuseScore did not convert the probe document")
        observed = parse_mscx(target)

    version = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    ).stdout.strip().splitlines()
    musescore_version = version[-1] if version else "unknown"

    if len(observed) != len(INSTRUMENT_CATALOG):
        raise SystemExit(
            f"MuseScore produced {len(observed)} parts for "
            f"{len(INSTRUMENT_CATALOG)} catalog profiles; positional comparison "
            "would be unreliable"
        )

    report: list[dict[str, object]] = []
    mismatches = 0
    missing: list[str] = []
    for index, profile in enumerate(INSTRUMENT_CATALOG, start=1):
        actual = observed.get(f"P{index}")
        if actual is None:
            missing.append(profile.id)
            continue
        expected_id = profile.musescore_import_id or profile.musescore_instrument_id
        actual_id = actual["musescore_instrument_id"]
        differences: list[str] = []
        if expected_id != actual_id:
            differences.append("musescore_instrument_id")
        if profile.transpose.total_chromatic() != actual["transpose_chromatic"]:
            differences.append("transpose_chromatic")
        if profile.transpose.total_diatonic() != actual["transpose_diatonic"]:
            differences.append("transpose_diatonic")
        if profile.staves != actual["staves"]:
            differences.append("staves")
        if differences:
            mismatches += 1
        report.append(
            {
                "catalog_id": profile.id,
                "expected": {
                    "musescore_instrument_id": expected_id,
                    "musescore_native_id": profile.musescore_instrument_id,
                    "instrument_sound": profile.instrument_sound,
                    "transpose_diatonic": profile.transpose.total_diatonic(),
                    "transpose_chromatic": profile.transpose.total_chromatic(),
                    "staves": profile.staves,
                },
                "musescore": actual,
                "differences": differences,
            }
        )

    payload = {
        "musescore_version": musescore_version,
        "musescore_executable": executable,
        "catalog_size": len(INSTRUMENT_CATALOG),
        "observed": len(observed),
        "missing_parts": missing,
        "mismatches": mismatches,
        "entries": report,
    }
    if args.json:
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if mismatches == 0 and not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())

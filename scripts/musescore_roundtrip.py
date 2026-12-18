#!/usr/bin/env python3
"""Round-trip generic fixtures through a real MuseScore installation.

Pipeline, for each fixture:

    canonical ScoreSpec
      -> MusicXML
      -> MuseScore import + MSCZ save        (one MuseScore process)
      -> MuseScore MSCZ reopen + MusicXML export  (a second MuseScore process)
      -> canonical import
      -> musical-invariant comparison

Using two separate MuseScore processes is what makes step three a genuine
"close and reopen": the second process reads only the saved MSCZ file.

The report is written as JSON and printed. A non-zero exit status means at least
one fixture lost something the comparison considers musically significant.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.musescore_versions import launcher  # noqa: E402
from src.score.fixtures import FIXTURES  # noqa: E402
from src.score.musicxml import write_musicxml  # noqa: E402
from src.score.musicxml_import import load_musicxml  # noqa: E402
from src.score.normalize import normalize_score  # noqa: E402
from src.score.roundtrip import (  # noqa: E402
    compare_invariants,
    musical_invariants,
    sounding_pitch_census,
)
from src.score.validator import validate_score  # noqa: E402


def find_musescore(explicit: str | None) -> str:
    candidates = [explicit, os.environ.get("MUSESCORE_EXECUTABLE")]
    candidates += [
        "mscore4portable",
        "musescore4portable",
        "mscore",
        "musescore4",
        "musescore",
        "MuseScore4",
        "/usr/local/bin/mscore4portable",
        "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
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


def convert(executable: str, source: Path, target: Path, *, timeout: float) -> dict[str, Any]:
    """Run one MuseScore conversion in its own process."""
    environment = dict(os.environ)
    environment.setdefault("QT_QPA_PLATFORM", "offscreen")
    started = time.monotonic()
    completed = subprocess.run(
        [executable, "-o", str(target), str(source)],
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
        env=environment,
        check=False,
    )
    elapsed = time.monotonic() - started
    return {
        "command": [executable, "-o", str(target), str(source)],
        "returncode": completed.returncode,
        "seconds": round(elapsed, 2),
        "exists": target.exists(),
        "bytes": target.stat().st_size if target.exists() else 0,
        "stderr_tail": completed.stderr[-2000:],
    }


#: Differences a real MuseScore round trip is expected to produce. Each entry
#: names the invariant path suffix it applies to and why MuseScore causes it.
#: They are reported separately from unexplained differences so nothing is
#: hidden, and they are the documented limits of MSCZ round-trip fidelity.
KNOWN_MUSESCORE_NORMALIZATIONS: tuple[tuple[str, str], ...] = (
    (
        ".instrument_changes[count]",
        "MuseScore's MusicXML export writes a mid-score instrument change as "
        "staff text only, without the <sound><instrument> reference, so the "
        "change is visible but no longer machine-readable after a round trip.",
    ),
    (
        ".directions[count]",
        "The staff text MuseScore writes in place of an instrument change is "
        "re-imported as an ordinary words direction.",
    ),
    (
        ".percussion_note",
        "A single-instrument percussion part carries one drum in MuseScore's "
        "drumset, so an alternative stroke on the same instrument (a snare rim "
        "shot, a low wood block) is normalized to that drum.",
    ),
    (
        ".display",
        "MuseScore positions an unpitched note from its own drumset rather than "
        "from the MusicXML display step, so a non-default staff line for an "
        "alternative stroke is normalized.",
    ),
)


def classify(differences: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split differences into unexplained ones and documented normalizations."""
    unexplained: list[dict[str, Any]] = []
    normalized: list[dict[str, Any]] = []
    for item in differences:
        path = str(item["path"])
        reason = next(
            (why for suffix, why in KNOWN_MUSESCORE_NORMALIZATIONS if path.endswith(suffix)),
            None,
        )
        if reason is None:
            unexplained.append(item)
        else:
            normalized.append({**item, "reason": reason})
    return unexplained, normalized


def run_fixture(
    name: str, executable: str, work: Path, *, timeout: float
) -> dict[str, Any]:
    score = FIXTURES[name]()
    validation = validate_score(score, strict_rhythm=True)
    source_xml = work / f"{name}-source.musicxml"
    mscz = work / f"{name}.mscz"
    exported_xml = work / f"{name}-exported.musicxml"

    write_musicxml(score, source_xml)
    to_mscz = convert(executable, source_xml, mscz, timeout=timeout)
    if not to_mscz["exists"]:
        return {
            "fixture": name,
            "stage": "musicxml-to-mscz",
            "ok": False,
            "validation_valid": validation.valid,
            "musescore": {"to_mscz": to_mscz},
        }
    from_mscz = convert(executable, mscz, exported_xml, timeout=timeout)
    if not from_mscz["exists"]:
        return {
            "fixture": name,
            "stage": "mscz-to-musicxml",
            "ok": False,
            "validation_valid": validation.valid,
            "musescore": {"to_mscz": to_mscz, "from_mscz": from_mscz},
        }

    result = normalize_score(load_musicxml(exported_xml, document_id=f"{name}-roundtrip"))
    differences = compare_invariants(musical_invariants(score), musical_invariants(result))
    unexplained, normalized = classify(differences)
    source_census = sounding_pitch_census(score)
    result_census = sounding_pitch_census(result)
    return {
        "fixture": name,
        "stage": "complete",
        "ok": not unexplained and source_census == result_census,
        "validation_valid": validation.valid,
        "source": {
            "parts": len(score.parts),
            "staves": sum(part.staves for part in score.parts),
            "measures": len(score.measure_grid()),
            "sounding_pitches": len(source_census),
        },
        "result": {
            "parts": len(result.parts),
            "staves": sum(part.staves for part in result.parts),
            "measures": len(result.measure_grid()),
            "sounding_pitches": len(result_census),
        },
        "sounding_pitches_identical": source_census == result_census,
        "difference_count": len(differences),
        "unexplained_count": len(unexplained),
        "unexplained": unexplained[:60],
        "normalized_count": len(normalized),
        "normalized": normalized[:60],
        "musescore": {"to_mscz": to_mscz, "from_mscz": from_mscz},
        "artifacts": {
            "source_musicxml": str(source_xml),
            "mscz": str(mscz),
            "exported_musicxml": str(exported_xml),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--musescore", default=None)
    parser.add_argument("--fixture", action="append", choices=sorted(FIXTURES))
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument(
        "--keep",
        type=Path,
        default=None,
        help="directory to keep the intermediate artifacts in",
    )
    args = parser.parse_args()

    executable = find_musescore(args.musescore)
    version = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    ).stdout.strip().splitlines()
    selected = args.fixture or sorted(FIXTURES)

    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=True)
        work = args.keep
        results = [run_fixture(name, executable, work, timeout=args.timeout) for name in selected]
    else:
        with tempfile.TemporaryDirectory(prefix="musescore-roundtrip-") as directory:
            work = Path(directory)
            results = [
                run_fixture(name, executable, work, timeout=args.timeout) for name in selected
            ]

    payload = {
        "musescore_executable": executable,
        "musescore_version": version[-1] if version else "unknown",
        "fixtures": results,
        "passed": sum(1 for item in results if item["ok"]),
        "failed": sum(1 for item in results if not item["ok"]),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.json:
        args.json.write_text(text, encoding="utf-8")
    print(text)
    return 0 if payload["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

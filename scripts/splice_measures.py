#!/usr/bin/env python3
"""Put a range of newly built bars into a MuseScore file, keeping the rest of it.

Once a reader has corrected a score by hand, the generated file is no longer the
master and rebuilding it throws their work away. But the *unread* end of the
score still has to be corrected, and correcting it means rebuilding it. Both are
true at once, and this is what resolves them: the bars you have rebuilt are
taken out of the new file and put into the corrected one, and every bar outside
the range is left exactly as it was, byte for byte.

Going the other way round - exporting the corrected file to MusicXML, editing
that, and converting back - does not work, and the reason is worth knowing: a
MuseScore file carries its own style sheet, and MusicXML does not. The round
trip comes back with the same notes engraved to different measurements, and the
page breaks land somewhere else. Splicing the file itself keeps the style, the
breaks and the spacing untouched.

What it checks before writing:

* the two files have the same staves, in the same order, with the same number of
  bars - anything else means they are not the same score;
* no slur, tie or hairpin crosses either edge of the range *differently* in the
  two files. A spanner is stored as a mark on each end plus a distance, so
  replacing one end of one and not the other leaves the survivor pointing at
  nothing. A crossing that both files agree about is safe and common - a phrase
  tied over the bar line where the reading stops - and refusing those refuses
  most real ranges, so what is compared is the end that is being replaced: the
  half inside the range, in the file it is coming from and the file it is going
  into. Same spanner, same reach, no problem.

What it carries over from the bars it replaces: anything that belongs to the
page rather than to the music - a layout break, a spacer, a stretch - because
those were set on the corrected file and are not in the newly built one.

Usage:

    python scripts/splice_measures.py corrected.mscz rebuilt.mscz 69 108 out.mscz
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.score.splice import (  # noqa: E402  (the plugin, from the repository)
    SpliceError,
    crossings,
    measure_spans,
    page_elements,
    splice,
    staff_blocks,
)

__all__ = ["crossings", "measure_spans", "page_elements", "staff_blocks"]


def inner_name(archive: Path) -> str:
    with zipfile.ZipFile(archive) as bundle:
        names = [name for name in bundle.namelist() if name.endswith(".mscx")]
    if len(names) != 1:
        raise SystemExit(f"{archive} holds {len(names)} .mscx files; expected one")
    return names[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("into", type=Path, help="the corrected .mscz to write into")
    parser.add_argument("source", type=Path, help="the rebuilt .mscz to take bars from")
    parser.add_argument("first", type=int)
    parser.add_argument("last", type=int)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.out.resolve() in (args.into.resolve(), args.source.resolve()):
        # Opening the output for writing empties it, and it is also being read:
        # the corrected score would be lost.
        raise SystemExit(f"{args.out} is one of the scores being read; write the "
                         "spliced score to another file")

    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        target_name = inner_name(args.into)
        with zipfile.ZipFile(args.into) as bundle:
            bundle.extract(target_name, work / "into")
        with zipfile.ZipFile(args.source) as bundle:
            bundle.extract(inner_name(args.source), work / "source")
        spliced = work / "spliced.mscx"
        try:
            spliced.write_text(splice(
                (work / "into" / target_name).read_text(encoding="utf-8"),
                (work / "source" / inner_name(args.source)).read_text(encoding="utf-8"),
                set(range(args.first, args.last + 1))), encoding="utf-8")
        except SpliceError as error:
            raise SystemExit(str(error)) from None
        # Written beside the output and moved into place in one step, so a
        # failure part-way leaves whatever file was there before.
        args.out.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=f".{args.out.stem}.", suffix=".mscz",
                                        dir=args.out.parent)
        os.close(handle)
        staging = Path(name)
        try:
            with zipfile.ZipFile(args.into) as bundle, \
                    zipfile.ZipFile(staging, "w", zipfile.ZIP_DEFLATED) as written:
                for item in bundle.infolist():
                    data = (spliced.read_bytes() if item.filename == target_name
                            else bundle.read(item.filename))
                    written.writestr(item, data)
            os.replace(staging, args.out)
        finally:
            staging.unlink(missing_ok=True)
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes): "
          f"bars {args.first}-{args.last} from {args.source.name}, "
          f"everything else from {args.into.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Find the bars a page has notes in and the score has as rests.

This is the check that catches the error nothing else does: a staff that plays
and was entered as silent. Every other check a score can make is internal - a
bar that does not add up, a tie with one end, a voice with a gap - and a
whole-bar rest is none of those. It adds up perfectly, it validates, it renders
cleanly, and it is wrong. A whole percussion part read as empty stays empty
through every other check.

The comparison is one-directional and *advisory*. It reports where the page has
ink that the score has nothing for, which is the useful direction; it does not
report the reverse, because a note the score has and the page's ink does not
account for is usually the notehead finder missing one rather than an invention.
Expect false alarms and read the list rather than trusting it. Three kinds of
ink are not notes and are reported as if they were, and knowing them is most of
the triage:

* **a whole-bar rest**, which is a black rectangle sitting on a step;
* **a dashed tempo line and the words above the staff** - "accel. - - - -" is
  horizontal ink at notehead height, and a word's letters land on steps;
* **the neighbouring staff's notes.** The window a staff is read in has to
  reach past it, because a note on the third ledger line is still this staff's
  - and that reach lands where the next staff prints its own. The part's own
  written compass, taken from the score, is passed to the reader to cut this
  out; without it a piccolo comes back playing A2, which is the flute below it.
  It cannot separate two parts of the same family, though: a second bassoon
  can come back playing the first bassoon's notes, and no range test can tell
  those apart.

Two onsets in a bar is the threshold; one is noise.

What has to be supplied is what only the reader knows: which bars each page
holds, and which staff is which part. Neither is derivable - a page that omits
an instrument's staff prints one staff fewer and every staff below it shifts up,
which is why ``--omit`` exists and why the staff count is checked before
anything is read.

Usage:

    python scripts/verify_score_against_pages.py score.musicxml score.pdf \\
        --page 3=1-5 --page 4=6-12 --page 5=12-19
    python scripts/verify_score_against_pages.py score.musicxml score.pdf \\
        --page 7=28-36 --omit 7=vlsolo
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.omr.reader import PageReader

# MusicXML clef signs to the names the reader takes.
CLEFS = {
    ("G", 2): "treble", ("F", 4): "bass", ("C", 3): "alto", ("C", 4): "tenor",
    ("G", 1): "french", ("F", 3): "baritone", ("C", 1): "soprano",
    ("C", 2): "mezzo-soprano", ("percussion", 0): "treble",
}


STEPS = "CDEFGAB"


def _absolute(step: str, octave: int) -> int:
    return octave * 7 + STEPS.index(step)


def _name(absolute: int) -> str:
    octave, index = divmod(absolute, 7)
    return f"{STEPS[index].lower()}{octave}"


def score_parts(path: Path) -> tuple[list[tuple[str, str, tuple[str, str] | None]],
                                     dict[tuple[str, int], bool]]:
    """Each part in score order with its clef and compass, and who plays where.

    The compass is the part's *own* written range, taken from the notes it
    actually holds and widened by a third at either end. It is what stops a
    neighbouring staff's ink from being reported as this part's: the window a
    staff is read in has to reach well past it, because a note on the third
    ledger line is still this staff's note - and that reach lands where the next
    staff prints its own. Without it a piccolo comes back playing A2, which is
    the flute below it, and the list fills with noise.

    Taking the range from the score rather than from an instrument catalog means
    it fits the part as written, transposition and all, and needs no table.

    ``plays[(part_id, bar)]`` is True when that part's measure holds a note or
    an unpitched note - anything that is not a rest.
    """
    tree = ET.fromstring(path.read_text(encoding="utf-8"))
    order: list[tuple[str, str, tuple[str, str] | None]] = []
    plays: dict[tuple[str, int], bool] = {}
    for part in tree.findall("part"):
        part_id = part.get("id") or "?"
        clef = "treble"
        for measure in part.findall("measure"):
            sign = measure.find("attributes/clef/sign")
            line = measure.find("attributes/clef/line")
            if sign is not None:
                key = (sign.text or "G", int(line.text or "0") if line is not None else 0)
                clef = CLEFS.get(key, clef)
                break
        written: list[int] = []
        for measure in part.findall("measure"):
            number = int(measure.get("number") or 0)
            sounds = False
            for note in measure.findall("note"):
                if note.find("rest") is None:
                    sounds = True
                step = note.findtext("pitch/step")
                octave = note.findtext("pitch/octave")
                if step and octave:
                    written.append(_absolute(step, int(octave)))
            plays[(part_id, number)] = sounds
        compass = ((_name(min(written) - 2), _name(max(written) + 2))
                   if written else None)
        order.append((part_id, clef, compass))
    return order, plays


def parse_pages(values: list[str]) -> dict[int, list[int]]:
    pages: dict[int, list[int]] = {}
    for value in values:
        page_text, _, bars_text = value.partition("=")
        first_text, _, last_text = bars_text.partition("-")
        first = int(first_text)
        last = int(last_text) if last_text else first
        pages[int(page_text)] = list(range(first, last + 1))
    return pages


def parse_omits(values: list[str]) -> dict[int, set[str]]:
    omits: dict[int, set[str]] = {}
    for value in values:
        page_text, _, parts = value.partition("=")
        omits.setdefault(int(page_text), set()).update(
            item.strip() for item in parts.split(",") if item.strip())
    return omits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path, help="the MusicXML being checked")
    parser.add_argument("pages_pdf", type=Path, help="the scan it was read from")
    parser.add_argument("--page", action="append", default=[], metavar="N=A-B",
                        help="page N holds bars A to B; repeat per page")
    parser.add_argument("--omit", action="append", default=[], metavar="N=id,id",
                        help="parts whose staff page N does not print")
    parser.add_argument("--least", type=int, default=2,
                        help="onsets in a bar before it is worth reporting")
    parser.add_argument("--signature-margin", type=float, default=0.03,
                        help="how much of the page width the clef, key and "
                             "time signature of the first bar take up; their "
                             "ink is read as notes without it")
    parser.add_argument("--probe-dpi", type=int, default=300)
    parser.add_argument("--read-dpi", type=int, default=900)
    args = parser.parse_args()

    pages = parse_pages(args.page)
    if not pages:
        raise SystemExit("give at least one --page N=A-B")
    omits = parse_omits(args.omit)

    order, plays = score_parts(args.score)
    print(f"{args.score.name}: {len(order)} parts; checking "
          f"{len(pages)} page(s) of {args.pages_pdf.name}")

    found = 0
    for page in sorted(pages):
        bars = pages[page]
        expected = [item for item in order
                    if item[0] not in omits.get(page, set())]
        reader = PageReader(args.pages_pdf, page, probe_dpi=args.probe_dpi,
                            read_dpi=args.read_dpi)
        if len(reader.staves) != len(expected):
            print(f"  page {page}: {len(reader.staves)} staves found, "
                  f"{len(expected)} parts expected - name the ones this page "
                  f"leaves out with --omit {page}=id,id, because a staff "
                  f"missing shifts every part below it")
            continue
        spans = reader.bar_spans(count=len(bars))
        if len(spans) != len(bars):
            print(f"  page {page}: bars cannot be placed - look at the page")
            continue
        # The first bar of a system carries the clef, the key signature and
        # sometimes the time signature, and that ink lands on steps and fills a
        # notehead-sized box - so the finder reports it as notes and every
        # resting part comes back flagged in the first bar of every page. The
        # margin is where the music actually starts.
        opening = spans[0][0] + args.signature_margin
        for index, (part, clef, compass) in enumerate(expected):
            onsets = reader.read(index, clef=clef, left=spans[0][0],
                                 right=spans[-1][1], compass=compass)
            for position, (bar, (left, right)) in enumerate(
                    zip(bars, spans, strict=True)):
                if plays.get((part, bar), False):
                    continue
                floor = max(left + 0.004, opening) if position == 0 else left + 0.004
                inside = [onset for onset in onsets
                          if floor <= onset.x <= right]
                if len(inside) < args.least:
                    continue
                found += 1
                where = " ".join(f"{onset.x:.3f}:{'/'.join(onset.pitches)}"
                                 for onset in inside[:6])
                print(f"  page {page} bar {bar:>4} {part:<8} "
                      f"{len(inside)} onsets: {where}")
        print(f"  page {page} read", flush=True)

    print(f"\n{found} bar(s) where the page has ink and the score has a rest")
    print("Advisory: a whole-bar rest is ink too. Look at each before entering "
          "anything, and remember the reverse is not reported.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

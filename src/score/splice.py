"""Putting newly built bars into a MuseScore file, keeping the rest of it.

Once a musician has corrected a score by hand, that file is the master, and
rebuilding it would throw their work away. But a bar of it still has to be
corrected, and the only way to build a bar right (its beams, its accidentals,
its spacing) is to let MuseScore build it. Both are true at once, and this is
what resolves them: the bars are built in a new file, taken out of it and put
into the corrected one. Every bar outside them, and every staff not named,
stays exactly as it was, byte for byte.

Going the other way round does not work: export the corrected file to MusicXML,
edit that, and convert it back. A MuseScore file carries its own style sheet,
and MusicXML does not. The round trip comes back with the same notes engraved
to different measurements, and the page breaks land somewhere else.

Before writing, the splice checks two things:

* **Same score.** The two files have the same staves with the same number of
  bars. Anything else means they are not the same score.
* **Spanners at the edges.** No slur, tie or hairpin crosses the edge of a
  replaced range *differently* in the two files. A spanner is stored as a mark
  on each end plus a distance. Replacing one end and not the other would leave
  the survivor pointing at nothing. A crossing both files agree about is safe,
  and common: a phrase tied over the bar line where the correction stops.

From the bars it replaces, the splice keeps what belongs to the page rather
than to the music: a layout break, a spacer, a stretch. Those were set on the
corrected file and are not in the new one.
"""

from __future__ import annotations

import re

#: Elements that describe the page, not the music. They live on the measure in
#: the file being written into, and survive the replacement.
PAGE_ELEMENTS = ("LayoutBreak", "vspacerUp", "vspacerDown", "stretch")

SPANNERS = re.compile(r'<Spanner type="(\w+)">(.*?)</Spanner>', re.S)
REACH = re.compile(r"<(next|prev)>(.*?)</\1>", re.S)
DISTANCE = re.compile(r"<(measures|fractions)>(-?[\d/]+)</\1>")


class SpliceError(ValueError):
    """The bars cannot be put in without breaking the file."""


def staff_blocks(text: str) -> list[tuple[int, int, int]]:
    """(staff id, start, end) for every ``<Staff id=...>`` block of the score."""
    heads = [(int(match.group(1)), match.start())
             for match in re.finditer(r'\n\s*<Staff id="(\d+)">\n', text)]
    if not heads:
        raise SpliceError("no <Staff id=...> blocks found; is this a MuseScore file?")
    end_of_score = text.index("</Score>")
    return [(staff_id, start,
             heads[index + 1][1] if index + 1 < len(heads) else end_of_score)
            for index, (staff_id, start) in enumerate(heads)]


def measure_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """(start, end) of every real bar's ``<Measure>`` inside one staff block.

    A file that shows multi-bar rests writes each collapsed rest as one more
    ``<Measure>``, holding ``<multiMeasureRest>``, after the first bar of its
    group. It stands for bars already counted, so it is not one: counted, every
    bar after it would be taken for the one before. It is a display cache that
    MuseScore lays out again, and it is left where it is.
    """
    segment = text[start:end]
    spans: list[tuple[int, int]] = []
    depth = 0
    opened = 0
    for match in re.finditer(r"<(/?)Measure(?:\s[^>]*)?(/?)>", segment):
        closing, self_closing = match.group(1), match.group(2)
        if closing:
            depth -= 1
            if depth == 0:
                spans.append((start + opened, start + match.end()))
        else:
            if depth == 0:
                opened = match.start()
            depth += 1
            if self_closing:
                depth -= 1
                if depth == 0:
                    spans.append((start + opened, start + match.end()))
    return [(first, last) for first, last in spans
            if "<multiMeasureRest>" not in text[first:last]]


def page_elements(measure: str) -> str:
    """The page-level elements of a measure, as text, in the order they appear."""
    found: list[tuple[int, str]] = []
    for tag in PAGE_ELEMENTS:
        for match in re.finditer(rf"<{tag}(?:\s[^>]*)?(/?)>", measure):
            if match.group(1) == "/":
                found.append((match.start(), measure[match.start():match.end()]))
                continue
            close = measure.find(f"</{tag}>", match.start())
            if close == -1:
                continue
            found.append((match.start(), measure[match.start():close + len(tag) + 3]))
    return "".join(text for _, text in sorted(found))


def crossings(text: str, spans: list[tuple[int, int]], first: int, last: int
              ) -> set[tuple]:
    """The ends *inside* the range of spanners that reach outside it.

    Only the inside ends, because they are the ones the splice replaces. Each
    is described by everything that has to survive: which bar, which kind of
    spanner, which way it reaches and how far. The description from the file
    being written into and the one from the file the bars come from can then
    simply be compared.
    """
    out: set[tuple] = set()
    for number, (start, end) in enumerate(spans, start=1):
        if not first <= number <= last:
            continue
        body = text[start:end]
        for spanner in SPANNERS.finditer(body):
            for which, location in REACH.findall(spanner.group(2)):
                far = dict(DISTANCE.findall(location))
                distance = int(far.get("measures", 0))
                if not first <= number + distance <= last:
                    # the place within the bar too: an end that moved to another
                    # beat no longer meets the one outside the range
                    out.add((number, spanner.group(1), which, distance,
                             far.get("fractions", "0")))
    return out


def ranges(bars: set[int]) -> list[tuple[int, int]]:
    """``{3, 4, 5, 9}`` as ``[(3, 5), (9, 9)]``."""
    out: list[tuple[int, int]] = []
    for bar in sorted(bars):
        if out and bar == out[-1][1] + 1:
            out[-1] = (out[-1][0], bar)
        else:
            out.append((bar, bar))
    return out


def splice(target_text: str, source_text: str, bars: set[int],
           staves: set[int] | None = None) -> str:
    """``target_text`` with ``bars`` of ``staves`` taken from ``source_text``.

    ``bars`` are positions from 1; ``staves`` are positions in score order from
    1, every staff when omitted. Both texts are a MuseScore ``.mscx``.
    """
    target_staves = staff_blocks(target_text)
    source_staves = staff_blocks(source_text)
    if len(target_staves) != len(source_staves):
        raise SpliceError(f"one file has {len(target_staves)} staves and the other "
                          f"{len(source_staves)}: they are not the same score")
    replacements: list[tuple[int, int, str]] = []
    problems: list[str] = []
    for position, ((target_id, ta, tb), (_source_id, sa, sb)) in enumerate(
            zip(target_staves, source_staves, strict=True), start=1):
        if staves is not None and position not in staves:
            continue
        target_bars = measure_spans(target_text, ta, tb)
        source_bars = measure_spans(source_text, sa, sb)
        if len(target_bars) != len(source_bars):
            raise SpliceError(f"staff {target_id} has {len(target_bars)} bars in one file "
                              f"and {len(source_bars)} in the other")
        for first, last in ranges(bars):
            if not 1 <= first <= last <= len(target_bars):
                raise SpliceError(f"bars {first}-{last} are outside 1-{len(target_bars)}")
            was = crossings(target_text, target_bars, first, last)
            now = crossings(source_text, source_bars, first, last)
            for crossing in sorted(was ^ now):
                number, kind, _which, distance, _beat = crossing
                side = ("only in the file being corrected"
                        if crossing in was else "only in the new bars")
                problems.append(f"staff {target_id}: a {kind} from bar {number} to bar "
                                f"{number + distance} is {side}")
            for number in range(first, last + 1):
                start, end = target_bars[number - 1]
                old = target_text[start:end]
                new = source_text[source_bars[number - 1][0]:source_bars[number - 1][1]]
                carried = page_elements(old)
                if carried:
                    head = re.match(r"<Measure(?:\s[^>]*)?>", new)
                    if head is None:
                        raise SpliceError(f"staff {target_id} bar {number}: "
                                          "the replacement is not a <Measure>")
                    new = new[:head.end()] + "\n        " + carried + new[head.end():]
                replacements.append((start, end, new))
    if problems:
        raise SpliceError("a slur, tie or hairpin crosses the edge of the bars, and "
                          "replacing them would leave one of its ends pointing at "
                          "nothing. Include the bar at its other end: "
                          + "; ".join(problems))
    text = target_text
    for start, end, new in sorted(replacements, reverse=True):
        text = text[:start] + new + text[end:]
    return text

"""A score made of what :mod:`.engraved` read: one part for each staff.

The staves may come from one PDF of the full score or from the PDFs of its
parts, or some from each. Part PDFs are the better source where both exist: a
part prints the notes its player reads, in its own key, with room around every
mark; the score then checks them (:func:`differences`).
"""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction

from ..instruments import PartTemplate, get_instrument_profile
from ..models import ScoreSpec
from ..models.score import (
    BarlineSpec,
    ClefSpec,
    DirectionSpec,
    EventSpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    LayoutSpec,
    MeasureSpec,
    PageMarginsSpec,
    PartSpec,
    RepeatSpec,
    StaffSpec,
    TimeSignatureSpec,
    UnpitchedSpec,
)
from ..score.initializer import build_initialized_score
from ..score.notation import voices
from .engraved import STEPS, Bar, Chord, Hairpin, Reading, clef_spec, notation, token

F = Fraction
SEMITONES = (0, 2, 4, 5, 7, 9, 11)


@dataclass
class StaffSource:
    """One staff that was read, and the instrument it is for.

    ``changes`` are the bars at which the player takes another instrument:
    bar number -> its catalog id. ``sound`` is the MIDI percussion note an
    unpitched staff plays, counted from 1, where its instrument has another.
    """

    bars: list[Bar]
    template: PartTemplate
    hairpins: list[Hairpin] = field(default_factory=list)
    changes: Mapping[int, str] = field(default_factory=dict)
    sound: int | None = None

    @classmethod
    def of(cls, reading: Reading, staff: int, template: PartTemplate,
           changes: Mapping[int, str] | None = None, sound: int | None = None) -> StaffSource:
        return cls(reading.staves[staff], template, reading.hairpins[staff], changes or {}, sound)

    @property
    def length(self) -> int:
        return sum(bar.many for bar in self.bars)


def _text(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def by_number(bars: Iterable[Bar]) -> dict[int, tuple[Bar, int]]:
    """Every bar by its number, those of a multi-bar rest one by one: (bar, which)."""
    out = {}
    for bar in bars:
        for k in range(bar.many):
            out[bar.number + k] = (bar, k)
    return out


def _silent(bar: Bar) -> bool:
    return bar.many > 1 or (len(bar.chords) == 1 and bar.chords[0].whole_bar)


def build_score(sources: list[StaffSource], *, title: str, composer: str | None = None,
                document_id: str | None = None, staff_height: float = 4.4) -> ScoreSpec:
    """The score of ``sources``, every one of which must have the same number of bars.

    ``staff_height`` is in millimetres, on A4: a score of fifteen staves needs
    small ones to stand on the page.
    """
    lengths = {source.length for source in sources}
    if len(lengths) != 1:
        raise ValueError("the staves have different numbers of bars: " + ", ".join(
            f"{s.template.name or s.template.instrument} {s.length}" for s in sources))
    first = sources[0].bars[0]
    score = build_initialized_score(
        title=title, composer=composer, measures=lengths.pop(),
        parts=[source.template for source in sources],
        time_signature=f"{first.length.numerator * (4 // first.length.denominator)}/4"
        if first.time_change is None else "/".join(map(str, first.time_change)),
        key_fifths=0, document_id=document_id)
    to_tenths = 40 / staff_height
    score.layout = LayoutSpec(millimeters=staff_height, page_height=297 * to_tenths,
                              page_width=210 * to_tenths, margins=PageMarginsSpec(
                                  **dict.fromkeys(("left", "right", "top", "bottom"),
                                                  12 * to_tenths)))
    shared = _shared_words(sources)
    for position, (source, part) in enumerate(zip(sources, score.parts, strict=True)):
        _fill(part, source, shared, top=position == 0)
    return score


def _shared_words(sources: list[StaffSource]) -> set[tuple[int, str, str]]:
    """The words every staff carries: the score's own, printed once over the top one."""
    count: Counter = Counter()
    for source in sources:
        count.update({(bar.number, kind, text) for bar in source.bars
                      for _at, kind, text, _where in bar.words})
    return {key for key, n in count.items() if n == len(sources) and len(sources) > 1}


def _fill(part: PartSpec, source: StaffSource, shared: set[tuple[int, str, str]], *,
          top: bool) -> None:
    unpitched = clef_spec(source.bars[0].clef)[0] == "percussion"
    part.default_key = KeySignatureSpec(fifths=source.bars[0].key)
    if source.bars[0].lines != 5:
        part.staff_details = [StaffSpec(number=1, lines=source.bars[0].lines,
                                        staff_type="percussion" if unpitched else "standard")]
    previous: Bar | None = None
    for number, (bar, which) in by_number(source.bars).items():
        measure = part.measures[number - 1]
        prefix = f"{part.id}-b{number}-"
        if number == 1:
            measure.key = None if unpitched else KeySignatureSpec(fifths=bar.key)
        if which == 0:
            _signatures(measure, bar, first=number == 1, unpitched=unpitched)
            if not unpitched and previous is not None and bar.clef_change is not None:
                sign, line, octave = clef_spec(bar.clef)
                measure.clefs = [ClefSpec(sign=sign, line=line,     # type: ignore[arg-type]
                                          octave_change=octave or None)]
        if _silent(bar):
            measure.events = voices({1: f"r:{_text(bar.length)}"}, prefix)
            if bar.many == 1 and bar.chords[0].fermata:
                measure.events[0].fermata = "normal"
        else:
            measure.events = _events(bar, prefix, unpitched, part, source.sound)
        if which == 0 and ((bar.left is not None and bar.left.forward)
                           or (previous is not None and previous.right is not None
                               and previous.right.forward)):
            measure.barlines.append(BarlineSpec(location="left", style="heavy-light",
                                                repeat=RepeatSpec(direction="forward")))
        if which == bar.many - 1:
            _right_line(measure, bar)
            previous = bar
        _directions(measure, bar, which, number, shared, top, prefix)
        if number in source.changes:
            measure.instrument_changes.append(_change(measure, source.changes[number], prefix))
    for count, pin in enumerate(source.hairpins):
        _hairpin(part, pin, f"{part.id}-h{count}-")


def _signatures(measure: MeasureSpec, bar: Bar, *, first: bool, unpitched: bool) -> None:
    if bar.time_change is not None and not first:
        measure.time = TimeSignatureSpec(beats=str(bar.time_change[0]),
                                         beat_type=bar.time_change[1])
    if bar.key_change is not None and not unpitched:
        measure.key = KeySignatureSpec(fifths=bar.key)


def _struck(chord: Chord, bar: Bar, sound: int | None) -> UnpitchedSpec:
    """A percussion note where the page draws it: on a staff of one line, on the line."""
    step = chord.steps[0]
    if bar.lines == 1:
        step -= 4                       # MusicXML counts such a line as the bottom one, E4
    return UnpitchedSpec(display_step=STEPS[step % 7], display_octave=step // 7,    # type: ignore[arg-type]
                         midi_unpitched=sound, notehead="x" if chord.cross else None)


def _events(bar: Bar, prefix: str, unpitched: bool, part: PartSpec,
            sound: int | None = None) -> list[EventSpec]:
    """The bar's events. A voice the engraver leaves out for a while - the lower
    voice that comes in half-way - keeps its place with rests nobody sees."""
    events: list[EventSpec] = []
    for voice in sorted(bar.voices):
        one = Bar(bar.number, bar.staff, bar.x0, bar.x1, bar.page, bar.system, bar.length,
                  bar.key, bar.clef)
        one.chords = bar.chords
        texts: list[str] = []
        drawn: list[Chord | None] = []
        at = F(0)

        for chord in bar.voices[voice]:
            if chord.grace is None and chord.onset > at:
                _hide(at, chord.onset, one, texts, drawn)
            one.voices = {1: [chord]}
            texts.append(notation(one, unpitched)[1])
            drawn.append(chord)
            if chord.grace is None:
                at = max(at, chord.onset + chord.lasting)
        if voice > 1 and at < bar.length:
            _hide(at, bar.length, one, texts, drawn)
        mine = voices({voice: " ".join(texts)}, prefix, key_fifths=0 if unpitched else bar.key)
        for event, drawn_chord in zip(mine, drawn, strict=True):
            if drawn_chord is None:
                event.print_object = False
                continue
            if drawn_chord.tremolo:
                event.tremolo = drawn_chord.tremolo
            if event.unpitched is not None:
                event.unpitched = _struck(drawn_chord, bar, sound or part.midi_unpitched)
        events += mine
    return events


def _hide(start: Fraction, stop: Fraction, bar: Bar, texts: list[str],
          drawn: list[Chord | None]) -> None:
    """The rests that fill a voice's gap, marked as drawn by nobody."""
    for rest in _rests(start, stop):
        texts.append(token(rest, bar))
        drawn.append(None)


def _right_line(measure: MeasureSpec, bar: Bar) -> None:
    line = bar.right
    if line is None:
        return
    if line.backward:
        measure.barlines.append(BarlineSpec(location="right", style="light-heavy",
                                            repeat=RepeatSpec(direction="backward")))
    elif line.heavy and not line.forward:
        measure.barlines.append(BarlineSpec(location="right", style="light-heavy"))
    elif line.strokes == 2 and not line.forward:
        measure.barlines.append(BarlineSpec(location="right", style="light-light"))


def _directions(measure: MeasureSpec, bar: Bar, which: int, number: int,
                shared: set[tuple[int, str, str]], top: bool, prefix: str) -> None:
    for n, (at, kind, text, where) in enumerate(bar.words):
        if which:
            break
        everyone = (number, kind, text) in shared
        if everyone and not top:
            continue
        measure.directions.append(DirectionSpec(
            id=f"{prefix}w{n}", kind=kind, value=text, offset=_text(at),  # type: ignore[arg-type]
            placement=where,                                              # type: ignore[arg-type]
            system="only-top" if everyone else None,
            enclosure="square" if kind == "rehearsal" else None))


def _change(measure: MeasureSpec, instrument: str, prefix: str) -> InstrumentChangeSpec:
    """The player takes another instrument; the words the page has for it are its text."""
    profile = get_instrument_profile(instrument)
    said = next((d for d in measure.directions if d.kind == "words" and F(d.offset) == 0), None)
    if said is not None:
        measure.directions.remove(said)
    return InstrumentChangeSpec(
        id=f"{prefix}to-{profile.id}", instrument_id=profile.id,
        instrument_name=said.value if said is not None else profile.name,
        instrument_sound=profile.instrument_sound, transpose=profile.transpose)


def _hairpin(part: PartSpec, pin: Hairpin, prefix: str) -> None:
    start = part.measures[pin.start[0] - 1]
    stop = part.measures[pin.stop[0] - 1]
    start.directions.append(DirectionSpec(
        id=f"{prefix}a", kind="wedge", value=pin.kind, offset=_text(pin.start[1]),
        placement="below" if pin.below else "above"))
    stop.directions.append(DirectionSpec(
        id=f"{prefix}z", kind="wedge", value="stop", offset=_text(pin.stop[1])))


# -- checking one reading against another ------------------------------------------------
def _sounding(step: int, alter: int) -> int:
    return 12 * (step // 7 + 1) + SEMITONES[step % 7] + alter


_FACTS = ("lasting", "grace", "pitches", "marks", "fermata", "tremolo", "ties out", "ties in",
          "slurs out", "slurs in", "dots")


def _facts(bar: Bar, shift: int, unpitched: bool) -> list[tuple]:
    if _silent(bar):
        return []

    def pitches(chord: Chord, steps: Iterable[int]) -> tuple:
        if unpitched:
            return tuple(s - 30 for s in steps)      # where on the staff it stands
        return tuple(sorted(_sounding(s, chord.alters[s]) + shift for s in steps))

    rows = []
    for chord in bar.chords:
        if chord.rest:
            continue
        rows.append((chord.onset, chord.lasting, chord.grace or "", pitches(chord, chord.steps),
                     tuple(sorted(set(chord.marks))), chord.fermata, chord.tremolo,
                     () if unpitched else pitches(chord, chord.ties_from),
                     () if unpitched else pitches(chord, chord.ties_to),
                     chord.slur_starts, chord.slur_stops, chord.dots))
    return sorted(rows, key=lambda row: (row[0], row[2] == "", str(row[3])))


def differences(one: list[Bar], other: list[Bar], *, shift: int = 0,
                shifts: Mapping[int, int] | None = None) -> list[str]:
    """Where two readings of one staff disagree, bar by bar: nothing, if both are right.

    ``shift`` is added, in semitones, to the pitches of ``other``: a part is
    written at its own pitch and a score may stand at concert pitch.
    ``shifts`` gives another one for single bars, where the player changes
    instrument.
    """
    unpitched = clef_spec(one[0].clef)[0] == "percussion"
    a, b = by_number(one), by_number(other)
    out = []
    if len(a) != len(b):
        out.append(f"{len(a)} bars against {len(b)}")
    for number in sorted(set(a) & set(b)):
        first, second = a[number][0], b[number][0]
        if first.length != second.length:
            out.append(f"bar {number}: {first.length} long against {second.length}")
        x = _facts(first, 0, unpitched)
        y = _facts(second, (shifts or {}).get(number, shift), unpitched)
        if len(x) != len(y):
            out.append(f"bar {number}: {len(x)} notes against {len(y)}")
            continue
        for p, q in zip(x, y, strict=True):
            if p[0] != q[0]:
                out.append(f"bar {number}: a note at {p[0]} against {q[0]}")
            out += [f"bar {number} at {p[0]}: {name} {u} against {v}"
                    for name, u, v in zip(_FACTS, p[1:], q[1:], strict=True) if u != v]
    return out


# -- dividing a staff, and leaving bars out ------------------------------------------------
def expanded(bars: Iterable[Bar]) -> list[Bar]:
    """The bars one by one, a multi-bar rest written out as that many bars of rest."""
    out = []
    for bar in bars:
        for k in range(bar.many):
            one = copy.deepcopy(bar)
            one.number, one.many = bar.number + k, 1
            if bar.many > 1:
                one.chords = [_rest(bar.length)]
                one.chords[0].whole_bar, one.chords[0].bar = True, one
                one.voices = {1: one.chords}
            if k:
                one.time_change = one.key_change = one.clef_change = one.left = None
                one.words = []
            if k < bar.many - 1:
                one.right = None
            out.append(one)
    return out


def _rest(length: Fraction, onset: Fraction = F(0)) -> Chord:
    return Chord(0.0, 0.0, [], length, rest=True, onset=onset)


def without_opening(source: StaffSource, count: int) -> StaffSource:
    """``source`` without its first ``count`` bars, which must be rests, numbered from 1 again."""
    bars = expanded(source.bars)
    if not all(_silent(bar) for bar in bars[:count]):
        raise ValueError(f"{source.template.name}: the first {count} bars are not all rests")
    kept = bars[count:]
    kept[0].time_change = kept[0].time_change or next(
        (b.time_change for b in reversed(bars[:count]) if b.time_change), None)
    for bar in kept:
        bar.number -= count
    pins = [Hairpin(p.kind, (p.start[0] - count, p.start[1]), (p.stop[0] - count, p.stop[1]),
                    p.below) for p in source.hairpins]
    return StaffSource(kept, source.template, pins,
                       {n - count: to for n, to in source.changes.items()}, source.sound)


def _only(chord: Chord, steps: set[int]) -> Chord:
    """``chord`` with ``steps`` alone of its notes."""
    out = copy.copy(chord)
    out.steps = [s for s in chord.steps if s in steps]
    out.marks = list(chord.marks)
    out.printed = {s: a for s, a in chord.printed.items() if s in steps}
    out.alters = {s: a for s, a in chord.alters.items() if s in steps}
    out.ties_from, out.ties_to = chord.ties_from & steps, chord.ties_to & steps
    out.fingers = {s: f for s, f in chord.fingers.items() if s in steps}
    return out


def _sounding_at(chords: Iterable[Chord]) -> list[tuple[Fraction, Fraction]]:
    return [(c.onset, c.onset + c.lasting) for c in chords if not c.rest and not c.grace]


def _one_voice(bar: Bar) -> list[Chord] | None:
    """A bar's two voices as one, if they never sound together: an engraver's way of
    writing a chord and the rest over it."""
    first, second = bar.voices.get(1, []), bar.voices.get(2, [])
    if not second:
        return list(first)
    if any(a < d and c < b for a, b in _sounding_at(first) for c, d in _sounding_at(second)):
        return None
    notes = sorted((c for c in [*first, *second] if not c.rest), key=lambda c: c.onset)
    out: list[Chord] = []
    at = F(0)
    for chord in notes:
        out += _rests(at, chord.onset)
        out.append(chord)
        at = max(at, chord.onset + chord.lasting)
    return out + _rests(at, bar.length)


def _rests(start: Fraction, stop: Fraction) -> list[Chord]:
    """The rests that fill a gap, each on a beat it may stand on."""
    out = []
    while start < stop:
        value = next(v for v in (F(1, 2), F(1, 4), F(1, 8), F(1, 16), F(1, 32))
                     if v <= stop - start and start % v == 0)
        out.append(_rest(value, start))
        start += value
    return out


def divided(bars: Iterable[Bar]) -> tuple[list[Bar], list[Bar]]:
    """One staff that two players share, as a staff for each.

    Of two notes the first player takes the upper and the second the lower; a
    single note is both players'. Where the staff has two voices at once each
    player takes one, and the second plays along with the first wherever the
    lower voice is left out. A third note stays with the first player, and has
    to be looked at.
    """
    upper, lower = [], []
    for bar in expanded(bars):
        one, two = copy.copy(bar), copy.copy(bar)
        single = _one_voice(bar)
        if single is not None:
            one.chords = [c if c.rest else _only(c, set(c.steps[1:] or c.steps))
                          for c in single]
            two.chords = [c if c.rest else _only(c, {c.steps[0]}) for c in single]
        else:
            second = bar.voices[2]
            start = second[0].onset
            one.chords = [_only(c, set(c.steps)) if not c.rest else c for c in bar.voices[1]]
            two.chords = [_only(c, set(c.steps)) if not c.rest else c for c in
                          [*(c for c in bar.voices[1] if c.onset < start), *second]]
            end = second[-1].onset + second[-1].lasting
            two.chords += _rests(end, bar.length)
        for player in (one, two):
            player.voices = {1: player.chords}
        upper.append(one)
        lower.append(two)
    return upper, lower


def bar_from_notation(texts: Mapping[int, str], like: Bar, *, unpitched: bool = False,
                      tremolo: Mapping[int, int] | None = None) -> Bar:
    """A bar written in the measure notation, as if the reader had found it on the page.

    For a bar the reader could not take whole - a symbol it missed, a tuplet
    whose number the print lost - where the person checking it writes it out.
    ``like`` gives the bar's place, length, key and clef; ``tremolo`` maps the
    index of an event (in the order written, voice by voice) to its strokes.
    """
    from ..score.notation import measure_events

    bar = copy.copy(like)
    bar.voices, bar.chords = {}, []
    count = 0
    for voice, text in sorted(texts.items()):
        events = measure_events(text, f"fix-{like.number}-{voice}-", voice=voice,
                                key_fifths=0 if unpitched else like.key)
        members = []
        for event in events:
            value = F(event.notated_duration or event.duration)
            value *= 2 - F(1, 2 ** event.dots)
            chord = Chord(float(count), float(count), [], value, rest=event.kind == "rest",
                          onset=F(event.offset), voice=voice)
            if event.kind == "unpitched" and event.unpitched is not None:
                # on a staff of one line every stroke is on the line
                step = 34 if like.lines == 1 else (STEPS.index(event.unpitched.display_step)
                                                   + 7 * event.unpitched.display_octave)
                chord.steps, chord.alters = [step], {step: 0}
            for pitch in event.pitches:
                step = STEPS.index(pitch.step) + 7 * pitch.octave
                chord.steps.append(step)
                chord.alters[step] = pitch.alter
                if "start" in pitch.ties or "start" in event.ties:
                    chord.ties_from.add(step)
                if "stop" in pitch.ties or "stop" in event.ties:
                    chord.ties_to.add(step)
                if pitch.fingering:
                    chord.fingers[step] = pitch.fingering
            chord.steps.sort()
            if event.accidental and chord.steps:
                chord.printed[chord.steps[0]] = chord.alters[chord.steps[0]]
            chord.dots = event.dots
            chord.marks = [_MARK_BACK.get(a, a) for a in [*event.articulations, *event.technical]]
            chord.fermata = event.fermata is not None
            chord.grace = None if event.grace is None else (
                "slashed" if event.grace in ("acciaccatura", "slashed") else "plain")
            if event.tuplet is not None:
                chord.tuplet = (event.tuplet.actual_notes, event.tuplet.normal_notes)
                chord.tuplet_start = any(m.type == "start" for m in event.tuplet_marks)
                chord.tuplet_stop = any(m.type == "stop" for m in event.tuplet_marks)
            chord.slur_starts = sum(1 for s in event.slurs if s.type == "start")
            chord.slur_stops = sum(1 for s in event.slurs if s.type == "stop")
            chord.tremolo = (tremolo or {}).get(count, 0)
            chord.bar = bar
            members.append(chord)
            count += 1
        bar.voices[voice] = members
        bar.chords += members
    return bar


#: The measure notation's names for marks, as the reader names them.
_MARK_BACK = {"strong-accent": "strong-accent", "detached-legato": "tenuto"}

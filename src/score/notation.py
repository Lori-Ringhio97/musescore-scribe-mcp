"""A compact text notation for entering a measure, note by note.

Transcribing a full score means typing tens of thousands of notes, so the
notation has to be short enough to write quickly and explicit enough to review
against the page it came from. This one was written for that job; what it is
for is the step between "the client can see what is printed" and "the server
has a canonical event list".

Every token carries its own duration as a fraction of a whole note, which is
what the score model stores, so nothing is inferred and a wrong duration cannot
hide behind a default. A bar that does not add up is visible in the text.

Token grammar
-------------

    PITCHES:DURATION[FLAGS]

``PITCHES``
    ``r``                 a rest
    ``d5``                D in octave 5
    ``d#5`` ``e_5``       sharp / flat  (``n`` forces a natural)
    ``d##5`` ``e__5``     double sharp / double flat
    ``c4,e4,g4``          a chord: one event, several pitches
    ``c4,e4~``            a chord that ties only its E, and moves the C
    ``c4+,e4``            the arrival of such a tie
    ``x``                 an unpitched percussion note
    ``x@tambourine.hit``  the same, naming its sound from the catalog

``DURATION``
    A fraction of a whole note: ``1/4``, ``1/8``, ``3/8`` (dotted quarter),
    ``1/1``, ``1/16``, ``3/16``, ``1/32``, ``1/64``. Dots are written into the
    fraction rather than as a separate flag, so the arithmetic is visible.

``FLAGS`` (any order)
    ``>``   accent                  ``^``   marcato
    ``!``   staccato                ``_``   tenuto
    ``~``   tie starts here         ``+``   tie ends here
    ``(``   slur starts here        ``)``   slur ends here
    ``F``   fermata                 ``T``   trill
    ``P``   tremolo (3 strokes)     ``H``   natural harmonic
    ``v``   up-bow                  ``b``   down-bow
    ``G``   grace note, slashed (acciaccatura)
    ``g``   grace note, unslashed (appoggiatura)
    ``%``   print the accidental even where the key makes it unnecessary
    ``u``/``d`` force stem up / down

Tuplets
-------

    ``{3:2 d5:1/8 e5:1/8 f5:1/8}``

means "three in the time of two": each token's ``DURATION`` is the *written*
value and the sounding duration is scaled by ``normal/actual``, which is what
the score model wants and what MusicXML writes as ``<time-modification>``.

``{3:2u ...}`` prints the number above the notes and ``{3:2d ...}`` below
them, where the page prints it. Without the letter the engraver chooses, and
it chooses the beam side: under a drum fill whose stems point down, when the
page has the 3 over the heads.

Grace notes take no time from the measure: they are emitted with a zero-length
offset step, exactly as the score model expects.

Ties on one note of a chord
---------------------------

``~`` and ``+`` as flags belong to the whole event, which is right for a single
note and wrong for the chord an engraver ties on one note only - the horn that
holds its C while the third steps up to a fourth. Written after a pitch inside
the chord instead, the tie belongs to that pitch:

    ``e4,c5~:3/8``  then  ``f4,c5+:1/8``

The C is tied across and the E is restruck, which is what the page shows.

Fingering
---------

A finger printed over a note is written after its pitch with ``^``: ``e5^1``,
``a3^0,e4^2:1/8`` for a chord, ``c5^(4)`` for one in brackets, ``d5^0^(4)``
for two at one note. Like a tie written inside a chord, it belongs to that
note alone.

Keys
----

``key_fifths`` is the part's *written* key signature. MusicXML pitch is
absolute - ``<step>F</step>`` with no ``<alter>`` is F natural however many
sharps the key has - so the key has to be applied when the pitch is read, or
every unmarked F in a sharp part comes out a semitone flat: a wrong note that
looks right on the page and is only audible.
"""

from __future__ import annotations

import re
from fractions import Fraction
from typing import Any, cast

from ..models import EventSpec, PitchSpec, dotted_multiplier, event_notated_fraction
from ..models.score import (
    EventKind,
    GraceKind,
    HarmonySpec,
    SpannerMark,
    Step,
    TieType,
    TupletSpec,
    UnpitchedSpec,
)

STEPS = "ABCDEFG"

FLAG_ARTICULATIONS = {
    ">": "accent",
    "^": "strong-accent",
    "!": "staccato",
    "_": "tenuto",
}

# Every flag the notation understands. A token carrying anything else is a
# typo, and a typo has to be an error: a dropped flag is a mark that was on the
# page and is not in the score, which is exactly the class of loss this notation
# was written to make visible.
KNOWN_FLAGS = frozenset(">^!_~+()FTPHvbGg%ud")

# The marks that belong in MusicXML's <technical>, which is where a bowing
# lives: an up-bow is not an articulation, and a reader looking for one in the
# articulations will not find it.
FLAG_TECHNICAL = {
    "v": "up-bow",
    "b": "down-bow",
    "H": "harmonic",
}

# The head a note is drawn with, when it is not the ordinary one: a harmonic is
# a diamond, a percussion technique an x or a circled x, a muffled note a
# slash. There are twenty of these in MusicXML and one flag letter each would
# be unreadable, so a head is named in full after "=" - "e5:1/32=diamond".
# These are MusicXML's names, which the model stores and the writer emits.
NOTEHEADS = frozenset({
    "normal", "x", "circle-x", "diamond", "triangle", "inverted triangle",
    "slash", "slashed", "back slashed", "cross", "square", "circled",
    "do", "re", "mi", "fa", "so", "la", "ti", "none",
})
# Two of MusicXML's names hold a space, and a token cannot: the notation
# writes them with a hyphen, both when it reads a head and when it writes one.
_HEAD_SPELLINGS = {"inverted-triangle": "inverted triangle",
                   "back-slashed": "back slashed"}
_HEAD_WRITTEN = {name: spelling for spelling, name in _HEAD_SPELLINGS.items()}
# A head is filled in by duration unless the file says otherwise, so a diamond
# on a demisemiquaver comes out solid where an engraved harmonic is hollow.
# "=open-diamond" says hollow, "=filled-diamond" says solid, "=diamond" leaves
# it to the reader.
_FILL = {"open-": False, "filled-": True}
#: A tuplet header's last letter: the number printed above or below the notes.
_PLACEMENTS = {"u": "above", "d": "below"}

_PITCH = re.compile(r"^([a-gA-G])(#{1,2}|_{1,2}|n)?(-?\d)([~+]*)((?:\^\(?[0-5]{1,3}\)?){0,3})$")
_TOKEN = re.compile(r"^(?P<pitches>[^:]+):(?P<dur>\d+/\d+|\d+)"
                    r"(?P<flags>[^=]*)(?:=(?P<notehead>[a-z -]+))?$")


#: A chord symbol, written where it starts: ``[Cm7]``, ``[Bb7/D]``, ``[F#m7b5]``.
#: Lead-sheet spelling - ``b`` and ``#`` - because that is how a symbol is
#: printed, unlike the ``_`` of a note's flat.
_CHORD = re.compile(r"^\[([A-G])(#|b)?([^/\]]*)(?:/([A-G])(#|b)?)?\]$")

#: The suffix a symbol is written with, and the MusicXML ``kind`` it means.
CHORD_KINDS: dict[str, str] = {
    "": "major", "maj": "major", "M": "major",
    "m": "minor", "-": "minor", "min": "minor",
    "7": "dominant",
    "maj7": "major-seventh", "M7": "major-seventh", "^7": "major-seventh",
    "m7": "minor-seventh", "-7": "minor-seventh", "min7": "minor-seventh",
    "m(maj7)": "major-minor", "mmaj7": "major-minor",
    "dim": "diminished", "o": "diminished",
    "dim7": "diminished-seventh", "o7": "diminished-seventh",
    "m7b5": "half-diminished", "ø": "half-diminished", "ø7": "half-diminished",
    "aug": "augmented", "+": "augmented", "7#5": "augmented-seventh",
    "6": "major-sixth", "m6": "minor-sixth",
    "9": "dominant-ninth", "maj9": "major-ninth", "m9": "minor-ninth",
    "11": "dominant-11th", "m11": "minor-11th", "13": "dominant-13th",
    "sus4": "suspended-fourth", "sus": "suspended-fourth", "sus2": "suspended-second",
    "5": "power",
}
#: The suffix each kind is written back with: the first spelling above.
CHORD_SUFFIX: dict[str, str] = {}
for _suffix, _kind in CHORD_KINDS.items():
    CHORD_SUFFIX.setdefault(_kind, _suffix)


class NotationError(ValueError):
    """Raised with the offending token, so a typo is easy to locate."""


# Alias: the same error under the name DslError.
DslError = NotationError


SHARP_ORDER = "FCGDAEB"
FLAT_ORDER = "BEADGCF"


def key_alter(step: str, key_fifths: int) -> int:
    """What the key signature does to this letter.

    MusicXML pitch is absolute: ``<step>F</step>`` with no ``<alter>`` is F
    natural however many sharps the key has. So the key has to be applied when
    the pitch is read, or every unmarked F in a sharp part comes out a semitone
    flat - a wrong note that looks right on the page and is only audible.
    """
    letter = step.upper()
    if key_fifths > 0 and letter in SHARP_ORDER[:key_fifths]:
        return 1
    if key_fifths < 0 and letter in FLAT_ORDER[:-key_fifths]:
        return -1
    return 0


_FLAT_SLIP = re.compile(r"^\s*([a-gA-G])(b{1,2}|-{1,2})(\d)")


def _flat_hint(text: str) -> str:
    """What to write instead, when a flat was written the way a lead sheet does."""
    slip = _FLAT_SLIP.match(text)
    if slip is None:
        return ""
    letter, sign, octave = slip.groups()
    return (f"; a flat is written with an underscore: "
            f"{letter.lower()}{'_' * len(sign)}{octave}")


def parse_pitch(text: str, key_fifths: int = 0) -> PitchSpec:
    """One pitch, with the tie that belongs to it alone if it carries one."""
    match = _PITCH.match(text.strip())
    if not match:
        raise DslError(f"cannot read pitch {text!r}" + (
            _flat_hint(text) or "; a pitch is a letter, an accidental (# ## _ __ n) "
                                "and an octave: c#5, e_4, bn3"))
    letter, accidental, octave, ties, finger = match.groups()
    if not -1 <= int(octave) <= 9:
        raise DslError(f"pitch {text!r} has octave {octave}, and octaves run from -1 "
                       f"to 9{_flat_hint(text)}")
    if accidental == "#":
        alter = 1
    elif accidental == "##":
        alter = 2
    elif accidental == "_":
        alter = -1
    elif accidental == "__":
        alter = -2
    elif accidental == "n":
        alter = 0
    else:
        # No accidental written: the key signature decides.
        alter = key_alter(letter, key_fifths)
    marks: list[TieType] = []
    if "+" in (ties or ""):
        marks.append("stop")
    if "~" in (ties or ""):
        marks.append("start")
    return PitchSpec(step=cast(Step, letter.upper()), alter=alter, octave=int(octave),
                     ties=marks, fingering=" ".join(finger.split("^")[1:]) or None)


def _undot(written: Fraction) -> tuple[Fraction, int]:
    """Split a written value into its note type and its dots.

    ``3/4`` is a dotted minim, not a note type of its own, and MusicXML wants the
    two parts separately. Writing dotted values as plain fractions keeps the
    arithmetic of a bar visible while entering it; this is where that notation is
    turned back into what the file format expects.
    """
    for dots in range(4):
        multiplier = Fraction(1)
        addition = Fraction(1, 2)
        for _ in range(dots):
            multiplier += addition
            addition /= 2
        base = written / multiplier
        if base.numerator == 1 and (base.denominator & (base.denominator - 1)) == 0:
            return base, dots
    raise DslError(f"duration {written} is not a note value with up to three dots")


def _duration(text: str) -> Fraction:
    value = Fraction(text)
    if value <= 0:
        raise DslError(f"duration must be positive, got {text!r}")
    return value


def _fraction_text(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


class Cursor:
    """Builds one voice of one measure, tracking the running offset."""

    def __init__(self, prefix: str, *, staff: int = 1, voice: int = 1,
                 key_fifths: int = 0) -> None:
        self.key_fifths = key_fifths
        self.prefix = prefix
        self.staff = staff
        self.voice = voice
        self.offset = Fraction(0)
        self.events: list[EventSpec] = []
        self.harmonies: list[HarmonySpec] = []
        self._n = 0

    def _next_id(self) -> str:
        self._n += 1
        return f"{self.prefix}-{self._n:03d}"

    def add(self, token: str, *, scale: Fraction = Fraction(1),
            tuplet: TupletSpec | None = None) -> EventSpec:
        match = _TOKEN.match(token)
        if not match:
            raise DslError(f"cannot read token {token!r}")
        pitches_text = match.group("pitches").strip()
        written = _duration(match.group("dur"))
        flags = match.group("flags")
        notehead = match.group("notehead")
        filled = None
        if notehead is not None:
            for prefix, value in _FILL.items():
                if notehead.startswith(prefix):
                    notehead, filled = notehead[len(prefix):], value
                    break
            notehead = _HEAD_SPELLINGS.get(notehead, notehead)
            if notehead not in NOTEHEADS:
                heads = sorted(_HEAD_WRITTEN.get(name, name) for name in NOTEHEADS)
                raise DslError(
                    f"token {token!r} names an unknown notehead {notehead!r}; "
                    f"the heads are {', '.join(heads)}, each of "
                    f"which may be written 'open-' or 'filled-'"
                )
        unknown = sorted(set(flags) - KNOWN_FLAGS)
        if unknown:
            raise DslError(
                f"token {token!r} carries unknown flag(s) {''.join(unknown)!r}; "
                f"the flags are {''.join(sorted(KNOWN_FLAGS))}"
            )

        grace: GraceKind | None = None
        if "G" in flags:
            grace = "acciaccatura"
        elif "g" in flags:
            grace = "appoggiatura"

        kind: EventKind = "rest" if pitches_text == "r" else (
            "unpitched" if pitches_text == "x" or pitches_text.startswith("x@")
            else "note"
        )
        pitches = []
        unpitched = None
        if kind == "note":
            pitches = [parse_pitch(item, self.key_fifths)
                       for item in pitches_text.split(",")]
        elif kind == "unpitched":
            # A percussion staff carries several instruments, and which one is
            # struck is part of the note: "x" alone takes the part's default
            # sound, "x@tambourine.hit" names one from the catalog.
            sound = pitches_text[2:] if pitches_text.startswith("x@") else None
            if sound == "":
                raise DslError(f"token {token!r} names no percussion sound")
            unpitched = UnpitchedSpec(sound_id=sound) if sound \
                else UnpitchedSpec()

        sounding = Fraction(0) if grace else written * scale

        articulations = [
            name for flag, name in FLAG_ARTICULATIONS.items() if flag in flags
        ]
        ties: list[TieType] = []
        if "+" in flags:
            ties.append("stop")
        if "~" in flags:
            ties.append("start")
        slurs = []
        if "(" in flags:
            slurs.append({"type": "start", "number": 1})
        if ")" in flags:
            slurs.append({"type": "stop", "number": 1})
        ornaments = []
        if "T" in flags:
            ornaments.append("trill-mark")
        technical = [name for flag, name in FLAG_TECHNICAL.items()
                     if flag in flags]

        # A courtesy accidental. The pitch alone does not carry it: a natural
        # already implied by the key signature will not be drawn unless it is
        # asked for, and the printed score does ask for it - after a flat earlier
        # in the bar, or in another octave, an engraver reminds the player. Those
        # reminders are part of the page, so they are part of the transcription.
        #
        # It is written as cautionary - the MusicXML word for a courtesy sign -
        # because MuseScore's importer drops a plain accidental its own rules
        # would not print: a flat repeated later in the same bar came through as
        # nothing. Marked cautionary, with no parentheses asked for, it is kept
        # and drawn plain, as the engraver drew it.
        accidental = None
        cautionary = False
        if "%" in flags and pitches:
            accidental = {1: "sharp", -1: "flat", 0: "natural",
                          2: "double-sharp", -2: "flat-flat"}[pitches[0].alter]
            cautionary = True

        base, dots = _undot(written)
        event = EventSpec(
            id=self._next_id(),
            kind=kind,
            offset=_fraction_text(self.offset),
            duration=_fraction_text(written if grace else sounding),
            notated_duration=_fraction_text(base),
            dots=dots,
            voice=self.voice,
            staff=self.staff,
            pitches=pitches,
            unpitched=unpitched,
            grace=grace,
            articulations=articulations,
            technical=technical,
            ties=ties,
            slurs=slurs,  # type: ignore[arg-type]
            ornaments=ornaments,
            accidental=accidental,
            accidental_cautionary=cautionary,
            fermata="normal" if "F" in flags else None,
            tremolo=3 if "P" in flags else None,
            tuplet=tuplet,
            stem="up" if "u" in flags else ("down" if "d" in flags else None),
            notehead=notehead,
            notehead_filled=filled,
        )
        self.events.append(event)
        if not grace:
            self.offset += sounding
        return event

    def chord(self, token: str) -> HarmonySpec:
        """A chord symbol at the current position: ``[Cm7]``, ``[Bb7/D]``."""
        match = _CHORD.match(token)
        if not match:
            raise DslError(f"cannot read chord symbol {token!r}; write it as "
                           f"[ROOT SUFFIX/BASS], for example [Cm7] or [Bb7/D]")
        root, root_accidental, suffix, bass, bass_accidental = match.groups()
        alter = {"#": 1, "b": -1}
        harmony = HarmonySpec(
            id=f"{self.prefix}-h{len(self.harmonies) + 1:02d}",
            offset=_fraction_text(self.offset),
            root_step=cast(Step, root), root_alter=alter.get(root_accidental or "", 0),
            kind=CHORD_KINDS.get(suffix, "other"),
            kind_text=suffix or None,
            bass_step=cast(Step, bass) if bass else None,
            bass_alter=alter.get(bass_accidental or "", 0),
            staff=self.staff)
        self.harmonies.append(harmony)
        return harmony

    # ---------------------------------------------------------------- parsing
    def feed(self, source: str) -> Cursor:
        """Add every token in ``source``, honouring ``{a:b ...}`` tuplet groups."""
        for chunk in _split_groups(source):
            if isinstance(chunk, str):
                if chunk.startswith("["):
                    self.chord(chunk)
                else:
                    self.add(chunk)
                continue
            actual, normal, placement, tokens = chunk
            scale = Fraction(normal, actual)
            spec = TupletSpec(actual_notes=actual, normal_notes=normal,
                              placement=placement)
            written: list[EventSpec] = []
            for token in tokens:
                if token.startswith("["):
                    self.chord(token)
                    continue
                # Every note of the group carries the same ratio, which is
                # what the exporter writes as <time-modification> per note.
                written.append(self.add(token, scale=scale, tuplet=spec))
            # And the group's two ends are marked, which is what draws the
            # bracket and the number - and what says where one group stops and
            # the next begins. Two triplets in a row carry the same ratio, so
            # the ratio alone cannot tell them apart: without the marks they
            # read as one group of six and are beamed as one.
            sounding = [event for event in written if not event.grace]
            if sounding:
                sounding[0].tuplet_marks.append(
                    SpannerMark(type="start", number=1))
                sounding[-1].tuplet_marks.append(
                    SpannerMark(type="stop", number=1))
        return self


def _split_groups(source: str):
    """Yield plain tokens and ``(actual, normal, placement, tokens)`` tuplet groups."""
    items: list = []
    index = 0
    text = source.strip()
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        if text[index] == "{":
            close = text.find("}", index)
            if close < 0:
                raise DslError(
                    f"tuplet group opened at character {index} is never closed"
                )
            body = text[index + 1 : close].strip()
            header, _, rest = body.partition(" ")
            placement = _PLACEMENTS.get(header[-1:])
            if placement:
                header = header[:-1]
            if ":" not in header:
                raise DslError(f"tuplet group needs an a:b header, got {header!r}")
            try:
                actual, normal = (int(part) for part in header.split(":"))
            except ValueError as exc:
                raise DslError(
                    f"tuplet header {header!r} is not two numbers, as in '3:2'"
                ) from exc
            items.append((actual, normal, placement, rest.split()))
            index = close + 1
            continue
        if text[index] == "}":
            raise DslError(f"stray '}}' at character {index}")
        end = index
        depth = 0
        while end < len(text) and (not text[end].isspace() or depth):
            if text[end] == "<":
                depth += 1
            elif text[end] == ">" and depth:
                depth -= 1
            end += 1
        items.append(text[index:end])
        index = end
    return items


def measure_events(source: str, prefix: str, *, staff: int = 1,
                   voice: int = 1, key_fifths: int = 0) -> list[EventSpec]:
    """Parse one measure of one voice.

    ``key_fifths`` is the part's *written* key signature. Leave it at zero and a
    letter with no accidental is a natural, which is the plain reading; give it
    the key and an unmarked letter picks up the key's sharp or flat, which is
    how the note is read off the page.

    A chord symbol in ``source`` is an error here - it is not an event, and
    returning the events alone would drop it. :func:`measure_content` returns
    both.
    """
    cursor = Cursor(prefix, staff=staff, voice=voice, key_fifths=key_fifths).feed(source)
    if cursor.harmonies:
        raise DslError("this measure holds chord symbols; read it with "
                       "measure_content, which returns them with the events")
    return cursor.events


def measure_content(source: str, prefix: str, *, staff: int = 1, voice: int = 1,
                    key_fifths: int = 0) -> tuple[list[EventSpec], list[HarmonySpec]]:
    """Parse one measure of one voice, chord symbols included."""
    cursor = Cursor(prefix, staff=staff, voice=voice, key_fifths=key_fifths).feed(source)
    return cursor.events, cursor.harmonies


def voices(sources: dict[int, str], prefix: str, *, staff: int = 1,
           key_fifths: int = 0) -> list[EventSpec]:
    """Parse several voices of the same measure and staff."""
    events: list[EventSpec] = []
    for voice, source in sorted(sources.items()):
        events.extend(
            measure_events(source, f"{prefix}v{voice}", staff=staff, voice=voice,
                           key_fifths=key_fifths)
        )
    return events


# ----------------------------------------------------------- writing it back
_ARTICULATION_FLAGS = {name: flag for flag, name in FLAG_ARTICULATIONS.items()}
_PLACEMENT_LETTERS = {placement: letter for letter, placement in _PLACEMENTS.items()}
_TECHNICAL_FLAGS = {name: flag for flag, name in FLAG_TECHNICAL.items()}
_ACCIDENTALS = {2: "##", 1: "#", 0: "n", -1: "_", -2: "__"}


def _written_length(event: EventSpec) -> Fraction:
    """The value printed on the note, dots included: what a token is written with.

    Inside a tuplet that is the written value, not the sounding one, whether
    the event states its note type or leaves it to be worked out.
    """
    return event_notated_fraction(event) * dotted_multiplier(event.dots)


def _pitch_text(pitch: PitchSpec, key_fifths: int) -> str | None:
    if pitch.alter == key_alter(pitch.step, key_fifths):
        accidental = ""
    elif pitch.alter in _ACCIDENTALS:
        accidental = _ACCIDENTALS[pitch.alter]
    else:
        return None
    ties = ("+" if "stop" in pitch.ties else "") + ("~" if "start" in pitch.ties else "")
    finger = "".join(f"^{one}" for one in (pitch.fingering or "").split())
    return f"{pitch.step.lower()}{accidental}{pitch.octave}{ties}{finger}"


def chord_text(harmony: HarmonySpec) -> str:
    """A chord symbol as the notation writes it: ``[Bb7/D]``."""
    def name(step: str, alter: int) -> str:
        return step + ("#" * alter if alter > 0 else "b" * -alter)
    suffix = harmony.kind_text if harmony.kind_text is not None \
        else CHORD_SUFFIX.get(harmony.kind, "")
    bass = f"/{name(harmony.bass_step, harmony.bass_alter)}" if harmony.bass_step else ""
    return f"[{name(harmony.root_step, harmony.root_alter)}{suffix}{bass}]"


def event_token(event: EventSpec, key_fifths: int = 0, *,
                stems: bool = True) -> tuple[str, list[str]]:
    """One event as a token, and what about it the notation cannot say."""
    left: list[str] = []
    if event.kind == "rest":
        head = "r"
    elif event.kind == "unpitched":
        sound = event.unpitched.sound_id if event.unpitched else None
        head = f"x@{sound}" if sound else "x"
    else:
        names = [_pitch_text(pitch, key_fifths)
                 for pitch in event.pitches]
        if any(name is None for name in names):
            left.append("an alteration beyond a double sharp or flat")
        head = ",".join(name for name in names if name) or "r"
    flags = "".join(_ARTICULATION_FLAGS.get(name, "") for name in event.articulations)
    left += [f"articulation {name}" for name in event.articulations
             if name not in _ARTICULATION_FLAGS]
    flags += ("+" if "stop" in event.ties else "") + ("~" if "start" in event.ties else "")
    flags += "".join("(" for slur in event.slurs if slur.type == "start")
    flags += "".join(")" for slur in event.slurs if slur.type == "stop")
    if "trill-mark" in event.ornaments:
        flags += "T"
    left += [f"ornament {name}" for name in event.ornaments if name != "trill-mark"]
    flags += "".join(_TECHNICAL_FLAGS.get(name, "") for name in event.technical)
    left += [f"technical {name}" for name in event.technical if name not in _TECHNICAL_FLAGS]
    if event.accidental:
        flags += "%"
    if event.fermata:
        flags += "F"
        if event.fermata != "normal":
            left.append(f"fermata shape {event.fermata}")
    if event.tremolo:
        flags += "P"
        if event.tremolo != 3:
            left.append(f"tremolo of {event.tremolo} strokes")
    if event.grace == "acciaccatura":
        flags += "G"
    elif event.grace:
        flags += "g"
        if event.grace == "unmeasured":
            left.append("unmeasured grace")
    if stems and event.stem in ("up", "down"):
        flags += event.stem[0]
    left += ["lyrics"] if event.lyrics else []
    left += ["cue size"] if event.cue else []
    left += ["glissando"] if event.glissandi else []
    left += ["trill line"] if event.wavy_lines else []
    left += ["arpeggio"] if event.arpeggiate else []
    head_text = ""
    if event.notehead:
        fill = {True: "filled-", False: "open-"}.get(event.notehead_filled, "")  # type: ignore[arg-type]
        head_text = f"={fill}{_HEAD_WRITTEN.get(event.notehead, event.notehead)}"
    return f"{head}:{_fraction_text(_written_length(event))}{flags}{head_text}", left


def format_voice(events: list[EventSpec], *, key_fifths: int = 0,
                 harmonies: list[HarmonySpec] | tuple[HarmonySpec, ...] = (),
                 stems: bool = True) -> tuple[str, list[str]]:
    """One voice of one measure written back in the notation it is entered in.

    The inverse of :func:`measure_content`: the line parses back to the same
    events. What the notation has no token for - lyrics, a glissando, an
    unusual ornament - is listed rather than silently dropped, so a reader
    knows the line is not the whole bar. Dynamics and words are directions,
    not events, and are not part of the line.
    """
    ordered = sorted(enumerate(events), key=lambda item: (Fraction(item[1].offset), item[0]))
    chords = sorted(harmonies, key=lambda harmony: Fraction(harmony.offset))
    tokens: list[str] = []
    omitted: list[str] = []
    group: list[str] = []
    ratio: tuple[int, int] | None = None
    side = ""

    def close() -> None:
        nonlocal group, ratio, side
        if group and ratio is not None:
            tokens.append("{" + f"{ratio[0]}:{ratio[1]}{side} " + " ".join(group) + "}")
        group, ratio, side = [], None, ""

    for _, event in ordered:
        at = Fraction(event.offset)
        while chords and Fraction(chords[0].offset) <= at:
            (group if ratio else tokens).append(chord_text(chords.pop(0)))
        token, left = event_token(event, key_fifths, stems=stems)
        omitted += [f"{event.id}: {item}" for item in left]
        here = ((event.tuplet.actual_notes, event.tuplet.normal_notes)
                if event.tuplet else None)
        starts = any(mark.type == "start" for mark in event.tuplet_marks)
        if here != ratio or (starts and group):
            close()
        if here is None:
            tokens.append(token)
            continue
        if not group and event.tuplet is not None:
            side = _PLACEMENT_LETTERS.get(event.tuplet.placement or "", "")
        ratio = here
        group.append(token)
        if any(mark.type == "stop" for mark in event.tuplet_marks):
            close()
    close()
    tokens += [chord_text(harmony) for harmony in chords]
    return " ".join(tokens), omitted


def measure_marks(measure: Any, *, swing: bool = True) -> list[str]:
    """What a bar carries besides its notes, one short line each, in bar order.

    Dynamics, words, hairpins, tempo marks, rehearsal marks and the like, with
    where they stand when it is not the downbeat (``"dynamic ff @1/8"``) and
    their frame (``"rehearsal B [square]"``); then the bar's repeats, endings
    and special bar lines. A proof-reader checks these against the page as
    much as the notes. With ``swing``, a heading that changes the swing is
    followed by ``"swing 67"`` or ``"straight"``.
    """
    found: list[tuple[Fraction, str]] = []
    for direction in measure.directions or []:
        text = direction.kind
        if direction.kind == "tempo" and direction.bpm:
            text += f" {direction.bpm:g}"
        if direction.value:
            text += f" {' '.join(direction.value.split())}"
        if direction.enclosure and direction.enclosure != "none":
            text += f" [{direction.enclosure}]"
        offset = Fraction(direction.offset)
        where = f" @{_fraction_text(offset)}" if offset else ""
        found.append((offset, text + where))
        if swing and getattr(direction, "swing", None) is not None:
            found.append((offset, swing_line(direction.swing, direction.swing_unit) + where))
    lines = [text for _, text in sorted(found, key=lambda item: item[0])]
    for line in measure.barlines or []:
        if line.repeat:
            lines.append(f"repeat {line.repeat.direction}")
        elif line.style and line.style != "regular":
            lines.append(f"bar line {line.location} {line.style}")
        if line.ending:
            lines.append(f"ending {line.ending.number} {line.ending.type}")
        if line.fermata:
            lines.append(f"fermata on the bar line {line.location}")
    return lines


def swing_line(ratio: int, unit: str) -> str:
    """``"swing 67"``, ``"swing 16th 67"`` or ``"straight"``: a swing as a mark."""
    if ratio == 50:
        return "straight"
    return f"swing {'16th ' if unit == '16th' else ''}{ratio}"


def score_notation(score: Any, *, start: int | None = None, end: int | None = None,
                   part_ids: list[str] | None = None,
                   stems: bool = False, marks: bool = False,
                   swing: bool = True) -> list[dict[str, Any]]:
    """A canonical score's measures written back as notation, part by part.

    Each measure gives one line per voice - ``"1"``, ``"2"``, or ``"2.1"`` for
    voice 1 of a part's second staff - parsed with the part's written key at
    that point, which is reported where it changes. Chord symbols go into the
    first voice of their staff. ``omitted`` names what a line leaves out.

    Stem directions are left out unless ``stems``: a score that has been
    through MuseScore carries one on every note, and they are its layout, not
    the music. With ``marks`` each measure also lists what it carries besides
    its notes (:func:`measure_marks`); ``swing=False`` leaves out the swing
    the words ask for, where the swing a file plays is reported instead.
    """
    out: list[dict[str, Any]] = []
    for part in score.parts:
        if part_ids and part.id not in part_ids:
            continue
        opening = getattr(part, "default_key", None) or getattr(score, "default_key", None)
        fifths = opening.fifths if opening is not None else 0
        staves = max([event.staff for measure in part.measures for event in measure.events]
                     or [1])
        rows: list[dict[str, Any]] = []
        for measure in part.measures:
            changed = measure.key is not None and measure.key.fifths != fifths
            if measure.key is not None:
                fifths = measure.key.fifths
            if (start is not None and measure.number < start) or \
                    (end is not None and measure.number > end):
                continue
            lines: dict[str, str] = {}
            omitted: list[str] = []
            keys = sorted({(event.staff, event.voice) for event in measure.events}
                          | {(harmony.staff, 1) for harmony in measure.harmonies})
            for staff, voice in keys:
                events = [event for event in measure.events
                          if event.staff == staff and event.voice == voice]
                chords = [harmony for harmony in measure.harmonies
                          if harmony.staff == staff and voice == 1]
                text, left = format_voice(events, key_fifths=fifths, harmonies=chords,
                                          stems=stems)
                lines[f"{staff}.{voice}" if staves > 1 else str(voice)] = text
                omitted += left
            row: dict[str, Any] = {"number": measure.number, "voices": lines}
            if measure.label != str(measure.number):
                row["label"] = measure.label
            if changed or not rows:
                row["key_fifths"] = fifths
            if measure.time is not None:
                row["time"] = f"{measure.time.beats}/{measure.time.beat_type}"
            if omitted:
                row["omitted"] = omitted
            if marks:
                carried = measure_marks(measure, swing=swing)
                if carried:
                    row["marks"] = carried
            rows.append(row)
        out.append({"part_id": part.id, "name": part.name, "measures": rows})
    return out

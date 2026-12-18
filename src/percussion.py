"""Percussion mapping abstraction for unpitched orchestral instruments.

Unpitched percussion is not "a MIDI note". A usable model has to carry, at the
same time:

* the playback sound (a MIDI note on the percussion channel),
* the notated staff position, because that is what a reader sees,
* the notehead, because ``x``/``circle-x``/``diamond`` noteheads distinguish
  techniques on a shared staff,
* the stem direction and voice, because shared staves place instruments in
  fixed voices,
* the MusicXML ``<unpitched>`` display step/octave, which is mandatory in
  MusicXML and is *not* the playback pitch,
* the MuseScore instrument/drum identity used by the direct bridge.

The staff-line convention follows MuseScore's drumsets: ``line`` counts staff
steps downwards from the top staff line, so on a five-line staff the printed
lines are ``0, 2, 4, 6, 8`` and the spaces are the odd values.

Every playback note, staff line, notehead and stem direction below is read out
of the installed MuseScore build rather than written by hand:
``scripts/verify_musescore_drumsets.py`` builds a score with one part per
percussion instrument, has MuseScore convert it, and compares MuseScore's own
``<Drum>`` elements with this table. Run it after a MuseScore upgrade.

Noteheads exist twice on purpose. ``musescore_notehead`` is MuseScore's
NoteHeadGroup name, which is what the drumset states and what the live bridge
needs; ``notehead`` is the MusicXML value derived from it for export. The two
vocabularies genuinely differ - MuseScore's ``cross`` is MusicXML's ``x``,
while MusicXML's ``cross`` is MuseScore's ``plus``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Step = Literal["A", "B", "C", "D", "E", "F", "G"]
StemDirection = Literal["up", "down", "none"]

# A percussion staff is read like a treble staff for positioning purposes: the
# middle line (MuseScore line 4) is B4. Everything else follows diatonically.
_MIDDLE_LINE = 4
_MIDDLE_STEP_INDEX = 6  # index of "B" in the C-based scale below
_STEPS: tuple[Step, ...] = ("C", "D", "E", "F", "G", "A", "B")

# MusicXML notehead values that are meaningful for percussion notation.
Notehead = Literal[
    "normal",
    "x",
    "circle-x",
    "diamond",
    "triangle",
    "inverted triangle",
    "slash",
    "slashed",
    "back slashed",
    "cross",
    "square",
    "circled",
    "do",
    "re",
    "mi",
    "fa",
    "so",
    "la",
    "ti",
    "none",
]

# MuseScore's NoteHeadGroup names, as they appear in a drumset definition.
MuseScoreNotehead = Literal[
    "normal",
    "cross",
    "plus",
    "xcircle",
    "withx",
    "triangle-up",
    "triangle-down",
    "diamond",
    "slash",
    "slashed1",
    "slashed2",
    "circled",
    "do",
    "re",
    "mi",
    "fa",
    "sol",
    "la",
    "ti",
]

# MuseScore NoteHeadGroup -> MusicXML <notehead>. The names collide
# misleadingly: MuseScore's "cross" is an X, and MusicXML's "cross" is a plus
# sign, so a straight pass-through would print the wrong shape.
MUSESCORE_TO_MUSICXML_NOTEHEAD: dict[str, str] = {
    "normal": "normal",
    "cross": "x",
    "plus": "cross",
    "xcircle": "circle-x",
    "withx": "x",
    "triangle-up": "triangle",
    "triangle-down": "inverted triangle",
    "diamond": "diamond",
    "slash": "slash",
    "slashed1": "slashed",
    "slashed2": "back slashed",
    "circled": "circled",
    "do": "do",
    "re": "re",
    "mi": "mi",
    "fa": "fa",
    "sol": "so",
    "la": "la",
    "ti": "ti",
}


def line_to_display(line: int) -> tuple[Step, int]:
    """Convert a MuseScore drumset staff line to a MusicXML display position.

    ``line`` counts staff steps downwards from the top staff line, matching
    MuseScore's ``.drm`` files. The result is the ``display-step`` and
    ``display-octave`` pair required by MusicXML ``<unpitched>``.
    """
    steps_above_middle = _MIDDLE_LINE - line
    absolute = (4 * 7 + _MIDDLE_STEP_INDEX) + steps_above_middle
    octave, step_index = divmod(absolute, 7)
    return _STEPS[step_index], octave


def display_to_line(step: Step, octave: int) -> int:
    """Inverse of :func:`line_to_display`."""
    absolute = octave * 7 + _STEPS.index(step)
    steps_above_middle = absolute - (4 * 7 + _MIDDLE_STEP_INDEX)
    return _MIDDLE_LINE - steps_above_middle


class PercussionSound(BaseModel):
    """One notatable unpitched percussion sound or playing technique."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    instrument_id: str = Field(
        description="Owning percussion instrument id in the built-in catalog"
    )
    technique: str | None = None
    midi_note: int = Field(ge=0, le=127, description="0-based MIDI playback note")
    staff_line: int = Field(
        description="MuseScore drumset staff line; 0 is the top staff line"
    )
    musescore_notehead: MuseScoreNotehead = "normal"
    stem: StemDirection = "up"
    voice: int = Field(default=1, ge=1, le=4)
    musicxml_sound: str | None = None
    musescore_instrument_id: str | None = None
    aliases: tuple[str, ...] = ()
    default: bool = False

    @property
    def notehead(self) -> str:
        """The MusicXML notehead for this sound.

        Derived rather than stored so the MusicXML and MuseScore values cannot
        drift apart; only ``musescore_notehead`` is verified against MuseScore.
        """
        return MUSESCORE_TO_MUSICXML_NOTEHEAD[self.musescore_notehead]

    @property
    def midi_unpitched(self) -> int:
        """MusicXML ``<midi-unpitched>`` value, which is one-based."""
        return self.midi_note + 1

    @property
    def display_step(self) -> Step:
        return line_to_display(self.staff_line)[0]

    @property
    def display_octave(self) -> int:
        return line_to_display(self.staff_line)[1]

    def as_dict(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        payload.update(
            {
                "notehead": self.notehead,
                "midi_unpitched": self.midi_unpitched,
                "display_step": self.display_step,
                "display_octave": self.display_octave,
            }
        )
        return payload


def _sound(
    sound_id: str,
    name: str,
    instrument_id: str,
    midi_note: int,
    staff_line: int,
    *,
    technique: str | None = None,
    musescore_notehead: MuseScoreNotehead = "normal",
    stem: StemDirection = "up",
    voice: int = 1,
    musicxml_sound: str | None = None,
    musescore_instrument_id: str | None = None,
    aliases: tuple[str, ...] = (),
    default: bool = False,
) -> PercussionSound:
    return PercussionSound(
        id=sound_id,
        name=name,
        instrument_id=instrument_id,
        technique=technique,
        midi_note=midi_note,
        staff_line=staff_line,
        musescore_notehead=musescore_notehead,
        stem=stem,
        voice=voice,
        musicxml_sound=musicxml_sound,
        musescore_instrument_id=musescore_instrument_id,
        aliases=aliases,
        default=default,
    )


# Every playback note, staff line, notehead and stem direction below was
# read out of MuseScore Studio 4.7 by scripts/verify_musescore_drumsets.py,
# which converts a probe score and parses MuseScore's own <Drum> elements.
# Do not edit these values by hand: re-run that script and paste its output.
#
# Note two MuseScore facts that look like mistakes and are not: the crash
# pair and the suspended cymbal share MIDI note 57 and differ only by
# instrument, and a part that holds a single percussion instrument puts
# every sound on line 0 because that part uses a one-line staff.
_SOUNDS: tuple[PercussionSound, ...] = (
    # --- snare drum ----------------------------------------------------
    _sound(
        "snare-drum.side-stick", "Side Stick", "snare-drum",
        37, 0,
        technique="side stick", musescore_notehead="cross", stem="up",
        musicxml_sound="drum.snare-drum", musescore_instrument_id="snare-drum",
        aliases=("snare-drum.rim",),
    ),
    _sound(
        "snare-drum.hit", "Snare", "snare-drum",
        38, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.snare-drum",
        musescore_instrument_id="snare-drum", default=True,
    ),
    # --- concert bass drum ---------------------------------------------
    _sound(
        "bass-drum.hit", "Concert Bass Drum", "bass-drum",
        36, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.bass-drum",
        musescore_instrument_id="bass-drum", default=True,
    ),
    # --- crash cymbals (the pair; MuseScore id is 'cymbal') ------------
    _sound(
        "cymbals.crash", "Hand Cymbals", "cymbals",
        57, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="metal.cymbal.crash",
        musescore_instrument_id="cymbal", default=True,
    ),
    # --- suspended cymbal (MuseScore id is 'crash-cymbal') -------------
    _sound(
        "suspended-cymbal.hit", "Suspended Cymbal", "suspended-cymbal",
        57, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="metal.cymbal.suspended",
        musescore_instrument_id="crash-cymbal", default=True,
    ),
    # --- tam-tam -------------------------------------------------------
    _sound(
        "tam-tam.hit", "Tam-tam", "tam-tam",
        52, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="metal.tamtam",
        musescore_instrument_id="tam-tam", default=True,
    ),
    # --- tambourine ----------------------------------------------------
    _sound(
        "tambourine.hit", "Tambourine", "tambourine",
        54, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.tambourine",
        musescore_instrument_id="tambourine", default=True,
    ),
    # --- triangle ------------------------------------------------------
    _sound(
        "triangle.muted", "Mute Triangle", "triangle",
        80, 0,
        technique="muted", musescore_notehead="cross", stem="up",
        musicxml_sound="metal.triangle", musescore_instrument_id="triangle",
    ),
    _sound(
        "triangle.open", "Open Triangle", "triangle",
        81, 0,
        technique="open", musescore_notehead="normal", stem="up",
        musicxml_sound="metal.triangle", musescore_instrument_id="triangle",
        default=True,
    ),
    # --- clapped and clicked by hand -----------------------------------
    _sound(
        "hand-clap.hit", "Hand Clap", "hand-clap",
        39, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="effect.hand-clap",
        musescore_instrument_id="hand-clap", default=True,
    ),
    _sound(
        "castanets.hit", "Castanets", "castanets",
        85, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="wood.castanets",
        musescore_instrument_id="castanets", default=True,
    ),
    # --- wood blocks ---------------------------------------------------
    _sound(
        "woodblock.high", "High Wood Block", "woodblock",
        76, -1,
        technique="high", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.wood-block", musescore_instrument_id="wood-blocks",
        default=True,
    ),
    _sound(
        "woodblock.low", "Low Wood Block", "woodblock",
        77, 1,
        technique="low", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.wood-block", musescore_instrument_id="wood-blocks",
    ),
    # --- temple blocks -------------------------------------------------
    _sound(
        "temple-blocks.low", "Low Temple Block", "temple-blocks",
        58, 8,
        technique="low", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.temple-block", musescore_instrument_id="temple-blocks",
    ),
    _sound(
        "temple-blocks.low-mid", "Low-Mid Temple Block", "temple-blocks",
        59, 6,
        technique="low-mid", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.temple-block", musescore_instrument_id="temple-blocks",
    ),
    _sound(
        "temple-blocks.mid", "Mid Temple Block", "temple-blocks",
        60, 4,
        technique="mid", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.temple-block", musescore_instrument_id="temple-blocks",
        default=True,
    ),
    _sound(
        "temple-blocks.high-mid", "High-Mid Temple Block", "temple-blocks",
        61, 2,
        technique="high-mid", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.temple-block", musescore_instrument_id="temple-blocks",
    ),
    _sound(
        "temple-blocks.high", "High Temple Block", "temple-blocks",
        62, 0,
        technique="high", musescore_notehead="normal", stem="up",
        musicxml_sound="wood.temple-block", musescore_instrument_id="temple-blocks",
    ),
    # --- the general drum kit; MuseScore calls this instrument 'percussion' ----
    _sound(
        "percussion.closed-hi-hat", "Closed Hi-Hat", "percussion",
        27, -1,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.pedal-hi-hat", "Pedal Hi-Hat", "percussion",
        28, 9,
        musescore_notehead="cross", stem="down", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.open-hi-hat", "Open Hi-Hat", "percussion",
        29, -1,
        musescore_notehead="xcircle", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.ride-cymbal", "Ride Cymbal", "percussion",
        30, 0,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.stick-click", "Stick Click", "percussion",
        31, -1,
        musescore_notehead="plus", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.bass-drum", "Bass Drum", "percussion",
        36, 7,
        musescore_notehead="normal", stem="down", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.snare-rim", "Snare Rim", "percussion",
        37, 3,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.snare", "Snare", "percussion",
        38, 3,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion", default=True,
    ),
    _sound(
        "percussion.tambourine", "Tambourine", "percussion",
        54, 6,
        musescore_notehead="diamond", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.splash-cymbal", "Splash Cymbal", "percussion",
        55, -4,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.cowbell", "Cowbell", "percussion",
        56, 0,
        musescore_notehead="triangle-down", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.suspended-cymbal", "Suspended Cymbal", "percussion",
        57, -2,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.vibraslap", "Vibraslap", "percussion",
        58, 0,
        musescore_notehead="ti", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.hand-cymbals", "Hand Cymbals", "percussion",
        59, 4,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion", aliases=("percussion.crash",),
    ),
    _sound(
        "percussion.hi-bongo", "Hi Bongo", "percussion",
        60, -1,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.lo-bongo", "Lo Bongo", "percussion",
        61, 0,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.mute-hi-conga", "Mute Hi Conga", "percussion",
        62, 1,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.hi-conga", "Hi Conga", "percussion",
        63, 1,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.lo-conga", "Lo Conga", "percussion",
        64, 2,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.hi-timbale", "Hi Timbale", "percussion",
        65, 5,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.lo-timbale", "Lo Timbale", "percussion",
        66, 7,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.hi-agogo", "Hi Agogô", "percussion",
        67, -2,
        musescore_notehead="triangle-down", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.lo-agogo", "Lo Agogô", "percussion",
        68, -1,
        musescore_notehead="triangle-down", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.cabasa", "Cabasa", "percussion",
        69, 2,
        musescore_notehead="diamond", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.maracas", "Maracas", "percussion",
        70, 4,
        musescore_notehead="diamond", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.long-whistle", "Long Whistle", "percussion",
        71, -3,
        musescore_notehead="ti", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.short-whistle", "Short Whistle", "percussion",
        72, -3,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.short-guiro", "Short Güiro", "percussion",
        73, -1,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.long-guiro", "Long Güiro", "percussion",
        74, -1,
        musescore_notehead="slashed1", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.claves", "Claves", "percussion",
        75, 0,
        musescore_notehead="la", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.hi-woodblock", "Hi Woodblock", "percussion",
        76, 5,
        technique="high", musescore_notehead="la", stem="up",
        musicxml_sound="drum.group.set", musescore_instrument_id="percussion",
        aliases=("percussion.woodblock",),
    ),
    _sound(
        "percussion.lo-woodblock", "Lo Woodblock", "percussion",
        77, 7,
        technique="low", musescore_notehead="la", stem="up",
        musicxml_sound="drum.group.set", musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.mute-cuica", "Mute Cuica", "percussion",
        78, 8,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.open-cuica", "Open Cuica", "percussion",
        79, 8,
        musescore_notehead="slashed2", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.mute-triangle", "Mute Triangle", "percussion",
        80, 0,
        musescore_notehead="cross", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.triangle", "Triangle", "percussion",
        81, 0,
        musescore_notehead="triangle-up", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.shaker", "Shaker", "percussion",
        82, 5,
        musescore_notehead="diamond", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.sleigh-bells", "Sleigh Bells", "percussion",
        83, 3,
        musescore_notehead="triangle-down", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.mark-tree", "Mark Tree", "percussion",
        84, 2,
        musescore_notehead="ti", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.castanets", "Castanets", "percussion",
        85, 2,
        musescore_notehead="la", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.mute-surdo", "Mute Surdo", "percussion",
        86, 4,
        musescore_notehead="normal", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
    _sound(
        "percussion.surdo", "Surdo", "percussion",
        87, 4,
        musescore_notehead="slash", stem="up", musicxml_sound="drum.group.set",
        musescore_instrument_id="percussion",
    ),
)

PERCUSSION_SOUNDS: dict[str, PercussionSound] = {item.id: item for item in _SOUNDS}

# Ids callers may already use that are not MuseScore's own naming. They resolve
# to the same sound, so a stored score keeps working when a name changes.
_ALIASES: dict[str, PercussionSound] = {
    alias: item for item in _SOUNDS for alias in item.aliases
}

_DUPLICATE_ALIASES = sorted(set(_ALIASES) & set(PERCUSSION_SOUNDS))
if _DUPLICATE_ALIASES:  # pragma: no cover - a table mistake, not a runtime path
    raise RuntimeError(f"percussion aliases collide with sound ids: {_DUPLICATE_ALIASES}")


def lookup_sound(sound_id: str) -> PercussionSound | None:
    """Resolve an exact sound id or one of its aliases."""
    key = sound_id.strip().casefold()
    return PERCUSSION_SOUNDS.get(key) or _ALIASES.get(key)


def sounds_for_instrument(instrument_id: str) -> tuple[PercussionSound, ...]:
    """Return every notatable sound belonging to one percussion instrument."""
    return tuple(item for item in _SOUNDS if item.instrument_id == instrument_id)


def sounds_for_musescore_instrument(musescore_id: str) -> tuple[PercussionSound, ...]:
    """Return every sound belonging to a *MuseScore* instrument id.

    The catalog id and MuseScore's id coincide for most percussion
    ("snare-drum", "triangle") but not for all of them: MuseScore calls the
    crash pair "cymbal" and the suspended cymbal "crash-cymbal", and it calls
    the wood blocks "wood-blocks" where this catalog says "woodblock". Looking
    up a sound therefore has to search both id spaces; searching only the
    catalog space silently finds nothing for those instruments.
    """
    return tuple(item for item in _SOUNDS if item.musescore_instrument_id == musescore_id)


def _pick_default(candidates: tuple[PercussionSound, ...]) -> PercussionSound | None:
    for candidate in candidates:
        if candidate.default:
            return candidate
    return candidates[0] if candidates else None


def default_sound(instrument_id: str) -> PercussionSound | None:
    """Return the sound used when a caller names only the instrument.

    ``instrument_id`` may be either a catalog instrument id or a MuseScore
    instrument id.
    """
    return _pick_default(sounds_for_instrument(instrument_id)) or _pick_default(
        sounds_for_musescore_instrument(instrument_id)
    )


def sound_at_position(step: str, octave: int, notehead: str | None = None, *,
                      instrument: str = "percussion") -> PercussionSound | None:
    """The drum-kit sound a note at this staff position stands for.

    A recogniser reading a drum staff, or a MusicXML file from a program that
    names no instruments, gives an unpitched note its position and head and
    nothing else. On a drum staff the position is the instrument: the bass drum
    sits in the bottom space, the snare in the third space, the hi-hat above
    the staff with a cross. Of the kit's sounds on that line, the one whose
    head matches is taken, then the plain stroke; ``None`` where the kit has
    nothing there.
    """
    line = display_to_line(step, octave)  # type: ignore[arg-type]
    here = [item for item in sounds_for_instrument(instrument) if item.staff_line == line]
    if not here:
        return None
    if notehead:
        wanted = notehead.strip().casefold()
        matching = [item for item in here if item.notehead.casefold() == wanted
                    or item.musescore_notehead.casefold() == wanted]
        if matching:
            return matching[0]
    plain = [item for item in here if item.notehead == "normal"]
    return (plain or here)[0]


def resolve_percussion_sound(reference: str) -> PercussionSound:
    """Resolve a sound id, an ``instrument.technique`` pair, or an instrument id."""
    key = reference.strip().casefold()
    direct = lookup_sound(key)
    if direct is not None:
        return direct
    fallback = default_sound(key)
    if fallback is not None:
        return fallback
    by_name = [item for item in _SOUNDS if item.name.casefold() == key]
    if len(by_name) == 1:
        return by_name[0]
    raise KeyError(f"Unknown percussion sound: {reference}")


def sound_from_musicxml(
    *,
    name: str | None = None,
    instrument_sound: str | None = None,
    midi_note: int | None = None,
) -> PercussionSound | None:
    """Recover a catalog sound from what a MusicXML part states about it.

    MusicXML does not carry a sound id, so a re-import has to rebuild it from
    the ``<score-instrument>`` name, the ``<instrument-sound>`` and the
    ``<midi-unpitched>`` playback note. Without this the playback note survives
    but the technique does not, and the next normalization pass would replace a
    side stick with the part's default stroke.

    Returns ``None`` rather than guessing when the evidence is ambiguous.
    """
    candidates = list(_SOUNDS)
    if midi_note is not None:
        candidates = [item for item in candidates if item.midi_note == midi_note]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    if name:
        key = name.strip().casefold()
        by_name = [item for item in candidates if item.name.casefold() == key]
        if len(by_name) == 1:
            return by_name[0]
        candidates = by_name or candidates

    if instrument_sound:
        key = instrument_sound.strip().casefold()
        by_sound = [
            item
            for item in candidates
            if (item.musicxml_sound or "").casefold() == key
        ]
        if len(by_sound) == 1:
            return by_sound[0]
        candidates = by_sound or candidates

    if len(candidates) == 1:
        return candidates[0]
    # Prefer a dedicated instrument over the shared drum kit: a part that names
    # one instrument is far more common than a kit part reusing the same note.
    dedicated = [item for item in candidates if item.instrument_id != "percussion"]
    if len(dedicated) == 1:
        return dedicated[0]
    return None


def percussion_catalog() -> list[dict[str, object]]:
    """Return the complete mapping table for tooling and documentation."""
    return [item.as_dict() for item in _SOUNDS]


def percussion_instruments() -> list[dict[str, object]]:
    """One entry per percussion instrument, with its sounds and its default."""
    grouped: dict[str, list[PercussionSound]] = {}
    for item in _SOUNDS:
        grouped.setdefault(item.instrument_id, []).append(item)
    catalog: list[dict[str, object]] = []
    for instrument_id, sounds in sorted(grouped.items()):
        chosen = _pick_default(tuple(sounds))
        catalog.append(
            {
                "instrument_id": instrument_id,
                "musescore_instrument_id": sounds[0].musescore_instrument_id,
                "default_sound_id": chosen.id if chosen else None,
                "sound_ids": [item.id for item in sounds],
            }
        )
    return catalog

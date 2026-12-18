"""Staff positions and pitch names.

The vertical unit is one diatonic step - half the line spacing. Position 0 is
the top staff line and positive numbers go downwards, so on a treble staff 0 is
F5, 1 is E5, 2 is D5, and negative numbers are above the staff. Nothing here
knows about accidentals: a position names a letter and an octave, and what the
key signature or a printed accidental does to it is the reader's business.
"""

from __future__ import annotations

import re

STEPS = "CDEFGAB"

#: The pitch on the top line of the staff, per clef.
CLEF_TOP_LINE: dict[str, tuple[str, int]] = {
    "treble": ("F", 5),
    "bass": ("A", 3),
    "alto": ("G", 4),
    # Tenor puts middle C on the fourth line, so the lines run D3 F3 A3 C4 E4
    # and the top one is E4. F4 here - which is the mistake that is easy to
    # make and hard to see - reads every note of the part a step high.
    "tenor": ("E", 4),
    # Treble clef with an octave-down mark, as tenor voices and guitar use.
    "treble8vb": ("F", 4),
}

_NAME = re.compile(r"^([A-Ga-g])([#b_n]*)(-?\d+)$")


def position_pitch(position: int, clef: str) -> str:
    """The pitch this many diatonic steps below a clef's top line."""
    try:
        letter, octave = CLEF_TOP_LINE[clef]
    except KeyError as exc:
        raise ValueError(f"unknown clef {clef!r}; "
                         f"try one of {sorted(CLEF_TOP_LINE)}") from exc
    absolute = octave * 7 + STEPS.index(letter) - position
    return f"{STEPS[absolute % 7]}{absolute // 7}"


def pitch_position(name: str, clef: str) -> int:
    """Where a pitch sits on the staff, in diatonic steps below the top line.

    The inverse of :func:`position_pitch`. Any accidental in the name is
    ignored, because an accidental does not move the notehead.
    """
    found = _NAME.match(name.strip())
    if not found:
        raise ValueError(f"cannot read pitch {name!r}")
    letter, _, octave = found.groups()
    try:
        top_letter, top_octave = CLEF_TOP_LINE[clef]
    except KeyError as exc:
        raise ValueError(f"unknown clef {clef!r}") from exc
    absolute = int(octave) * 7 + STEPS.index(letter.upper())
    return top_octave * 7 + STEPS.index(top_letter) - absolute

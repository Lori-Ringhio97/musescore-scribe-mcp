"""The swing a heading's words ask for, and how MusicXML and MuseScore write it.

A jazz or big band part prints its eighths straight and says how to play them
in words: "Swing", "Medium swing", "Shuffle", "Swing feel" over the first bar,
and "Straight 8ths", "Even 8ths" or "Latin" where they go even again. A score
played back from such a page needs the words to change the playback, or every
swung chart plays like a march.

Swing is given as a ratio: how much of a beat's two halves the first one takes,
in percent. 50 is straight; 67 is the triplet swing a player means by "swing",
two thirds and one third. MusicXML says the same thing as two numbers,
``<first>2</first><second>1</second>``, and ``<straight/>`` for 50.
MuseScore stores ``<swing unit="eighth" ratio="67"/>`` on a staff text, and an
empty unit for straight.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

SwingUnit = Literal["eighth", "16th"]

#: The ratio "swing" means when no number is given: the triplet feel, 2:1.
TRIPLET = 67
#: The ratio that plays the halves of a beat evenly.
STRAIGHT = 50

_SWUNG = re.compile(r"\b(swing|swinging|swung|shuffle)\b")
_NOT_SWUNG = re.compile(r"\b(no|not|non|un|without)\s+(swing|swung)\b")
_EVEN = re.compile(r"\b(straight|even)\s+(8ths?|eighths?|8s|quavers?|16ths?|sixteenths?)\b")
_STYLES = re.compile(r"\b(latin|bossa|bossa nova|samba|rock|funk)\b")
_SIXTEENTHS = re.compile(r"\b(16ths?|sixteenths?|semiquavers?)\b")
#: Words that name a mute or a bowing, not a feel: "Straight mute", "con sord."
_NOT_A_FEEL = re.compile(r"\b(mute|mutes|sord|sordino|sordini|sourdine|dampfer)\b")


@dataclass(frozen=True)
class SwingFeel:
    """The swing a heading asks for, and the words that ask for it."""

    ratio: int
    unit: SwingUnit
    words: str

    @property
    def straight(self) -> bool:
        return self.ratio == STRAIGHT

    def as_dict(self) -> dict:
        return {"ratio": self.ratio, "unit": self.unit, "words": self.words}


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    folded = re.sub(r"[^a-z0-9 ]+", " ", folded)
    return " ".join(folded.split())


def swing_of(text: str | None) -> SwingFeel | None:
    """The swing a heading's words ask for, or None if they ask for none.

    "Swing", "Swing feel", "Medium swing", "Shuffle", "Swung 8ths" swing their
    eighths 2:1 (67); "16th swing" or "swung 16ths" their sixteenths.
    "Straight 8ths", "Even 8ths", "Straight", "No swing", and a straight style
    named in a swing chart ("Latin", "Bossa nova", "Samba", "Rock", "Funk")
    play them even. Words that name a mute ("Straight mute") ask for nothing.
    """
    if not text:
        return None
    plain = _plain(text)
    if not plain or _NOT_A_FEEL.search(plain):
        return None
    unit: SwingUnit = "16th" if _SIXTEENTHS.search(plain) else "eighth"
    if _NOT_SWUNG.search(plain) or _EVEN.search(plain) or plain == "straight":
        return SwingFeel(STRAIGHT, unit, text)
    if _SWUNG.search(plain):
        return SwingFeel(TRIPLET, unit, text)
    if _STYLES.search(plain):
        return SwingFeel(STRAIGHT, unit, text)
    return None


def as_parts(ratio: int) -> tuple[int, int]:
    """MusicXML's ``<first>`` and ``<second>``: the smallest that give the ratio back.

    67 is 2 and 1, 60 is 3 and 2, 75 is 3 and 1.
    """
    if ratio <= STRAIGHT:
        return 1, 1
    for second in range(1, 100):
        first = round(Fraction(ratio * second, 100 - ratio))
        if from_parts(first, second) == ratio:
            return first, second
    return ratio, 100 - ratio


def from_parts(first: float, second: float) -> int:
    """The ratio MusicXML's ``<first>`` and ``<second>`` stand for: 2 and 1 is 67."""
    if first <= 0 or second <= 0:
        return STRAIGHT
    return round(100 * first / (first + second))


__all__ = ["STRAIGHT", "TRIPLET", "SwingFeel", "SwingUnit", "as_parts", "from_parts",
           "swing_of"]

"""The metronome mark a tempo word stands for, when the page gives only the word.

Most parts print "Allegro moderato" and no metronome mark, and a score that
plays it back needs a number. Conductors' and publishers' tables agree on a
range for each term; this module takes the middle of that range, on the
metronome's own scale (40, 42 ... 116, 120, 126 ... 208), so a word always
gives the same number and the number is one a metronome has.

The range belongs to the beat: a quarter in 3/4, a half in 2/2, a dotted
quarter in 6/8 (:func:`beat_of`). "Tempo I" and "a tempo" are not terms with a
range - they return to a tempo the score already has (:func:`returns_to`),
and :func:`src.score.normalize.resolve_tempo_words` answers them from the
tempos before them.

"rit.", "rall." or "accel." name no tempo either: they bend the one there is,
over a few beats. MuseScore has a line for each in its Tempo palette
(:data:`CHANGES`), which plays the change and prints the words in the tempo
style; :func:`tempo_change` says which line a page's words are.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: Maelzel's scale: the marks a mechanical metronome has.
MAELZEL = (40, 42, 44, 46, 48, 50, 52, 54, 56, 58, 60, 63, 66, 69, 72, 76, 80, 84, 88,
           92, 96, 100, 104, 108, 112, 116, 120, 126, 132, 138, 144, 152, 160, 168, 176,
           184, 192, 200, 208)

#: Each term and its range in beats per minute. They are tried longest first,
#: so "Allegro moderato" is found before "Allegro" and "Moderato".
TERMS: tuple[tuple[str, int, int], ...] = (
    # Italian, compound
    ("allegro ma non troppo", 112, 126),
    ("allegro non troppo", 112, 126),
    ("allegro moderato", 116, 120),
    ("allegro assai", 144, 168),
    ("allegro molto", 144, 168),
    ("molto allegro", 144, 168),
    ("allegro vivace", 138, 160),
    ("allegro giusto", 120, 132),
    ("allegro marziale", 116, 128),
    ("andante moderato", 92, 112),
    ("andante con moto", 92, 108),
    ("andante sostenuto", 69, 80),
    ("andante maestoso", 72, 84),
    ("marcia moderato", 83, 85),
    ("tempo di marcia", 112, 120),
    ("tempo di valzer", 144, 176),
    ("tempo di valse", 144, 176),
    ("tempo di minuetto", 108, 126),
    ("lento assai", 40, 52),
    ("adagio molto", 52, 66),
    ("molto adagio", 52, 66),
    ("poco adagio", 72, 80),
    ("poco allegro", 112, 120),
    ("poco lento", 60, 69),
    # Italian, single words
    ("larghissimo", 20, 24),
    ("adagissimo", 24, 40),
    ("grave", 25, 45),
    ("largo", 40, 60),
    ("lento", 45, 60),
    ("larghetto", 60, 66),
    ("adagio", 66, 76),
    ("adagietto", 70, 80),
    ("andantino", 80, 108),
    ("andante", 76, 108),
    ("moderato", 108, 120),
    ("allegretto", 112, 120),
    ("allegro", 120, 156),
    ("vivacissimo", 172, 176),
    ("allegrissimo", 172, 176),
    ("vivace", 156, 176),
    ("vivo", 156, 176),
    ("prestissimo", 200, 208),
    ("presto", 168, 200),
    ("marcia", 112, 120),
    # German
    ("sehr langsam", 40, 52),
    ("langsam", 52, 66),
    ("massig", 88, 112),
    ("gehend", 76, 100),
    ("bewegt", 100, 126),
    ("lebhaft", 132, 160),
    ("schnell", 144, 176),
    # French
    ("tres lent", 40, 52),
    ("lent", 52, 66),
    ("modere", 108, 120),
    ("anime", 120, 144),
    ("vif", 144, 168),
    ("tres vif", 168, 200),
    # English
    ("very slow", 40, 52),
    ("slowly", 52, 69),
    ("slow", 52, 69),
    ("moderately", 100, 120),
    ("moderate", 100, 120),
    ("brightly", 132, 160),
    ("lively", 132, 160),
    ("fast", 144, 176),
    ("very fast", 176, 208),
)

_BY_LENGTH = sorted(TERMS, key=lambda item: -len(item[0]))

#: Words that push a term to the edge of its range (away from moderato) or
#: back towards the middle of it.
_MORE = ("molto", "assai", "piu mosso", "sehr", "tres", "very")
_LESS = ("ma non troppo", "non troppo", "un poco", "poco", "quasi", "meno mosso")
#: Words that return to a tempo the score already has.
_RETURN_FIRST = re.compile(r"^(tempo\s*(i|1|primo)|tempo\s+primo)\b")
_RETURN_LAST = re.compile(r"^(a\s+tempo|tempo)$")
_MIDDLE = 112

#: The gradual tempo changes of MuseScore's Tempo palette: each word a page
#: writes for one (lower case, without its full stop) -> MuseScore's
#: ``tempoChangeType`` and the words the palette prints for it.
CHANGES: dict[str, tuple[str, str]] = {
    "rit": ("ritardando", "rit."), "ritard": ("ritardando", "rit."),
    "ritardando": ("ritardando", "rit."),
    "rall": ("rallentando", "rall."), "rallent": ("rallentando", "rall."),
    "rallentando": ("rallentando", "rall."),
    "accel": ("accelerando", "accel."), "accelerando": ("accelerando", "accel."),
    "allarg": ("allargando", "allarg."), "allargando": ("allargando", "allarg."),
    "string": ("stringendo", "string."), "stringendo": ("stringendo", "string."),
    "smorz": ("smorzando", "smorz."), "smorzando": ("smorzando", "smorz."),
    "sost": ("sostenuto", "sost."), "sostenuto": ("sostenuto", "sost."),
    "calando": ("calando", "calando"), "lentando": ("lentando", "lentando"),
    "morendo": ("morendo", "morendo"), "precipitando": ("precipitando", "precipitando"),
}
#: Words that may stand before a tempo change without making it another thing:
#: "poco rit.", "molto rall.", "poco a poco accel.".
_CHANGE_QUALIFIERS = ("poco", "a", "molto", "un", "piu", "sempre", "assai", "subito")


@dataclass(frozen=True)
class TempoGuess:
    """The metronome mark a tempo word gives, and why."""

    bpm: int
    term: str
    low: int
    high: int

    def as_dict(self) -> dict:
        return {"bpm": self.bpm, "term": self.term, "range": [self.low, self.high]}


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.replace("ß", "ss"))
    folded = folded.encode("ascii", "ignore").decode().lower()
    folded = re.sub(r"[^a-z0-9 ]+", " ", folded)
    return " ".join(folded.split())


def snap(bpm: float) -> int:
    """The metronome mark nearest ``bpm``; off the metronome's scale, ``bpm`` rounded.

    Larghissimo's 20 to 24 and Prestissimo's top lie beyond a metronome's 40
    and 208, and the nearest mark would put them outside their own range.
    """
    if bpm < MAELZEL[0] or bpm > MAELZEL[-1]:
        return round(bpm)
    return min(MAELZEL, key=lambda mark: (abs(mark - bpm), mark))


def standard_bpm(text: str | None) -> TempoGuess | None:
    """The standard mark for a tempo word, or None if the words name no tempo.

    A term is matched as whole words anywhere in the text, so "Allegro con
    brio" is an Allegro and "Andante sostenuto" an Andante sostenuto. "molto"
    or "assai" take the far end of the range, "ma non troppo" or "poco" the
    near end; otherwise the middle.
    """
    if not text:
        return None
    plain = f" {_plain(text)} "
    for term, low, high in _BY_LENGTH:
        if f" {term} " not in plain:
            continue
        middle = (low + high) / 2
        rest = plain.replace(f" {term} ", " ")
        fast = middle >= _MIDDLE
        if any(f" {word} " in rest for word in _MORE):
            target = high if fast else low
            middle = (middle + target) / 2
        elif any(f" {word} " in rest for word in _LESS):
            target = low if fast else high
            middle = (middle + target) / 2
        return TempoGuess(bpm=snap(middle), term=term, low=low, high=high)
    return None


@dataclass(frozen=True)
class TempoChange:
    """A gradual tempo change a page's words name: MuseScore's type and the words."""

    kind: str        # MuseScore's tempoChangeType: "ritardando", "rallentando" ...
    words: str       # as the page prints them, without a trailing run of dashes
    palette: str     # the words MuseScore's palette prints: "rit.", "rall." ...


def tempo_change(text: str | None) -> TempoChange | None:
    """The gradual tempo change words name, or None.

    The first word after any "poco", "molto" or "un poco" must be one of
    :data:`CHANGES`: "rit.", "poco rall.", "RIT.", "accel. poco a poco" and
    "rit. e dim." are changes; "a tempo", "Andante sostenuto" and "ritenuto"
    (held back at once, not little by little) are not. The dashes a page draws
    after the words are the line's, so they are not part of the words.
    """
    if not text:
        return None
    tokens = text.replace("\u2026", "...").split()
    while tokens and not tokens[-1].strip("-\u2013\u2014_."):
        tokens.pop()                    # "- - -", ". . .": the line's dashes
    if tokens:
        tokens[-1] = re.sub(r"[-\u2013\u2014_]+$", "", tokens[-1])
        tokens[-1] = re.sub(r"\.{2,}$", ".", tokens[-1])
    words = " ".join(tokens)
    plain = _plain(words).split()
    while plain and plain[0] in _CHANGE_QUALIFIERS:
        plain = plain[1:]
    if not plain or plain[0] not in CHANGES:
        return None
    kind, palette = CHANGES[plain[0]]
    return TempoChange(kind=kind, words=words, palette=palette)


def names_a_tempo(text: str | None) -> bool:
    """Whether words are a tempo heading: they start with a tempo term or a return.

    "Allegro moderato", "Poco lento", "a tempo" and "Tempo I" are; "dolce
    allegro" (a character first) and "rit." are not.
    """
    if not text or returns_to(text):
        return bool(text)
    guess = standard_bpm(text)
    if guess is None:
        return False
    # folded as the terms are: "Très lent", "Animé" and "Mäßig" start with theirs
    first = _plain(text).split(" ", 1)[0]
    return first in guess.term.split() or first in ("molto", "poco", "un", "piu")


def returns_to(text: str | None) -> str | None:
    """``"first"`` for "Tempo I", ``"last"`` for "a tempo", otherwise None."""
    if not text:
        return None
    plain = _plain(text)
    if _RETURN_FIRST.match(plain):
        return "first"
    if _RETURN_LAST.match(plain):
        return "last"
    return None


def beat_of(beats: str, beat_type: int) -> tuple[str, int]:
    """The note value a metronome mark counts in a metre, and its dots.

    A compound metre (6/8, 9/8, 12/8, 6/16 ...) is felt in dotted beats; any
    other in the note its lower number names: a quarter in 3/4, a half in 2/2.
    """
    names = {1: "whole", 2: "half", 4: "quarter", 8: "eighth", 16: "16th", 32: "32nd"}
    try:
        top = sum(int(part) for part in str(beats).split("+"))
    except ValueError:
        top = 0
    if beat_type in (8, 16, 32) and top % 3 == 0 and top > 3:
        return names.get(beat_type // 2, "quarter"), 1
    return names.get(beat_type, "quarter"), 0


def quarters_per_minute(bpm: float, beat_unit: str, dots: int = 0) -> float:
    """The same tempo counted in quarter notes, as MusicXML's ``<sound tempo>`` wants."""
    whole = {"whole": 4.0, "half": 2.0, "quarter": 1.0, "eighth": 0.5, "16th": 0.25,
             "32nd": 0.125}.get(beat_unit, 1.0)
    added = whole
    for _ in range(dots):
        added /= 2
        whole += added
    return bpm * whole


__all__ = ["MAELZEL", "TERMS", "TempoGuess", "beat_of", "quarters_per_minute",
           "returns_to", "snap", "standard_bpm"]

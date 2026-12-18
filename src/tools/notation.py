"""Turn a line of compact measure notation into canonical events.

Entering a full score through JSON event objects is possible and slow: a bar of
eight notes with a slur and a tuplet is a page of nesting, and the duration
arithmetic disappears into it. This tool takes the same bar as
``{3:2 e6:1/8 d6:1/8 e6:1/8} d6:1/8( c#6:1/8)`` and hands back the events the
patch tools want, with the total duration so the client can see the bar add up
before it sends anything.

The grammar is documented in :mod:`src.score.notation` and in docs/NOTATION.md.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from ..score.notation import NotationError, measure_content
from .common import READ_ONLY

MAX_NOTATION_LENGTH = 4000
MAX_VOICE = 4


def setup_notation_tools(mcp: Any) -> None:
    @mcp.tool(title="Parse compact measure notation", annotations=READ_ONLY)
    async def parse_measure_notation(
        notation: str,
        key_fifths: int = 0,
        staff: int = 1,
        voice: int = 1,
        event_id_prefix: str = "m",
        expected_duration: str | None = None,
    ) -> dict[str, Any]:
        """Parse one voice of one measure and return canonical events.

        ``PITCHES:DURATION[FLAGS]`` per token, durations as fractions of a whole
        note with dots written into the fraction, ``{3:2 ...}`` for tuplets,
        commas for a chord. Flags: ``> ^ ! _`` articulations, ``~ +`` tie start
        and stop, ``( )`` slur, ``F`` fermata, ``T`` trill, ``P`` tremolo,
        ``G g`` grace note slashed and unslashed, ``%`` force the accidental,
        ``u d`` force the stem, ``v b`` up-bow and down-bow, ``H`` natural
        harmonic. An unknown flag is an error, not a shrug. A tie written
        after a pitch inside a chord - ``e4,c5~`` - belongs to that pitch
        alone, which is how a chord that holds one note and moves the others
        is notated.

        ``key_fifths`` is the part's **written** key signature, and it matters:
        MusicXML pitch is absolute, so an unmarked F in a two-sharp part is F
        sharp only if the key is applied when the text is read. Pass the number
        of sharps (positive) or flats (negative) the part prints.

        ``expected_duration`` - ``"2/4"``, ``"1/2"``, anything a fraction reads -
        turns the tool into a check: ``fills_measure`` says whether the tokens
        add up to it. A bar that does not add up is the most common transcription
        error and the cheapest one to catch here.

        For a second voice on the same staff, call again with ``voice=2`` and
        concatenate the event lists.

        A chord symbol is written where it starts, in lead-sheet spelling:
        ``[Cm7] c4:1/2 [F7/A] a3:1/2``. Symbols come back under ``harmonies``,
        ready for ``upsert_harmony``. ``get_score_notation`` and
        ``read_score_file_notation`` write existing measures back in this same
        notation.
        """
        if not notation.strip():
            raise ValueError("notation is empty")
        if len(notation) > MAX_NOTATION_LENGTH:
            raise ValueError(
                f"notation is {len(notation)} characters; the limit is "
                f"{MAX_NOTATION_LENGTH} - one measure of one voice at a time"
            )
        if staff < 1 or voice < 1:
            raise ValueError("staff and voice are one-based")
        if voice > MAX_VOICE:
            raise ValueError(f"voice must be 1-{MAX_VOICE}")
        if not -7 <= key_fifths <= 7:
            raise ValueError("key_fifths must be between -7 and 7")
        try:
            events, harmonies = measure_content(notation, event_id_prefix, staff=staff,
                                                voice=voice, key_fifths=key_fifths)
        except NotationError as exc:
            raise ValueError(f"cannot read notation: {exc}") from exc

        total = sum((Fraction(event.duration) for event in events
                     if event.grace is None), Fraction(0))
        result: dict[str, Any] = {
            "notation": notation,
            "events": [event.model_dump(mode="json", exclude_none=True)
                       for event in events],
            "event_count": len(events),
            "harmonies": [harmony.model_dump(mode="json", exclude_none=True)
                          for harmony in harmonies],
            "grace_count": sum(1 for event in events if event.grace),
            "total_duration": f"{total.numerator}/{total.denominator}",
        }
        if expected_duration is not None:
            try:
                wanted = Fraction(expected_duration)
            except (ValueError, ZeroDivisionError) as exc:
                raise ValueError(
                    f"expected_duration {expected_duration!r} is not a fraction"
                ) from exc
            result["expected_duration"] = (
                f"{wanted.numerator}/{wanted.denominator}"
            )
            result["fills_measure"] = total == wanted
            if total != wanted:
                short = wanted - total
                result["short_by"] = f"{short.numerator}/{short.denominator}"
        return result

from __future__ import annotations

from src.instruments import PartTemplate
from src.models import PartGroupSpec, ScoreSpec
from src.score.initializer import build_initialized_score, parse_time_signature


def test_parse_additive_time_signature() -> None:
    meter = parse_time_signature("3+2/8")
    assert meter.beats == "3+2"
    assert meter.beat_type == 8


def test_full_score_initializer_numbers_duplicates_and_preserves_order() -> None:
    templates = [
        PartTemplate(instrument="piccolo"),
        PartTemplate(instrument="flute"),
        PartTemplate(instrument="flute"),
        PartTemplate(instrument="oboe"),
        PartTemplate(instrument="oboe"),
        PartTemplate(instrument="bb-clarinet"),
        PartTemplate(instrument="bb-clarinet"),
        PartTemplate(instrument="bassoon"),
        PartTemplate(instrument="bassoon"),
        PartTemplate(instrument="horn"),
        PartTemplate(instrument="horn"),
        PartTemplate(instrument="horn"),
        PartTemplate(instrument="horn"),
        PartTemplate(instrument="bb-trumpet"),
        PartTemplate(instrument="bb-trumpet"),
        PartTemplate(instrument="bb-trumpet"),
        PartTemplate(instrument="trombone"),
        PartTemplate(instrument="trombone"),
        PartTemplate(instrument="bass-trombone"),
        PartTemplate(instrument="tuba"),
        PartTemplate(instrument="timpani"),
        PartTemplate(instrument="percussion"),
        PartTemplate(instrument="violin"),
        PartTemplate(instrument="violin"),
        PartTemplate(instrument="viola"),
        PartTemplate(instrument="violoncello"),
        PartTemplate(instrument="contrabass"),
    ]
    score = build_initialized_score(
        title="Generic orchestra",
        measures=12,
        first_measure_number=7,
        time_signature="2/4",
        key_fifths=1,
        parts=templates,
    )

    assert len(score.parts) == len(templates)
    assert len({part.id for part in score.parts}) == len(templates)
    assert score.parts[1].name == "Flute 1"
    assert score.parts[2].name == "Flute 2"
    assert score.parts[9].name == "Horn in F 1"
    assert score.parts[12].name == "Horn in F 4"
    assert score.parts[21].percussion
    assert score.parts[21].midi_channel == 10
    assert score.parts[5].transpose.total_chromatic() == -2
    assert score.parts[-1].transpose.total_chromatic() == -12
    assert [m.number for m in score.parts[0].measures] == list(range(7, 19))
    assert all(len(part.measures) == 12 for part in score.parts)
    assert [part.score_order for part in score.parts] == list(range(len(score.parts)))


def test_initializer_result_accepts_generic_part_groups() -> None:
    score = build_initialized_score(
        title="Grouped score",
        measures=1,
        parts=[
            PartTemplate(instrument="flute"),
            PartTemplate(instrument="oboe"),
            PartTemplate(instrument="piano"),
        ],
    )
    score.part_groups = [
        PartGroupSpec(
            id="winds",
            name="Woodwinds",
            symbol="bracket",
            part_ids=[score.parts[0].id, score.parts[1].id],
        )
    ]
    validated = ScoreSpec.model_validate(score.model_dump(mode="python"))
    assert validated.part_groups[0].part_ids == [score.parts[0].id, score.parts[1].id]
    assert validated.summary()["staves"] == 4


def test_a_concert_pitch_score_gives_transposing_parts_their_written_key() -> None:
    """A pitch is the note its part prints, so its key is the part's own.

    Given the concert key, a B-flat clarinet in F major would read its written
    G major line against F major: every unmarked F, which the part plays as
    F sharp, would come out F and sound E flat.
    """
    score = build_initialized_score(
        title="Concert", measures=1, key_fifths=-1, concert_pitch=True,
        parts=[PartTemplate(instrument="bb-clarinet"), PartTemplate(instrument="horn"),
               PartTemplate(instrument="flute")],
    )
    assert score.concert_pitch is True
    assert score.default_key.fifths == -1
    assert [part.default_key.fifths for part in score.parts] == [1, 0, -1]

"""Measure identity: labels, stable ids, physical indexes, and patch addressing."""

from __future__ import annotations

import pytest

from src.errors import ScoreValidationError
from src.models import (
    MeasureSpec,
    PartSpec,
    ScorePatch,
    ScoreSpec,
    normalize_measure_identity,
)
from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import score_from_musicxml
from tests.conftest import note


def _labelled(labels: list[tuple[int, str | None]], *, restarts: bool = False) -> ScoreSpec:
    measures = [
        MeasureSpec(number=number, display_number=label) for number, label in labels
    ]
    score = ScoreSpec(
        title="Numbering",
        document_id="numbering",
        measure_numbering_restarts=restarts,
        parts=[
            PartSpec(id="P1", name="Flute", measures=[m.model_copy(deep=True) for m in measures]),
            PartSpec(id="P2", name="Oboe", measures=[m.model_copy(deep=True) for m in measures]),
        ],
    )
    return normalize_measure_identity(score)


def test_pickup_measure_zero_is_addressable() -> None:
    score = _labelled([(0, "0"), (1, None), (2, None)])
    assert score.measure_labels() == ["0", "1", "2"]
    assert score.resolve_measure_index(number=0) == 1
    assert score.resolve_measure_index(display_number="0") == 1


def test_split_measure_one_then_one_a() -> None:
    score = _labelled([(1, "1"), (1, "1a"), (2, "2")])
    assert score.measure_labels() == ["1", "1a", "2"]
    assert score.resolve_measure_index(display_number="1a") == 2
    assert score.resolve_measure_index(physical_index=3) == 3
    # A bare numeric address is ambiguous and must be refused, not guessed.
    with pytest.raises(ValueError, match="ambiguous"):
        score.resolve_measure_index(number=1)


def test_non_numeric_suffix_label() -> None:
    score = _labelled([(41, "41"), (42, "42A"), (42, "42B")])
    assert score.measure_labels() == ["41", "42A", "42B"]
    assert score.resolve_measure_index(display_number="42B") == 3
    with pytest.raises(ValueError, match="ambiguous"):
        score.resolve_measure_index(number=42)


def test_restarted_numbering_requires_the_explicit_flag() -> None:
    with pytest.raises(ValueError, match="measure_numbering_restarts"):
        _labelled([(1, "1"), (2, "2"), (1, "1"), (2, "2")])
    score = _labelled([(1, "1"), (2, "2"), (1, "1"), (2, "2")], restarts=True)
    assert score.measure_labels() == ["1", "2", "1", "2"]
    assert score.resolve_measure_index(physical_index=3) == 3


def test_stable_ids_are_shared_across_parts_and_unique() -> None:
    score = _labelled([(1, None), (1, "1a"), (2, None)])
    first = [m.stable_id for m in score.parts[0].measures]
    second = [m.stable_id for m in score.parts[1].measures]
    assert first == second
    assert len(set(first)) == 3
    assert score.resolve_measure_index(stable_id=first[1]) == 2


def test_measure_identity_survives_musicxml_round_trip() -> None:
    score = _labelled([(0, "0"), (1, "1"), (1, "1a"), (2, "2")])
    score.parts[0].measures[0].implicit = True
    score.parts[1].measures[0].implicit = True
    reimported = score_from_musicxml(score_to_musicxml(score))
    assert reimported.measure_labels() == ["0", "1", "1a", "2"]
    assert [m.number for m in reimported.measure_grid()] == [0, 1, 1, 2]
    assert reimported.measure_grid()[0].implicit is True


def test_restarted_numbering_round_trips_and_sets_the_flag() -> None:
    score = _labelled([(1, "1"), (2, "2"), (1, "1"), (2, "2")], restarts=True)
    reimported = score_from_musicxml(score_to_musicxml(score))
    assert reimported.measure_numbering_restarts is True
    assert [m.number for m in reimported.measure_grid()] == [1, 2, 1, 2]


def test_restarted_numbering_keeps_each_bars_own_notes() -> None:
    """After a section break the score has two bars "1" and two bars "2". Each
    keeps its own notes, in every part - the second "2" is not the first again."""
    from src.score.notation import measure_events

    def part(part_id: str, octave: int) -> PartSpec:
        return PartSpec(id=part_id, name=part_id, measures=[
            MeasureSpec(number=number, display_number=label,
                        events=measure_events(f"{letter}{octave}:1/1", f"{part_id}{index}"))
            for index, (number, label, letter) in enumerate(
                [(1, "1", "c"), (2, "2", "d"), (1, "1", "e"), (2, "2", "f")])])

    score = ScoreSpec(title="Numbering", document_id="numbering",
                      measure_numbering_restarts=True,
                      parts=[part("P1", 5), part("P2", 4)])
    reimported = score_from_musicxml(score_to_musicxml(score))
    for imported in reimported.parts:
        assert [m.events[0].pitches[0].step for m in imported.measures] == ["C", "D", "E", "F"]


def test_duplicate_stable_ids_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate measure stable_id"):
        PartSpec(
            id="P1",
            name="Flute",
            measures=[
                MeasureSpec(number=1, stable_id="m-1"),
                MeasureSpec(number=2, stable_id="m-1"),
            ],
        )


def test_repeated_printed_label_needs_the_restart_flag() -> None:
    measures = [
        MeasureSpec(number=1, display_number="1"),
        MeasureSpec(number=1, display_number="1"),
    ]
    with pytest.raises(ValueError, match="repeats a printed measure label"):
        ScoreSpec(
            title="Repeat",
            parts=[PartSpec(id="P1", name="Flute", measures=measures)],
        )
    allowed = ScoreSpec(
        title="Repeat",
        measure_numbering_restarts=True,
        parts=[PartSpec(id="P1", name="Flute", measures=measures)],
    )
    assert allowed.measure_labels() == ["1", "1"]


def test_parts_must_share_the_same_measure_grid() -> None:
    with pytest.raises(ValueError, match="same ordered measure numbers and labels"):
        ScoreSpec(
            title="Mismatch",
            parts=[
                PartSpec(id="P1", name="A", measures=[MeasureSpec(number=1)]),
                PartSpec(id="P2", name="B", measures=[MeasureSpec(number=2)]),
            ],
        )


# ------------------------------------------------------------------- patching
def _stored(workspace, labels):
    score = _labelled(labels)
    return workspace.create_from_spec(score)


def test_patch_addresses_split_measures_deterministically(workspace) -> None:
    created = _stored(workspace, [(1, "1"), (1, "1a"), (2, "2")])
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": "P1",
                    "measure_display_number": "1a",
                    "event": note("x1", "C", 5).model_dump(mode="json"),
                }
            ],
        }
    )
    updated, _, committed = workspace.apply_patch(created.document_id, patch)
    assert committed
    assert [len(m.events) for m in updated.parts[0].measures] == [0, 1, 0]


def test_patch_with_ambiguous_measure_number_is_rejected(workspace) -> None:
    created = _stored(workspace, [(1, "1"), (1, "1a")])
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": "P1",
                    "measure_number": 1,
                    "event": note("x1", "C", 5).model_dump(mode="json"),
                }
            ],
        }
    )
    with pytest.raises(ScoreValidationError, match="ambiguous"):
        workspace.apply_patch(created.document_id, patch)


def test_patch_by_stable_id_and_physical_index(workspace) -> None:
    created = _stored(workspace, [(1, "1"), (1, "1a"), (2, "2")])
    stable = created.parts[0].measures[1].stable_id
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "upsert_event",
                    "part_id": "P1",
                    "measure_stable_id": stable,
                    "event": note("s1", "D", 5).model_dump(mode="json"),
                },
                {
                    "op": "upsert_event",
                    "part_id": "P2",
                    "measure_index": 3,
                    "event": note("s2", "E", 5).model_dump(mode="json"),
                },
            ],
        }
    )
    updated, _, committed = workspace.apply_patch(created.document_id, patch)
    assert committed
    assert [len(m.events) for m in updated.parts[0].measures] == [0, 1, 0]
    assert [len(m.events) for m in updated.parts[1].measures] == [0, 0, 1]


def test_patch_requires_exactly_one_measure_address() -> None:
    with pytest.raises(ValueError, match="exactly one of measure_number"):
        ScorePatch.model_validate(
            {
                "operations": [
                    {"op": "delete_event", "part_id": "P1", "event_id": "x"}
                ]
            }
        )


def test_renumber_measures_rewrites_labels(workspace) -> None:
    created = _stored(workspace, [(1, "1"), (2, "2"), (3, "3")])
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "renumber_measures",
                    "start_index": 2,
                    "first_number": 1,
                    "labels": ["1", "1a"],
                    "allow_restart": True,
                }
            ],
        }
    )
    updated, _, committed = workspace.apply_patch(created.document_id, patch)
    assert committed
    assert updated.measure_labels() == ["1", "1", "1a"]
    assert updated.measure_numbering_restarts is True


def test_insert_measures_renumbers_the_tail(workspace) -> None:
    created = _stored(workspace, [(1, "1"), (2, "2")])
    patch = ScorePatch.model_validate(
        {
            "expected_revision": created.revision,
            "operations": [
                {
                    "op": "insert_measures",
                    "measure_index": 2,
                    "measures_by_part": {
                        "P1": [{"number": 2}],
                        "P2": [{"number": 2}],
                    },
                }
            ],
        }
    )
    updated, _, committed = workspace.apply_patch(created.document_id, patch)
    assert committed
    assert [m.number for m in updated.measure_grid()] == [1, 2, 3]

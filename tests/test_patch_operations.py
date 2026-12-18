"""Every canonical patch operation, applied against the real workspace."""

from __future__ import annotations

import pytest

from src.errors import ScoreValidationError
from src.models import (
    ClefSpec,
    DirectionSpec,
    FiguredBassItemSpec,
    FiguredBassSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    KeySignatureSpec,
    MeasureSpec,
    PartSpec,
    ScorePatch,
    StaffSpec,
    TimeSignatureSpec,
)
from src.score.workspace import ScoreWorkspace
from tests.conftest import build_score, note, rest


def seed(workspace: ScoreWorkspace, *, measures: int = 3, document_id: str = "ops"):
    return workspace.create_from_spec(
        build_score(
            instruments=["flute", "piano"], measures=measures, document_id=document_id
        )
    )


def apply(workspace: ScoreWorkspace, document_id: str, operations: list[dict], **kwargs):
    current = workspace.load(document_id)
    patch = ScorePatch.model_validate(
        {"expected_revision": current.revision, "operations": operations, **kwargs}
    )
    return workspace.apply_patch(document_id, patch)


# ----------------------------------------------------------------- metadata
def test_set_metadata_updates_fields_and_free_form_metadata(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "set_metadata",
                "fields": {
                    "subtitle": "A subtitle",
                    "composer": "Anon",
                    "source_page": 12,
                },
            }
        ],
    )
    assert updated.subtitle == "A subtitle"
    assert updated.composer == "Anon"
    assert updated.metadata["source_page"] == 12


def test_set_metadata_cannot_touch_protected_fields(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="protected fields"):
        apply(workspace, "ops", [{"op": "set_metadata", "fields": {"revision": 99}}])
    with pytest.raises(ScoreValidationError, match="protected fields"):
        apply(workspace, "ops", [{"op": "set_metadata", "fields": {"parts": []}}])


# --------------------------------------------------------------------- parts
def test_add_part_aligns_the_measure_grid(workspace) -> None:
    seed(workspace)
    new_part = PartSpec(id="P3", name="Oboe", musescore_instrument_id="oboe")
    updated, _, _ = apply(
        workspace, "ops", [{"op": "add_part", "part": new_part.model_dump(mode="json")}]
    )
    assert [part.id for part in updated.parts] == ["P1-flute", "P2-piano", "P3"]
    assert len(updated.parts[2].measures) == 3
    assert [m.stable_id for m in updated.parts[2].measures] == [
        m.stable_id for m in updated.parts[0].measures
    ]


def test_add_part_with_a_mismatched_grid_is_refused(workspace) -> None:
    seed(workspace)
    part = PartSpec(id="P3", name="Oboe", measures=[MeasureSpec(number=7)])
    with pytest.raises(ScoreValidationError, match="same measure numbers and labels"):
        apply(workspace, "ops", [{"op": "add_part", "part": part.model_dump(mode="json")}])


def test_add_duplicate_part_is_refused(workspace) -> None:
    seed(workspace)
    part = PartSpec(id="P1-flute", name="Copy")
    with pytest.raises(ScoreValidationError, match="already exists"):
        apply(workspace, "ops", [{"op": "add_part", "part": part.model_dump(mode="json")}])


def test_replace_part_keeps_the_identifier(workspace) -> None:
    seed(workspace)
    replacement = PartSpec(
        id="P1-flute",
        name="Oboe",
        musescore_instrument_id="oboe",
        staff_details=[StaffSpec(number=1, visible=False)],
    )
    updated, _, _ = apply(
        workspace,
        "ops",
        [{"op": "replace_part", "part_id": "P1-flute", "part": replacement.model_dump(mode="json")}],
    )
    assert updated.parts[0].name == "Oboe"
    assert updated.parts[0].staff_details[0].visible is False


def test_replace_part_cannot_rename_the_identifier(workspace) -> None:
    seed(workspace)
    replacement = PartSpec(id="different", name="Oboe")
    with pytest.raises(ScoreValidationError, match="cannot change the part id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "replace_part",
                    "part_id": "P1-flute",
                    "part": replacement.model_dump(mode="json"),
                }
            ],
        )


def test_replace_unknown_part_is_refused(workspace) -> None:
    seed(workspace)
    part = PartSpec(id="nope", name="X")
    with pytest.raises(ScoreValidationError, match="Unknown part id"):
        apply(
            workspace,
            "ops",
            [{"op": "replace_part", "part_id": "nope", "part": part.model_dump(mode="json")}],
        )


def test_delete_part_cleans_up_part_groups(workspace) -> None:
    score = build_score(instruments=["flute", "oboe", "piano"], measures=2, document_id="grp")
    from src.models import PartGroupSpec

    score.part_groups = [
        PartGroupSpec(id="g1", name="Winds", part_ids=[score.parts[0].id, score.parts[1].id])
    ]
    workspace.create_from_spec(score)
    updated, _, _ = apply(
        workspace, "grp", [{"op": "delete_part", "part_id": score.parts[1].id}]
    )
    assert [part.id for part in updated.parts] == [score.parts[0].id, score.parts[2].id]
    assert updated.part_groups[0].part_ids == [score.parts[0].id]


def test_delete_last_part_is_refused(workspace) -> None:
    workspace.create_from_spec(
        build_score(instruments=["flute"], measures=1, document_id="single")
    )
    with pytest.raises(ScoreValidationError, match="at least one part"):
        apply(workspace, "single", [{"op": "delete_part", "part_id": "P1-flute"}])


def test_delete_unknown_part_is_refused(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="Unknown part id"):
        apply(workspace, "ops", [{"op": "delete_part", "part_id": "absent"}])


# ------------------------------------------------------------------ measures
def test_append_measures_extends_every_part(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "append_measures",
                "measures_by_part": {
                    "P1-flute": [{"number": 4}, {"number": 5}],
                    "P2-piano": [{"number": 4}, {"number": 5}],
                },
            }
        ],
    )
    assert [m.number for m in updated.measure_grid()] == [1, 2, 3, 4, 5]
    assert all(len(part.measures) == 5 for part in updated.parts)


def test_append_measures_rejects_misaligned_numbers(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="align across all parts"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "append_measures",
                    "measures_by_part": {
                        "P1-flute": [{"number": 4}],
                        "P2-piano": [{"number": 5}],
                    },
                }
            ],
        )


def test_append_measures_requires_a_non_empty_list(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="at least one measure"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "append_measures",
                    "measures_by_part": {"P1-flute": [], "P2-piano": []},
                }
            ],
        )


def test_append_measures_allows_a_split_label(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "append_measures",
                "measures_by_part": {
                    "P1-flute": [{"number": 3, "display_number": "3a"}],
                    "P2-piano": [{"number": 3, "display_number": "3a"}],
                },
            }
        ],
    )
    assert updated.measure_labels() == ["1", "2", "3", "3a"]


def test_delete_measure_renumbers_or_preserves(workspace) -> None:
    seed(workspace, measures=4)
    updated, _, _ = apply(
        workspace, "ops", [{"op": "delete_measure", "measure_number": 2}]
    )
    assert [m.number for m in updated.measure_grid()] == [1, 2, 3]
    kept, _, _ = apply(
        workspace,
        "ops",
        [{"op": "delete_measure", "measure_number": 1, "renumber_following": False}],
    )
    assert [m.number for m in kept.measure_grid()] == [2, 3]


def test_insert_measures_requires_every_part(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="every part"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "insert_measures",
                    "measure_index": 1,
                    "measures_by_part": {"P1-flute": [{"number": 1}]},
                }
            ],
        )


def test_insert_measures_can_skip_renumbering(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "insert_measures",
                "measure_index": 1,
                "renumber_following": False,
                "measures_by_part": {
                    "P1-flute": [{"number": 0, "display_number": "0", "implicit": True}],
                    "P2-piano": [{"number": 0, "display_number": "0", "implicit": True}],
                },
            }
        ],
    )
    assert updated.measure_labels() == ["0", "1", "2", "3"]
    assert updated.measure_grid()[0].implicit is True


def test_renumber_measures_without_labels_follows_the_numbers(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace, "ops", [{"op": "renumber_measures", "start_index": 1, "first_number": 10}]
    )
    assert [m.number for m in updated.measure_grid()] == [10, 11, 12]


def test_renumber_measures_rejects_a_bad_label_count(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="cover every measure"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "renumber_measures",
                    "start_index": 1,
                    "first_number": 1,
                    "labels": ["1"],
                }
            ],
        )


def test_renumber_measures_rejects_an_out_of_range_start(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="beyond the score"):
        apply(
            workspace,
            "ops",
            [{"op": "renumber_measures", "start_index": 9, "first_number": 1}],
        )


def test_set_measure_fields_updates_attributes(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "set_measure_fields",
                "part_id": "P1-flute",
                "measure_number": 2,
                "fields": {
                    "time": TimeSignatureSpec(beats="3", beat_type=4).model_dump(mode="json"),
                    "key": KeySignatureSpec(fifths=2).model_dump(mode="json"),
                    "clefs": [ClefSpec(sign="F", line=4, staff=1).model_dump(mode="json")],
                    "print_new_system": True,
                    "multiple_rest": 2,
                },
            }
        ],
    )
    measure = updated.parts[0].measures[1]
    assert measure.time is not None and measure.time.beats == "3"
    assert measure.key is not None and measure.key.fifths == 2
    assert measure.clefs[0].sign == "F"
    assert measure.print_new_system is True
    assert measure.multiple_rest == 2


def test_set_measure_fields_cannot_change_identity_or_content(workspace) -> None:
    seed(workspace)
    for field in ("number", "stable_id", "display_number", "events"):
        with pytest.raises(ScoreValidationError, match="cannot modify"):
            apply(
                workspace,
                "ops",
                [
                    {
                        "op": "set_measure_fields",
                        "part_id": "P1-flute",
                        "measure_number": 1,
                        "fields": {field: 5 if field == "number" else "x"},
                    }
                ],
            )


def test_replace_measure_must_keep_the_addressed_identity(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="keep the addressed measure"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "replace_measure",
                    "part_id": "P1-flute",
                    "measure_number": 1,
                    "measure": {"number": 2},
                }
            ],
        )


def test_addressing_a_measure_beyond_the_part_is_refused(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="no measure"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "upsert_event",
                    "part_id": "P1-flute",
                    "measure_index": 9,
                    "event": note("x", "C", 5).model_dump(mode="json"),
                }
            ],
        )


# -------------------------------------------------------------------- events
def test_upsert_event_inserts_then_replaces(workspace) -> None:
    seed(workspace)
    first, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_event",
                "part_id": "P1-flute",
                "measure_number": 1,
                "event": note("n1", "C", 5, duration="1/4").model_dump(mode="json"),
            }
        ],
    )
    assert first.parts[0].measures[0].events[0].pitches[0].step == "C"
    second, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_event",
                "part_id": "P1-flute",
                "measure_number": 1,
                "event": note("n1", "D", 5, duration="1/4").model_dump(mode="json"),
            }
        ],
    )
    assert len(second.parts[0].measures[0].events) == 1
    assert second.parts[0].measures[0].events[0].pitches[0].step == "D"


def test_events_are_sorted_by_staff_voice_and_offset(workspace) -> None:
    seed(workspace)
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_event",
                "part_id": "P2-piano",
                "measure_number": 1,
                "event": note("late", "C", 3, offset="1/2", duration="1/2", staff=2).model_dump(
                    mode="json"
                ),
            },
            {
                "op": "upsert_event",
                "part_id": "P2-piano",
                "measure_number": 1,
                "event": note("early", "C", 5, offset="0/1", duration="1/2", staff=1).model_dump(
                    mode="json"
                ),
            },
        ],
    )
    assert [event.id for event in updated.parts[1].measures[0].events] == ["early", "late"]


def test_delete_event_requires_a_known_identifier(workspace) -> None:
    seed(workspace)
    apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_event",
                "part_id": "P1-flute",
                "measure_number": 1,
                "event": note("n1", "C", 5).model_dump(mode="json"),
            }
        ],
    )
    updated, _, _ = apply(
        workspace,
        "ops",
        [{"op": "delete_event", "part_id": "P1-flute", "measure_number": 1, "event_id": "n1"}],
    )
    assert updated.parts[0].measures[0].events == []
    with pytest.raises(ScoreValidationError, match="Unknown event id"):
        apply(
            workspace,
            "ops",
            [{"op": "delete_event", "part_id": "P1-flute", "measure_number": 1, "event_id": "n1"}],
        )


# ---------------------------------------------------------------- directions
def test_direction_upsert_and_delete(workspace) -> None:
    seed(workspace)
    direction = DirectionSpec(id="d1", kind="dynamic", value="ff", offset="0/1")
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_direction",
                "part_id": "P1-flute",
                "measure_number": 1,
                "direction": direction.model_dump(mode="json"),
            }
        ],
    )
    assert updated.parts[0].measures[0].directions[0].value == "ff"
    changed = direction.model_copy(update={"value": "pp"})
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_direction",
                "part_id": "P1-flute",
                "measure_number": 1,
                "direction": changed.model_dump(mode="json"),
            }
        ],
    )
    assert len(updated.parts[0].measures[0].directions) == 1
    assert updated.parts[0].measures[0].directions[0].value == "pp"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "delete_direction",
                "part_id": "P1-flute",
                "measure_number": 1,
                "direction_id": "d1",
            }
        ],
    )
    assert updated.parts[0].measures[0].directions == []
    with pytest.raises(ScoreValidationError, match="Unknown direction id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "delete_direction",
                    "part_id": "P1-flute",
                    "measure_number": 1,
                    "direction_id": "d1",
                }
            ],
        )


# ----------------------------------------------------------------- harmonies
def test_harmony_upsert_and_delete(workspace) -> None:
    seed(workspace)
    harmony = HarmonySpec(id="h1", root_step="G", kind="dominant", kind_text="7")
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_harmony",
                "part_id": "P2-piano",
                "measure_number": 1,
                "harmony": harmony.model_dump(mode="json"),
            }
        ],
    )
    assert updated.parts[1].measures[0].harmonies[0].root_step == "G"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_harmony",
                "part_id": "P2-piano",
                "measure_number": 1,
                "harmony": harmony.model_copy(update={"root_step": "A"}).model_dump(mode="json"),
            }
        ],
    )
    assert len(updated.parts[1].measures[0].harmonies) == 1
    assert updated.parts[1].measures[0].harmonies[0].root_step == "A"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "delete_harmony",
                "part_id": "P2-piano",
                "measure_number": 1,
                "harmony_id": "h1",
            }
        ],
    )
    assert updated.parts[1].measures[0].harmonies == []
    with pytest.raises(ScoreValidationError, match="Unknown harmony id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "delete_harmony",
                    "part_id": "P2-piano",
                    "measure_number": 1,
                    "harmony_id": "h1",
                }
            ],
        )


# --------------------------------------------------------------- figured bass
def test_figured_bass_upsert_and_delete(workspace) -> None:
    seed(workspace)
    figure = FiguredBassSpec(
        id="f1", figures=[FiguredBassItemSpec(figure_number="6"), FiguredBassItemSpec(figure_number="4")]
    )
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_figured_bass",
                "part_id": "P2-piano",
                "measure_number": 1,
                "figured_bass": figure.model_dump(mode="json"),
            }
        ],
    )
    assert len(updated.parts[1].measures[0].figured_bass[0].figures) == 2
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_figured_bass",
                "part_id": "P2-piano",
                "measure_number": 1,
                "figured_bass": figure.model_copy(
                    update={"figures": [FiguredBassItemSpec(figure_number="5")]}
                ).model_dump(mode="json"),
            }
        ],
    )
    assert len(updated.parts[1].measures[0].figured_bass) == 1
    assert updated.parts[1].measures[0].figured_bass[0].figures[0].figure_number == "5"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "delete_figured_bass",
                "part_id": "P2-piano",
                "measure_number": 1,
                "figured_bass_id": "f1",
            }
        ],
    )
    assert updated.parts[1].measures[0].figured_bass == []
    with pytest.raises(ScoreValidationError, match="Unknown figured-bass id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "delete_figured_bass",
                    "part_id": "P2-piano",
                    "measure_number": 1,
                    "figured_bass_id": "f1",
                }
            ],
        )


# ----------------------------------------------------------- instrument change
def test_instrument_change_upsert_and_delete(workspace) -> None:
    seed(workspace)
    change = InstrumentChangeSpec(
        id="ic1", offset="0/1", staff=1, instrument_id="piccolo", instrument_name="Piccolo"
    )
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_instrument_change",
                "part_id": "P1-flute",
                "measure_number": 2,
                "instrument_change": change.model_dump(mode="json"),
            }
        ],
    )
    assert updated.parts[0].measures[1].instrument_changes[0].instrument_id == "piccolo"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "upsert_instrument_change",
                "part_id": "P1-flute",
                "measure_number": 2,
                "instrument_change": change.model_copy(
                    update={"instrument_id": "alto-flute"}
                ).model_dump(mode="json"),
            }
        ],
    )
    assert len(updated.parts[0].measures[1].instrument_changes) == 1
    assert updated.parts[0].measures[1].instrument_changes[0].instrument_id == "alto-flute"
    updated, _, _ = apply(
        workspace,
        "ops",
        [
            {
                "op": "delete_instrument_change",
                "part_id": "P1-flute",
                "measure_number": 2,
                "instrument_change_id": "ic1",
            }
        ],
    )
    assert updated.parts[0].measures[1].instrument_changes == []
    with pytest.raises(ScoreValidationError, match="Unknown instrument change id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "delete_instrument_change",
                    "part_id": "P1-flute",
                    "measure_number": 2,
                    "instrument_change_id": "ic1",
                }
            ],
        )


# ------------------------------------------------------------------- batching
def test_multiple_operations_commit_atomically(workspace) -> None:
    seed(workspace)
    updated, report, committed = apply(
        workspace,
        "ops",
        [
            {
                "op": "replace_measure",
                "part_id": "P1-flute",
                "measure_number": 1,
                "measure": {
                    "number": 1,
                    "events": [
                        note("a", "C", 5, duration="1/2").model_dump(mode="json"),
                        rest("b", offset="1/2", duration="1/2").model_dump(mode="json"),
                    ],
                },
            },
            {
                "op": "upsert_direction",
                "part_id": "P1-flute",
                "measure_number": 1,
                "direction": DirectionSpec(
                    id="d1", kind="words", value="solo", offset="0/1"
                ).model_dump(mode="json"),
            },
            {"op": "set_metadata", "fields": {"subtitle": "batched"}},
        ],
        strict_rhythm=True,
    )
    assert committed is True
    assert report.valid is True
    assert updated.subtitle == "batched"
    assert len(updated.parts[0].measures[0].events) == 2


def test_unknown_part_in_an_event_operation_is_refused(workspace) -> None:
    seed(workspace)
    with pytest.raises(ScoreValidationError, match="Unknown part id"):
        apply(
            workspace,
            "ops",
            [
                {
                    "op": "upsert_event",
                    "part_id": "absent",
                    "measure_number": 1,
                    "event": note("x", "C", 5).model_dump(mode="json"),
                }
            ],
        )


def test_workspace_create_helper_builds_a_single_part_score(workspace) -> None:
    score = workspace.create(
        title="Single",
        measures=4,
        first_measure_number=2,
        time_signature="3+2/8",
        key_fifths=-3,
        part_name="Clarinet",
        musescore_instrument_id="bb-clarinet",
        document_id="single-part",
    )
    assert score.default_time.beats == "3+2"
    assert score.default_key.fifths == -3
    assert [m.number for m in score.measure_grid()] == [2, 3, 4, 5]
    assert score.parts[0].musescore_instrument_id == "bb-clarinet"


def test_workspace_create_validates_its_bounds(workspace) -> None:
    with pytest.raises(ValueError, match="measures must be"):
        workspace.create(title="x", measures=0, document_id="bad1")
    with pytest.raises(ValueError, match="first_measure_number"):
        workspace.create(title="x", measures=1, first_measure_number=-1, document_id="bad2")
    with pytest.raises(ValueError, match="must not exceed"):
        workspace.create(
            title="x", measures=10, first_measure_number=99999, document_id="bad3"
        )
    with pytest.raises(ValueError, match="time_signature"):
        workspace.create(title="x", measures=1, time_signature="oops", document_id="bad4")


def test_creating_an_existing_document_is_refused(workspace) -> None:
    seed(workspace)
    with pytest.raises(FileExistsError):
        seed(workspace)


def test_subset_helper(workspace) -> None:
    seed(workspace, measures=6)
    subset = workspace.subset("ops", 2, 4)
    assert [m.number for m in subset.parts[0].measures] == [2, 3, 4]

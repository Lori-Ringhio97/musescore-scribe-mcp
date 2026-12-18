"""Atomic patch operations for canonical score documents.

Every measure-scoped operation carries a :class:`MeasureAddressMixin`. A patch
may address a measure by its numeric measure number, by its exact printed
label, by its stable id, or by its one-based physical index. Exactly one
address must be supplied, and an ambiguous numeric number is rejected rather
than silently resolved, so a patch can never edit the wrong half of a split
measure such as ``1``/``1a``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .score import (
    DirectionSpec,
    EventSpec,
    FiguredBassSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    MeasureSpec,
    PartSpec,
    ScoreSpec,
    StrictModel,
)


class MeasureAddressMixin(StrictModel):
    """One of four mutually exclusive ways of naming a measure."""

    measure_number: int | None = Field(default=None, ge=0)
    measure_display_number: str | None = Field(default=None, max_length=32)
    measure_stable_id: str | None = None
    measure_index: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_address(self) -> MeasureAddressMixin:
        provided = [
            value
            for value in (
                self.measure_number,
                self.measure_display_number,
                self.measure_stable_id,
                self.measure_index,
            )
            if value is not None
        ]
        if len(provided) != 1:
            raise ValueError(
                "supply exactly one of measure_number, measure_display_number, "
                "measure_stable_id, or measure_index"
            )
        return self

    def resolve_index(self, score: ScoreSpec) -> int:
        """Resolve this address against a score's shared measure grid."""
        return score.resolve_measure_index(
            number=self.measure_number,
            display_number=self.measure_display_number,
            stable_id=self.measure_stable_id,
            physical_index=self.measure_index,
        )

    def describe(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in {
                "measure_number": self.measure_number,
                "measure_display_number": self.measure_display_number,
                "measure_stable_id": self.measure_stable_id,
                "measure_index": self.measure_index,
            }.items()
            if value is not None
        }


class SetMetadataOperation(StrictModel):
    op: Literal["set_metadata"]
    fields: dict[str, Any]


class AddPartOperation(StrictModel):
    op: Literal["add_part"]
    part: PartSpec


class ReplacePartOperation(StrictModel):
    op: Literal["replace_part"]
    part_id: str
    part: PartSpec


class DeletePartOperation(StrictModel):
    op: Literal["delete_part"]
    part_id: str


class AppendMeasuresOperation(StrictModel):
    op: Literal["append_measures"]
    measures_by_part: dict[str, list[MeasureSpec]]


class InsertMeasuresOperation(MeasureAddressMixin):
    """Insert new measure columns before the addressed measure."""

    op: Literal["insert_measures"]
    measures_by_part: dict[str, list[MeasureSpec]]
    renumber_following: bool = True


class ReplaceMeasureOperation(MeasureAddressMixin):
    op: Literal["replace_measure"]
    part_id: str
    measure: MeasureSpec


class DeleteMeasureOperation(MeasureAddressMixin):
    op: Literal["delete_measure"]
    renumber_following: bool = True


class SetMeasureFieldsOperation(MeasureAddressMixin):
    op: Literal["set_measure_fields"]
    part_id: str
    fields: dict[str, Any]


class UpsertEventOperation(MeasureAddressMixin):
    op: Literal["upsert_event"]
    part_id: str
    event: EventSpec


class DeleteEventOperation(MeasureAddressMixin):
    op: Literal["delete_event"]
    part_id: str
    event_id: str


class UpsertDirectionOperation(MeasureAddressMixin):
    op: Literal["upsert_direction"]
    part_id: str
    direction: DirectionSpec


class DeleteDirectionOperation(MeasureAddressMixin):
    op: Literal["delete_direction"]
    part_id: str
    direction_id: str


class UpsertHarmonyOperation(MeasureAddressMixin):
    op: Literal["upsert_harmony"]
    part_id: str
    harmony: HarmonySpec


class DeleteHarmonyOperation(MeasureAddressMixin):
    op: Literal["delete_harmony"]
    part_id: str
    harmony_id: str


class UpsertFiguredBassOperation(MeasureAddressMixin):
    op: Literal["upsert_figured_bass"]
    part_id: str
    figured_bass: FiguredBassSpec


class DeleteFiguredBassOperation(MeasureAddressMixin):
    op: Literal["delete_figured_bass"]
    part_id: str
    figured_bass_id: str


class UpsertInstrumentChangeOperation(MeasureAddressMixin):
    op: Literal["upsert_instrument_change"]
    part_id: str
    instrument_change: InstrumentChangeSpec


class DeleteInstrumentChangeOperation(MeasureAddressMixin):
    op: Literal["delete_instrument_change"]
    part_id: str
    instrument_change_id: str


class RenumberMeasuresOperation(StrictModel):
    """Rewrite printed measure labels without touching notation."""

    op: Literal["renumber_measures"]
    start_index: int = Field(default=1, ge=1)
    first_number: int = Field(ge=0)
    labels: list[str] | None = None
    allow_restart: bool = False


PatchOperation = Annotated[
    SetMetadataOperation | AddPartOperation | ReplacePartOperation | DeletePartOperation | AppendMeasuresOperation | InsertMeasuresOperation | ReplaceMeasureOperation | DeleteMeasureOperation | SetMeasureFieldsOperation | UpsertEventOperation | DeleteEventOperation | UpsertDirectionOperation | DeleteDirectionOperation | UpsertHarmonyOperation | DeleteHarmonyOperation | UpsertFiguredBassOperation | DeleteFiguredBassOperation | UpsertInstrumentChangeOperation | DeleteInstrumentChangeOperation | RenumberMeasuresOperation,
    Field(discriminator="op"),
]

STRUCTURAL_OPERATIONS = frozenset(
    {
        "add_part",
        "replace_part",
        "delete_part",
        "delete_measure",
        "insert_measures",
        "renumber_measures",
    }
)


class ScorePatch(StrictModel):
    expected_revision: int | None = Field(default=None, ge=1)
    operations: list[PatchOperation] = Field(min_length=1, max_length=1000)
    dry_run: bool = False
    strict_rhythm: bool = False

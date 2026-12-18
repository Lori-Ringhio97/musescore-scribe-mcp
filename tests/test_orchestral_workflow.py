"""End-to-end orchestral workflow checks across the canonical stack."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.instruments import PartTemplate, get_instrument_profile, search_instrument_profiles
from src.models import (
    EventSpec,
    HarmonySpec,
    InstrumentChangeSpec,
    PitchSpec,
    ScorePatch,
    TransposeSpec,
)
from src.score.initializer import build_initialized_score
from src.score.live import build_live_chunk
from src.score.musicxml import score_to_musicxml
from src.score.musicxml_import import (
    load_musicxml,
    score_from_musicxml,
    structural_fingerprint,
    write_mxl,
)
from src.score.transposition import replace_part_instrument, sounding_midi
from src.score.workspace import ScoreWorkspace


def test_catalog_is_broad_and_has_range_tiers() -> None:
    profiles = search_instrument_profiles("", limit=200)
    assert len(profiles) >= 70
    bari = get_instrument_profile("baritone-saxophone")
    assert bari.variant is not None and "low-a" in bari.variant.lower()
    assert bari.written_pitch_range is not None
    assert bari.absolute_written_pitch_range is not None
    assert bari.comfortable_written_pitch_range is not None


def test_live_transposing_pitch_separates_written_sounding_and_tpc() -> None:
    score = build_initialized_score(
        title="Live transposition",
        measures=1,
        parts=[PartTemplate(instrument="bb-clarinet")],
    )
    score.parts[0].measures[0].events = [
        EventSpec(kind="note", offset="0", duration="1/4", pitches=[PitchSpec(step="D", octave=4)])
    ]
    payload = build_live_chunk(score, 1, 1)["events"][0]["pitches"][0]
    assert payload["writtenMidi"] == 62
    assert payload["soundingMidi"] == 60
    assert payload["tpc2"] != payload["tpc1"]
    assert payload["concertStep"] == "C"


def test_transposition_handles_harmony_and_preserved_instrument_change() -> None:
    score = build_initialized_score(
        title="Changes",
        measures=1,
        parts=[PartTemplate(instrument="bb-clarinet")],
    )
    part = score.parts[0]
    measure = part.measures[0]
    measure.harmonies = [HarmonySpec(offset="0", root_step="C", kind="major")]
    measure.instrument_changes = [
        InstrumentChangeSpec(
            offset="1/2",
            staff=1,
            instrument_id="a-clarinet",
            instrument_name="Clarinet in A",
            transpose=TransposeSpec(diatonic=-2, chromatic=-3),
        )
    ]
    measure.events = [
        EventSpec(id="before", kind="note", offset="0", duration="1/4", pitches=[PitchSpec(step="C", octave=5)]),
        EventSpec(id="after", kind="note", offset="1/2", duration="1/4", pitches=[PitchSpec(step="D", octave=5)]),
    ]
    before_sounding = sounding_midi(measure.events[1].pitches[0], measure.instrument_changes[0].transpose)
    replaced, report = replace_part_instrument(
        score,
        part_id=part.id,
        target=get_instrument_profile("horn"),
        preserve="sounding_pitch",
        instrument_changes_policy="preserve",
        transpose_harmonies=True,
    )
    rmeasure = replaced.parts[0].measures[0]
    assert rmeasure.harmonies[0].root_step != "C"
    assert rmeasure.instrument_changes
    assert sounding_midi(rmeasure.events[1].pitches[0], rmeasure.instrument_changes[0].transpose) == before_sounding
    assert report["sounding_pitch_mismatches"] == 0


def test_musicxml_and_mxl_roundtrip(tmp_path: Path) -> None:
    score = build_initialized_score(
        title="Roundtrip",
        measures=2,
        parts=[PartTemplate(instrument="flute"), PartTemplate(instrument="piano")],
    )
    score.parts[0].measures[0].events = [
        EventSpec(kind="note", offset="0", duration="1/4", pitches=[PitchSpec(step="G", octave=5)]),
        EventSpec(kind="rest", offset="1/4", duration="3/4", notated_duration="1/2", dots=1),
    ]
    xml = score_to_musicxml(score)
    parsed = score_from_musicxml(xml)
    assert structural_fingerprint(score) == structural_fingerprint(parsed)

    mxl = tmp_path / "roundtrip.mxl"
    write_mxl(xml, mxl)
    loaded = load_musicxml(mxl)
    assert structural_fingerprint(score) == structural_fingerprint(loaded)


def test_workspace_checkpoints_history_and_patch_extended_elements(make_settings) -> None:
    workspace = ScoreWorkspace(make_settings())
    score = workspace.create(title="Recovery", measures=1, document_id="recovery")
    checkpoint = workspace.create_checkpoint(score.document_id, label="before-harmony")
    patch = ScorePatch.model_validate(
        {
            "expected_revision": score.revision,
            "operations": [
                {
                    "op": "upsert_harmony",
                    "part_id": "P1",
                    "measure_number": 1,
                    "harmony": {"id": "h1", "offset": "0", "root_step": "C", "kind": "minor"},
                },
                {
                    "op": "upsert_instrument_change",
                    "part_id": "P1",
                    "measure_number": 1,
                    "instrument_change": {
                        "id": "ic1",
                        "offset": "1/2",
                        "staff": 1,
                        "instrument_id": "flute",
                        "instrument_name": "Flute",
                        "transpose": {"diatonic": 0, "chromatic": 0},
                    },
                },
            ],
        }
    )
    updated, _, committed = workspace.apply_patch(score.document_id, patch)
    assert committed
    assert updated.parts[0].measures[0].harmonies[0].id == "h1"
    assert updated.parts[0].measures[0].instrument_changes[0].id == "ic1"
    assert workspace.history(score.document_id)
    restored, _ = workspace.restore_checkpoint(
        checkpoint["name"], score.document_id, expected_revision=updated.revision
    )
    assert restored.revision == updated.revision + 1
    assert not restored.parts[0].measures[0].harmonies


def test_mxl_rejects_path_traversal(tmp_path: Path) -> None:
    import zipfile

    target = tmp_path / "bad.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("../evil.musicxml", "<score-partwise/>")
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container><rootfiles><rootfile full-path="../evil.musicxml"/></rootfiles></container>',
        )
    with pytest.raises(ValueError, match="unsafe path"):
        load_musicxml(target)


def test_musicxml_roundtrip_recovers_catalog_instrument_change() -> None:
    score = build_initialized_score(
        title="Instrument change",
        measures=1,
        parts=[PartTemplate(instrument="bb-clarinet")],
    )
    score.parts[0].measures[0].instrument_changes = [
        InstrumentChangeSpec(
            id="change-a",
            offset="1/2",
            staff=1,
            instrument_id="a-clarinet",
            instrument_name="Clarinet in A",
            instrument_sound="wind.reed.clarinet",
            transpose=TransposeSpec(diatonic=-2, chromatic=-3),
        )
    ]
    parsed = score_from_musicxml(score_to_musicxml(score))
    change = parsed.parts[0].measures[0].instrument_changes[0]
    assert change.instrument_name == "Clarinet in A"
    assert change.transpose is not None


def test_musicxml_rejects_entity_declarations() -> None:
    xml = b'<?xml version="1.0"?><!DOCTYPE score-partwise [<!ENTITY x "boom">]><score-partwise><part-list/></score-partwise>'
    with pytest.raises(ValueError, match="entity declarations"):
        score_from_musicxml(xml)


def test_instrument_change_persists_across_measures_for_live_and_replacement() -> None:
    score = build_initialized_score(
        title="Persistent change",
        measures=2,
        parts=[PartTemplate(instrument="bb-clarinet")],
    )
    part = score.parts[0]
    part.measures[0].instrument_changes = [
        InstrumentChangeSpec(
            id="change-a",
            offset="1/2",
            staff=1,
            instrument_id="a-clarinet",
            instrument_name="Clarinet in A",
            transpose=TransposeSpec(diatonic=-2, chromatic=-3),
        )
    ]
    part.measures[1].events = [
        EventSpec(id="later", kind="note", offset="0", duration="1/4", pitches=[PitchSpec(step="E", octave=5)])
    ]
    chunk = build_live_chunk(score, 2, 2)
    payload = next(item for item in chunk["events"] if item["eventId"] == "later")["pitches"][0]
    assert payload["soundingMidi"] == payload["writtenMidi"] - 3

    old_sounding = sounding_midi(part.measures[1].events[0].pitches[0], part.measures[0].instrument_changes[0].transpose)
    replaced, _ = replace_part_instrument(
        score,
        part_id=part.id,
        target=get_instrument_profile("horn"),
        preserve="sounding_pitch",
        instrument_changes_policy="preserve",
    )
    later = replaced.parts[0].measures[1].events[0].pitches[0]
    assert (later.step, later.alter, later.octave) == ("E", 0, 5)
    assert sounding_midi(later, replaced.parts[0].measures[0].instrument_changes[0].transpose) == old_sounding


def test_replace_all_accounts_for_source_change_across_measure_boundary() -> None:
    score = build_initialized_score(
        title="Replace doubling",
        measures=2,
        parts=[PartTemplate(instrument="bb-clarinet")],
    )
    part = score.parts[0]
    change = InstrumentChangeSpec(
        id="change-a",
        offset="0",
        staff=1,
        instrument_id="a-clarinet",
        instrument_name="Clarinet in A",
        transpose=TransposeSpec(diatonic=-2, chromatic=-3),
    )
    part.measures[0].instrument_changes = [change]
    part.measures[1].events = [
        EventSpec(id="later", kind="note", offset="0", duration="1/4", pitches=[PitchSpec(step="E", octave=5)])
    ]
    before = sounding_midi(part.measures[1].events[0].pitches[0], change.transpose)
    replaced, report = replace_part_instrument(
        score,
        part_id=part.id,
        target=get_instrument_profile("horn"),
        preserve="sounding_pitch",
        instrument_changes_policy="replace_all",
    )
    assert not replaced.parts[0].measures[0].instrument_changes
    later = replaced.parts[0].measures[1].events[0].pitches[0]
    assert sounding_midi(later, replaced.parts[0].transpose) == before
    assert report["sounding_pitch_mismatches"] == 0

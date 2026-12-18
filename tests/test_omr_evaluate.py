"""The reader measured against a corrected part, staff by staff."""

from __future__ import annotations

from src.omr.evaluate import align, disagreements, evaluate, step_index

PART = ["E4", "G4", "B4", "D5", "F5", "E5", "C5", "A4", "F4", "D4", "E4", "G4"]


def test_steps_count_diatonically() -> None:
    assert step_index("C5") - step_index("B4") == 1
    assert step_index("E5") - step_index("E4") == 7


def test_a_perfect_reading_scores_every_note() -> None:
    result = evaluate(PART, [PART[:6], PART[6:]])
    assert (result.found, result.right, result.read) == (12, 12, 12)
    assert result.recall == 1.0 and result.precision == 1.0


def test_staves_are_found_wherever_they_are_in_the_file() -> None:
    """The page's second staff first: a written-out repeat or a cut reorders the
    file against the page, and each staff is aligned on its own."""
    result = evaluate(PART, [PART[6:], PART[:6]])
    assert result.found == 12 and result.staves_matched == 2


def test_a_head_a_step_out_and_a_stray_mark_are_counted_apart() -> None:
    read = PART[:6]
    read = [*read[:3], "E5", *read[3:]]               # a stray mark between B4 and D5
    read[5] = "G5"                                   # F5 read a step high
    result = evaluate(PART, [read, PART[6:]])
    assert result.read == 13
    assert result.step_out == 1
    assert result.found == 11 and result.right == 11


def test_a_staff_that_matches_nothing_is_not_forced_onto_the_part() -> None:
    result = evaluate(PART, [["C6", "C6", "A3", "C6"]])
    assert result.staves_matched == 0 and result.found == 0
    assert all(note is None for _, _, note in result.labels)


def test_the_alignment_is_local() -> None:
    pairs, score = align([step_index(p) for p in PART],
                         [step_index(p) for p in ["F5", "E5", "C5"]])
    assert [note for note, _, _ in pairs] == [4, 5, 6] and score == 6.0


def test_a_repeated_passage_is_matched_to_its_own_bars() -> None:
    """Music states itself twice; the second staff is the second statement."""
    twice = PART + PART
    result = evaluate(twice, [PART, PART])
    assert result.found == 24


def test_the_heads_on_another_step_are_listed_with_their_bars() -> None:
    """Proof-reading a transcription: the head a step off a note is named with
    the note's bar and the head's place on the page, the page's step first."""
    read = list(PART[:6])
    read[4] = "G5"                                   # the page says G5 where the file has F5
    staves = [read, PART[6:]]
    notes = [{"bar": 1 + index // 4, "beat": f"{index % 4}/4", "voice": 1,
              "written": pitch} for index, pitch in enumerate(PART)]
    heads = [[{"page": 1, "staff_index": number, "x": head / 10}
              for head in range(len(staff))] for number, staff in enumerate(staves)]
    found = disagreements(evaluate(PART, staves), PART, notes, staves, heads)
    assert found == [{"bar": 2, "beat": "0/4", "voice": 1, "written": "F5", "read": "G5",
                      "steps": 1, "page": 1, "staff_index": 0, "x": 0.4}]

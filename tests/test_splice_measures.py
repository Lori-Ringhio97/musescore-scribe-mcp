"""Putting rebuilt bars into a corrected file, and the spanners at the edges."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "splice_measures", ROOT / "scripts" / "splice_measures.py")
splice_measures = importlib.util.module_from_spec(_spec)
sys.modules["splice_measures"] = splice_measures
_spec.loader.exec_module(splice_measures)

crossings = splice_measures.crossings
measure_spans = splice_measures.measure_spans
page_elements = splice_measures.page_elements
staff_blocks = splice_measures.staff_blocks


def score(*bars: str) -> str:
    """A minimal MuseScore file body: one staff of the given measures."""
    return ("<Score>\n  <Staff id=\"1\">\n"
            + "\n".join(f"    <Measure>{bar}</Measure>" for bar in bars)
            + "\n  </Staff>\n</Score>")


TIE_OUT = ('<Spanner type="Tie"><next><location>'
           '<measures>1</measures></location></next></Spanner>')
TIE_IN = ('<Spanner type="Tie"><prev><location>'
          '<measures>-1</measures></location></prev></Spanner>')


def test_a_staff_s_measures_are_found() -> None:
    text = score("a", "b", "c")
    _, start, end = staff_blocks(text)[0]
    spans = measure_spans(text, start, end)
    assert [text[a:b] for a, b in spans] == [
        "<Measure>a</Measure>", "<Measure>b</Measure>", "<Measure>c</Measure>"]


def test_a_spanner_wholly_inside_the_range_is_not_a_crossing() -> None:
    text = score("", TIE_OUT, TIE_IN, "")
    _, start, end = staff_blocks(text)[0]
    spans = measure_spans(text, start, end)
    assert crossings(text, spans, 2, 3) == set()


def test_a_spanner_reaching_out_of_the_range_is_reported() -> None:
    """Bar 2 ties into bar 3, and only bar 2 is being replaced."""
    text = score("", TIE_OUT, TIE_IN, "")
    _, start, end = staff_blocks(text)[0]
    spans = measure_spans(text, start, end)
    assert crossings(text, spans, 1, 2) == {(2, "Tie", "next", 1, "0")}


def test_the_two_files_agreeing_about_a_crossing_is_what_matters() -> None:
    """The end being replaced is the inside one; the outside one is untouched.

    This is the common case and refusing it refuses most real ranges: a reader
    stops in the middle of a phrase, and the note their last bar ties into is
    the first bar of the range being rebuilt. What has to hold is that the
    rebuilt bar still ties back the same way, which is exactly what comparing
    the two descriptions says.
    """
    target = score("", TIE_OUT, TIE_IN, "")
    source = score("", "", TIE_IN, "x")
    for text in (target, source):
        _, start, end = staff_blocks(text)[0]
        spans = measure_spans(text, start, end)
        assert crossings(text, spans, 3, 4) == {(3, "Tie", "prev", -1, "0")}


def test_a_crossing_the_replacement_drops_is_reported() -> None:
    target = score("", TIE_OUT, TIE_IN, "")
    source = score("", "", "", "x")
    found = []
    for text in (target, source):
        _, start, end = staff_blocks(text)[0]
        found.append(crossings(text, spans := measure_spans(text, start, end),
                               3, 4))
        assert spans
    assert found[0] ^ found[1] == {(3, "Tie", "prev", -1, "0")}


def test_the_page_elements_of_a_bar_are_carried_over() -> None:
    """A layout break belongs to the corrected file, not to the rebuilt bars."""
    measure = ('<Measure><LayoutBreak><subtype>line</subtype></LayoutBreak>'
               '<vspacerDown>3</vspacerDown><Chord/></Measure>')
    carried = page_elements(measure)
    assert "<LayoutBreak><subtype>line</subtype></LayoutBreak>" in carried
    assert "<vspacerDown>3</vspacerDown>" in carried
    assert "Chord" not in carried


def test_a_collapsed_rest_is_not_counted_as_a_bar() -> None:
    """A file showing multi-bar rests writes each one as a <Measure> more: bar 4 is
    still bar 4, and the collapsed rest stays where it is."""
    from src.score.splice import splice

    def document(*bodies: str) -> str:
        return ('<museScore version="4.70">\n<Score>\n    <Staff id="1">\n'
                + "".join(f"      <Measure>{body}</Measure>\n" for body in bodies)
                + "    </Staff>\n  </Score>\n</museScore>\n")

    cache = "<multiMeasureRest>2</multiMeasureRest><voice><Rest/></voice>"
    target = document("<voice>b1</voice>", "<voice>b2</voice>", cache,
                      "<voice>b3</voice>", "<voice>b4</voice>")
    source = document("<voice>n1</voice>", "<voice>n2</voice>", cache,
                      "<voice>n3</voice>", "<voice>n4</voice>")
    out = splice(target, source, {4})
    assert "b3" in out and "n4" in out and "b4" not in out and "n3" not in out
    assert out.count("<multiMeasureRest>") == 1

"""The transcription method is served to the client, a section at a time."""

from __future__ import annotations

import pytest

from src.tools.method import DOCS, DOCUMENTS, sections, setup_method_tools


class Recorder:
    def __init__(self) -> None:
        self.tools: dict = {}

    def tool(self, **_options):
        def decorate(fn):
            self.tools[fn.__name__] = fn
            return fn
        return decorate


@pytest.fixture
def method():
    server = Recorder()
    setup_method_tools(server)
    return server.tools["get_transcription_method"]


def test_every_document_served_exists() -> None:
    assert all((DOCS / name).is_file() for name in DOCUMENTS.values())


def test_a_heading_inside_a_code_block_does_not_split_the_section() -> None:
    text = "intro\n## One\na\n```\n## not a heading\n```\n## Two\nb"
    assert [heading for heading, _ in sections(text)] == ["Introduction", "One", "Two"]


def test_the_contents_come_first(method) -> None:
    contents = method()
    assert contents["file"] == "TRANSCRIBING.md"
    headings = [item["heading"] for item in contents["sections"]]
    assert any("order" in heading.casefold() for heading in headings)


def test_a_section_is_found_by_number_and_by_a_word(method) -> None:
    contents = method()
    second = contents["sections"][1]["heading"]
    assert method(section="2")["heading"] == second
    part = method(section=second.split()[-1])
    assert part["text"].startswith("## ")


def test_an_unknown_document_or_section_is_refused(method) -> None:
    with pytest.raises(ValueError, match="documents are"):
        method(document="poetry")
    with pytest.raises(ValueError, match="no section"):
        method(section="no such heading anywhere")

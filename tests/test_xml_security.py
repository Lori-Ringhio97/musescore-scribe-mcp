"""The XML hardening holds whatever the encoding, and its limits act while reading."""

from __future__ import annotations

from pathlib import Path

import pytest

import src.score.xml_security as xml_security
from src.score.xml_security import XmlSecurityError, read_musicxml_bytes, secure_fromstring


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_an_entity_declared_in_utf16_is_refused(encoding: str) -> None:
    document = ('<?xml version="1.0" encoding="UTF-16"?>'
                '<!DOCTYPE a [<!ENTITY e "expanded">]><a>&e;</a>')
    payload = document.encode(encoding)
    if encoding != "utf-16":
        payload = ("\ufeff".encode(encoding)) + payload
    with pytest.raises(XmlSecurityError, match="DTD subset|entity declarations"):
        secure_fromstring(payload)


def test_an_encoding_the_parser_cannot_read_is_refused_as_such() -> None:
    # the parser reads no multi-byte encoding but UTF-8 and UTF-16
    document = b'<?xml version="1.0" encoding="Shift_JIS"?><r/>'
    with pytest.raises(XmlSecurityError, match="cannot be read"):
        secure_fromstring(document)


def test_an_external_dtd_in_utf16_is_refused() -> None:
    document = ('<?xml version="1.0" encoding="UTF-16"?>'
                '<!DOCTYPE r SYSTEM "http://attacker.example/x.dtd"><r/>')
    with pytest.raises(XmlSecurityError, match="standard MusicXML DTD"):
        secure_fromstring(document.encode("utf-16"))


def test_a_utf16_musicxml_document_with_the_standard_doctype_is_read() -> None:
    document = ('<?xml version="1.0" encoding="UTF-16"?>'
                '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
                '"http://www.musicxml.org/dtds/partwise.dtd">'
                '<score-partwise version="4.0"><part id="P1"/></score-partwise>')
    root = secure_fromstring(document.encode("utf-16"))
    assert root.tag == "score-partwise"


def test_the_element_limit_stops_the_read_before_a_tree_is_built(monkeypatch) -> None:
    monkeypatch.setattr(xml_security, "MAX_XML_ELEMENTS", 50)
    monkeypatch.setattr(xml_security, "SCAN_CHUNK_BYTES", 64)

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a tree was built for a document over the limit")

    monkeypatch.setattr(xml_security.ET, "fromstring", never)
    payload = b"<r>" + b"<a/>" * 500 + b"</r>"
    with pytest.raises(XmlSecurityError, match="more than 50 elements"):
        secure_fromstring(payload)


def test_a_document_split_across_chunks_is_read_whole(monkeypatch) -> None:
    monkeypatch.setattr(xml_security, "SCAN_CHUNK_BYTES", 7)
    payload = '<?xml version="1.0" encoding="UTF-16"?><r><a>été</a></r>'.encode("utf-16")
    assert secure_fromstring(payload).findtext("a") == "été"


def test_a_file_over_the_limit_is_refused_without_being_read(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "big.musicxml"
    target.write_bytes(b"<r>" + b" " * 100 + b"</r>")
    monkeypatch.setattr(xml_security, "MAX_XML_BYTES", 10)

    def never(_self: Path) -> bytes:
        raise AssertionError("the file was read")

    monkeypatch.setattr(Path, "read_bytes", never)
    with pytest.raises(XmlSecurityError, match="import size limit"):
        read_musicxml_bytes(target)

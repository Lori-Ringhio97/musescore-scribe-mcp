"""Security defaults: binding, tokens, filesystem allow-list, XML and archive hardening."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from src.config import DEFAULT_MAX_PAYLOAD_BYTES, TOKEN_FILE_NAME, Settings, is_loopback
from src.errors import ConfigurationError, PathNotAllowedError
from src.score.formats import output_format_for_path
from src.score.musicxml_import import read_musicxml_or_mxl, score_from_musicxml, write_mxl
from src.score.xml_security import (
    MAX_XML_DEPTH,
    XmlSecurityError,
    read_musicxml_bytes,
    safe_archive_name,
    secure_fromstring,
)

MINIMAL_SCORE = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Flute</part-name></score-part></part-list>
  <part id="P1"><measure number="1">
    <attributes><divisions>480</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
    <note><rest measure="yes"/><duration>1920</duration><voice>1</voice><type>whole</type></note>
  </measure></part>
</score-partwise>
"""


# ------------------------------------------------------------------- binding
def test_loopback_detection() -> None:
    assert is_loopback("127.0.0.1")
    assert is_loopback("::1")
    assert is_loopback("localhost")
    assert not is_loopback("0.0.0.0")
    assert not is_loopback("192.168.1.10")
    assert not is_loopback("example.com")


def test_default_binding_is_loopback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.delenv("MUSESCORE_MCP_HOST", raising=False)
    monkeypatch.delenv("MUSESCORE_MCP_ALLOW_REMOTE", raising=False)
    settings = Settings.from_env()
    assert settings.websocket_host == "127.0.0.1"
    assert settings.loopback_only is True
    assert settings.allow_remote_bridge is False


def test_non_loopback_binding_is_refused_without_an_explicit_opt_in(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_HOST", "0.0.0.0")
    monkeypatch.delenv("MUSESCORE_MCP_ALLOW_REMOTE", raising=False)
    with pytest.raises(ConfigurationError, match="not a loopback address"):
        Settings.from_env()
    monkeypatch.setenv("MUSESCORE_MCP_ALLOW_REMOTE", "1")
    settings = Settings.from_env()
    assert settings.websocket_host == "0.0.0.0"
    assert settings.loopback_only is False


# --------------------------------------------------------------------- tokens
def test_session_token_is_generated_and_persisted(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws"
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(workspace))
    monkeypatch.delenv("MUSESCORE_MCP_SESSION_TOKEN", raising=False)
    first = Settings.from_env()
    assert len(first.session_token) >= 32
    token_file = workspace / TOKEN_FILE_NAME
    assert token_file.exists()
    if os.name != "nt":
        assert oct(token_file.stat().st_mode)[-3:] == "600"
    second = Settings.from_env()
    assert second.session_token == first.session_token


def test_explicit_token_environment_wins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_SESSION_TOKEN", "explicit-token-value-1234567890")
    assert Settings.from_env().session_token == "explicit-token-value-1234567890"


def test_public_summary_never_leaks_the_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    settings = Settings.from_env()
    summary = settings.public_summary()
    assert summary["session_token_configured"] is True
    assert settings.session_token not in repr(summary)
    # The dataclass repr is used in log lines, so it must not carry the secret.
    assert settings.session_token not in repr(settings)


# ----------------------------------------------------------------- filesystem
def test_working_directory_is_not_implicitly_allowed(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(workspace))
    monkeypatch.delenv("MUSESCORE_MCP_ALLOWED_ROOTS", raising=False)
    monkeypatch.chdir(outside)
    settings = Settings.from_env()
    assert settings.allowed_roots == (workspace.resolve(),)
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(outside / "sneaky.musicxml")


def test_explicit_allowed_roots(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_ALLOWED_ROOTS", str(allowed))
    settings = Settings.from_env()
    assert settings.resolve_allowed_path(allowed / "out.pdf") == (allowed / "out.pdf").resolve()
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(tmp_path / "elsewhere.pdf")


def test_parent_traversal_is_refused(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_ALLOWED_ROOTS", str(allowed))
    settings = Settings.from_env()
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(allowed / ".." / "escape.pdf")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_symlink_inside_an_allowed_root_cannot_escape(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "private.txt").write_text("private")
    (allowed / "link").symlink_to(secret)
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_ALLOWED_ROOTS", str(allowed))
    settings = Settings.from_env()
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(allowed / "link" / "private.txt")
    with pytest.raises(PathNotAllowedError):
        settings.resolve_allowed_path(allowed / "link" / "new-output.pdf")


def test_null_byte_in_a_path_is_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    settings = Settings.from_env()
    with pytest.raises(PathNotAllowedError, match="null byte"):
        settings.resolve_allowed_path("bad\x00name.pdf")


def test_payload_limit_is_bounded_on_both_sides(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_MAX_PAYLOAD_BYTES", str(64 * 1024 * 1024))
    settings = Settings.from_env()
    # The QML bridge enforces the same ceiling, so the value is clamped rather
    # than allowed to exceed what the other side accepts.
    assert settings.max_websocket_payload_bytes == DEFAULT_MAX_PAYLOAD_BYTES
    qml = (Path(__file__).resolve().parents[1] / "musescore-mcp-websocket.qml").read_text(
        encoding="utf-8")
    assert "maximumMessageBytes: 8 * 1024 * 1024" in qml


def test_invalid_numeric_environment_is_reported(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MUSESCORE_MCP_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MUSESCORE_MCP_PORT", "not-a-port")
    with pytest.raises(ConfigurationError, match="must be an integer"):
        Settings.from_env()


def test_output_format_must_match_the_extension(tmp_path: Path) -> None:
    assert output_format_for_path(tmp_path / "part.xml") == "xml"
    assert output_format_for_path(tmp_path / "part.musicxml") == "musicxml"
    assert output_format_for_path(tmp_path / "part.mxl") == "mxl"
    assert output_format_for_path(tmp_path / "part.xml", "musicxml") == "xml"
    with pytest.raises(ValueError):
        output_format_for_path(tmp_path / "part.pdf", "musicxml")
    with pytest.raises(ValueError):
        output_format_for_path(tmp_path / "noextension")


# -------------------------------------------------------------- XML hardening
def test_standard_musicxml_doctype_is_accepted() -> None:
    payload = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN"'
        b' "http://www.musicxml.org/dtds/partwise.dtd">'
        b"<score-partwise><part id=\"P1\"/></score-partwise>"
    )
    root = secure_fromstring(payload)
    assert root.tag == "score-partwise"
    assert len(list(root)) == 1


@pytest.mark.parametrize(
    "payload, message",
    [
        (
            b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa">]><l>&a;</l>',
            "entity declarations",
        ),
        (
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>',
            "entity declarations",
        ),
        (
            b'<?xml version="1.0"?><!DOCTYPE r SYSTEM "http://attacker.example/x.dtd"><r/>',
            "standard MusicXML DTD",
        ),
        (
            b'<?xml version="1.0"?><!DOCTYPE r [<!ELEMENT r ANY>]><r/>',
            "internal DTD subset",
        ),
    ],
)
def test_entity_and_external_dtd_attacks_are_refused(payload: bytes, message: str) -> None:
    with pytest.raises(XmlSecurityError, match=message):
        secure_fromstring(payload)


def test_billion_laughs_style_expansion_is_refused() -> None:
    payload = (
        b'<?xml version="1.0"?><!DOCTYPE lolz ['
        b'<!ENTITY lol "lol">'
        b'<!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        b'<!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">'
        b"]><lolz>&lol2;</lolz>"
    )
    with pytest.raises(XmlSecurityError):
        secure_fromstring(payload)


def test_excessive_nesting_is_refused() -> None:
    depth = MAX_XML_DEPTH + 20
    payload = b"<r>" + b"<a>" * depth + b"</a>" * depth + b"</r>"
    with pytest.raises(XmlSecurityError, match="nesting"):
        secure_fromstring(payload)


def test_oversized_document_is_refused() -> None:
    with pytest.raises(XmlSecurityError, match="import limit"):
        secure_fromstring(b"<r/>", max_bytes=2)


def test_malformed_xml_reports_clearly() -> None:
    with pytest.raises(XmlSecurityError, match="not well formed"):
        secure_fromstring(b"<r><unclosed></r>")


def test_importer_uses_the_hardened_parser() -> None:
    with pytest.raises(XmlSecurityError):
        score_from_musicxml(
            b'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY e "x">]><score-partwise/>'
        )


# ---------------------------------------------------------- archive hardening
def test_archive_name_safety() -> None:
    assert safe_archive_name("score.musicxml")
    assert safe_archive_name("META-INF/container.xml")
    assert not safe_archive_name("/etc/passwd")
    assert not safe_archive_name("../escape.xml")
    assert not safe_archive_name("a/../../escape.xml")
    assert not safe_archive_name("C:/windows/system32")
    assert not safe_archive_name("bad\x00name")
    assert not safe_archive_name("")


def test_mxl_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "ok.mxl"
    write_mxl(MINIMAL_SCORE, target)
    data = read_musicxml_or_mxl(target)
    assert b"score-partwise" in data
    assert score_from_musicxml(data).parts[0].id == "P1"


def test_mxl_with_a_traversal_entry_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "evil.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("mimetype", "application/vnd.recordare.musicxml")
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>',
        )
        archive.writestr("score.musicxml", MINIMAL_SCORE)
        archive.writestr("../escape.txt", "pwned")
    with pytest.raises(XmlSecurityError, match="unsafe path"):
        read_musicxml_bytes(target)


def test_mxl_container_pointing_outside_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "evil2.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="../../etc/passwd"/></rootfiles></container>',
        )
    with pytest.raises(XmlSecurityError, match="safe MusicXML root file"):
        read_musicxml_bytes(target)


def test_mxl_without_a_container_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "evil3.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("score.musicxml", MINIMAL_SCORE)
    with pytest.raises(XmlSecurityError, match="container.xml"):
        read_musicxml_bytes(target)


def test_mxl_with_a_missing_root_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "evil4.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="absent.musicxml"/></rootfiles></container>',
        )
    with pytest.raises(XmlSecurityError, match="missing root file"):
        read_musicxml_bytes(target)


def test_decompression_bomb_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "bomb.mxl"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>',
        )
        # Highly compressible payload well past the uncompressed limit.
        archive.writestr("score.musicxml", "A" * (70 * 1024 * 1024))
    with pytest.raises(XmlSecurityError, match="size limit"):
        read_musicxml_bytes(target)


def test_too_many_archive_entries_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "many.mxl"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<container><rootfiles><rootfile full-path="score.musicxml"/></rootfiles></container>',
        )
        archive.writestr("score.musicxml", MINIMAL_SCORE)
        for index in range(200):
            archive.writestr(f"extra-{index}.txt", "x")
    with pytest.raises(XmlSecurityError, match="too many files"):
        read_musicxml_bytes(target)


def test_plain_musicxml_over_the_size_limit_is_refused(tmp_path: Path, monkeypatch) -> None:
    import src.score.xml_security as xml_security

    target = tmp_path / "big.musicxml"
    target.write_text(MINIMAL_SCORE)
    monkeypatch.setattr(xml_security, "MAX_XML_BYTES", 10)
    with pytest.raises(XmlSecurityError, match="import size limit"):
        xml_security.read_musicxml_bytes(target)

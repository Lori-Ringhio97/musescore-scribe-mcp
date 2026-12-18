"""Hardened XML and MXL reading.

MusicXML arrives from untrusted places: a downloaded score, an email
attachment, another program's export. Three classes of attack matter here and
each is closed explicitly rather than left to the parser's defaults.

Entity attacks
    A document can declare internal entities that expand exponentially (the
    "billion laughs" pattern) or external entities that read local files or
    make network requests. Any ``<!ENTITY`` declaration is refused, external
    identifiers other than the standard MusicXML DTD reference are refused, and
    the parser is never given an external-entity handler, so nothing is
    fetched. The declarations are found by the XML parser itself, not by
    looking for bytes, so a document in UTF-16 or any other encoding the
    parser reads cannot slip one past.

Size and shape attacks
    Byte length, element count, and nesting depth are all capped. The count and
    the depth are checked while the document is read, a chunk at a time and
    before any tree is built, so a small file cannot exhaust memory through
    sheer structure.

Archive attacks
    An ``.mxl`` file is a ZIP archive. Entry names are rejected when absolute
    or containing ``..``; encrypted entries are refused; the declared and the
    actually-read uncompressed sizes are both capped, and the compression ratio
    is capped, so a zip bomb fails instead of filling the disk.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from xml.parsers import expat

MAX_XML_BYTES = 48 * 1024 * 1024
MAX_XML_ELEMENTS = 4_000_000
MAX_XML_DEPTH = 200
MAX_MXL_FILES = 128
MAX_MXL_UNCOMPRESSED = 64 * 1024 * 1024
MAX_MXL_RATIO = 200
#: How much of a document the scan hands the parser at a time.
SCAN_CHUNK_BYTES = 64 * 1024

_DOCTYPE_PATTERN = re.compile(rb"<!DOCTYPE\s+([^>\[]*)(\[[^\]]*\])?", re.IGNORECASE | re.DOTALL)
_ALLOWED_DTD_HOSTS = (b"musicxml.org", b"recordare.com")


class XmlSecurityError(ValueError):
    """Raised when a document or archive violates a hardening rule."""


def _check_doctype(data: bytes) -> None:
    upper = data.upper()
    if b"<!ENTITY" in upper:
        raise XmlSecurityError(
            "XML entity declarations are not accepted; the document declares "
            "<!ENTITY>, which is used for expansion and file-disclosure attacks."
        )
    if b"<!DOCTYPE" not in upper:
        return
    match = _DOCTYPE_PATTERN.search(data)
    if match is None:
        raise XmlSecurityError("The document contains an unparsable DOCTYPE declaration")
    header = match.group(1) or b""
    internal_subset = match.group(2)
    if internal_subset:
        raise XmlSecurityError(
            "An internal DTD subset is not accepted in an imported MusicXML document"
        )
    if b"%" in header:
        raise XmlSecurityError("Parameter entities are not accepted")
    lowered = header.lower()
    if b"system" in lowered or b"public" in lowered:
        # The MusicXML DTD reference our own writer emits is allowed through,
        # but it is never resolved: no external-entity handler is installed.
        if not any(host in lowered for host in _ALLOWED_DTD_HOSTS):
            raise XmlSecurityError(
                "Only the standard MusicXML DTD identifier is accepted in a "
                "DOCTYPE declaration; external DTDs are refused."
            )


def _refuse_doctype(_name: str | None, system_id: str | None, public_id: str | None,
                    has_internal_subset: int) -> None:
    if has_internal_subset:
        raise XmlSecurityError(
            "An internal DTD subset is not accepted in an imported MusicXML document"
        )
    identifiers = f"{system_id or ''} {public_id or ''}".lower().encode("utf-8")
    if (system_id or public_id) and not any(host in identifiers for host in _ALLOWED_DTD_HOSTS):
        raise XmlSecurityError(
            "Only the standard MusicXML DTD identifier is accepted in a "
            "DOCTYPE declaration; external DTDs are refused."
        )


def _refuse_entity(*_declaration: object) -> None:
    raise XmlSecurityError(
        "XML entity declarations are not accepted; the document declares "
        "<!ENTITY>, which is used for expansion and file-disclosure attacks."
    )


def _scan(payload: bytes) -> None:
    """Read the document once with every limit enforced as it goes.

    The parser reports a DOCTYPE and every entity declaration whatever the
    document's encoding, and the element count and the depth are counted
    while it reads, one chunk at a time, so a document over a limit is
    refused before any tree is built for it.
    """
    scanner = expat.ParserCreate()
    depth = 0
    elements = 0

    def start(_name: str, _attributes: object) -> None:
        nonlocal depth, elements
        depth += 1
        elements += 1
        if depth > MAX_XML_DEPTH:
            raise XmlSecurityError(f"XML nesting exceeds {MAX_XML_DEPTH} levels")
        if elements > MAX_XML_ELEMENTS:
            raise XmlSecurityError(f"XML contains more than {MAX_XML_ELEMENTS} elements")

    def end(_name: str) -> None:
        nonlocal depth
        depth -= 1

    scanner.StartElementHandler = start
    scanner.EndElementHandler = end
    scanner.StartDoctypeDeclHandler = _refuse_doctype
    scanner.EntityDeclHandler = _refuse_entity
    scanner.UnparsedEntityDeclHandler = _refuse_entity
    try:
        for start_at in range(0, len(payload), SCAN_CHUNK_BYTES):
            scanner.Parse(payload[start_at:start_at + SCAN_CHUNK_BYTES], False)
        scanner.Parse(b"", True)
    except expat.ExpatError as exc:
        raise XmlSecurityError(f"XML document is not well formed: {exc}") from exc
    except ValueError as exc:
        # an encoding the parser cannot read, such as a multi-byte one it lacks
        raise XmlSecurityError(f"XML document cannot be read: {exc}") from exc
    if not elements:
        raise XmlSecurityError("XML document contains no root element")


def secure_fromstring(data: bytes | str, *, max_bytes: int = MAX_XML_BYTES) -> ET.Element:
    """Parse XML with entity, size, depth, and element-count limits enforced."""
    payload = data.encode("utf-8") if isinstance(data, str) else data
    if len(payload) > max_bytes:
        raise XmlSecurityError(
            f"XML document is {len(payload)} bytes, above the {max_bytes}-byte import limit"
        )
    _check_doctype(payload)
    # The scan refuses what the byte check above cannot see - a declaration in
    # another encoding, a document too deep or too large in elements - before
    # ElementTree builds anything. ElementTree never registers an
    # external-entity handler, so external identifiers are not resolved even
    # when a DOCTYPE names one.
    _scan(payload)
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise XmlSecurityError(f"XML document is not well formed: {exc}") from exc


def strip_namespaces(root: ET.Element) -> ET.Element:
    for element in root.iter():
        if isinstance(element.tag, str) and "}" in element.tag:
            element.tag = element.tag.split("}", 1)[1]
    return root


def safe_archive_name(name: str) -> bool:
    """Reject absolute paths, parent traversal, drive letters, and null bytes."""
    if not name or "\x00" in name:
        return False
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts:
        return False
    # A Windows drive letter ("C:/...") is absolute even though PurePosixPath
    # does not treat it as such.
    return not (len(normalized) > 2 and normalized[1] == ":")


def read_archive_member(archive: zipfile.ZipFile, name: str, *, limit: int) -> bytes:
    """Read one archive member, refusing to exceed ``limit`` actual bytes."""
    info = archive.getinfo(name)
    if info.flag_bits & 0x1:
        raise XmlSecurityError("Encrypted MXL entries are not supported")
    if info.file_size > limit:
        raise XmlSecurityError(
            f"MXL entry {name!r} declares {info.file_size} bytes, above the {limit}-byte limit"
        )
    with archive.open(info, "r") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise XmlSecurityError(
            f"MXL entry {name!r} expanded past the {limit}-byte decompression limit"
        )
    if info.compress_size and len(data) // max(1, info.compress_size) > MAX_MXL_RATIO:
        raise XmlSecurityError(
            f"MXL entry {name!r} has a compression ratio above {MAX_MXL_RATIO}:1"
        )
    return data


def read_musicxml_bytes(path: str | Path) -> bytes:
    """Read raw MusicXML bytes from ``.musicxml``/``.xml`` or a guarded ``.mxl``."""
    source = Path(path)
    if source.suffix.lower() != ".mxl":
        # the size first: a file far over the limit is never read into memory
        if source.stat().st_size > MAX_XML_BYTES:
            raise XmlSecurityError(
                "MusicXML document exceeds the configured import size limit"
            )
        data = source.read_bytes()
        if len(data) > MAX_XML_BYTES:
            raise XmlSecurityError(
                "MusicXML document exceeds the configured import size limit"
            )
        return data

    with zipfile.ZipFile(source, "r") as archive:
        infos = archive.infolist()
        if not infos:
            raise XmlSecurityError("MXL archive is empty")
        if len(infos) > MAX_MXL_FILES:
            raise XmlSecurityError("MXL archive contains too many files")
        declared_total = sum(item.file_size for item in infos)
        if declared_total > MAX_MXL_UNCOMPRESSED:
            raise XmlSecurityError("MXL archive exceeds the uncompressed size limit")
        for item in infos:
            if not safe_archive_name(item.filename):
                raise XmlSecurityError(
                    f"MXL archive contains an unsafe path: {item.filename!r}"
                )
        names = {item.filename for item in infos}
        if "META-INF/container.xml" not in names:
            raise XmlSecurityError("MXL archive has no META-INF/container.xml")
        container_bytes = read_archive_member(
            archive, "META-INF/container.xml", limit=1024 * 1024
        )
        container = strip_namespaces(secure_fromstring(container_bytes))
        rootfile = container.find("rootfiles/rootfile")
        full_path = rootfile.get("full-path") if rootfile is not None else None
        if not full_path or not safe_archive_name(full_path):
            raise XmlSecurityError("MXL container does not reference a safe MusicXML root file")
        if full_path not in names:
            raise XmlSecurityError(
                f"MXL container references a missing root file: {full_path!r}"
            )
        return read_archive_member(archive, full_path, limit=MAX_XML_BYTES)


__all__ = [
    "MAX_MXL_FILES",
    "MAX_MXL_RATIO",
    "MAX_MXL_UNCOMPRESSED",
    "MAX_XML_BYTES",
    "MAX_XML_DEPTH",
    "MAX_XML_ELEMENTS",
    "SCAN_CHUNK_BYTES",
    "XmlSecurityError",
    "read_archive_member",
    "read_musicxml_bytes",
    "safe_archive_name",
    "secure_fromstring",
    "strip_namespaces",
]

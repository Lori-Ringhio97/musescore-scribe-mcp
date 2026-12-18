"""Output-format normalization shared by lifecycle and rendering tools."""

from __future__ import annotations

from pathlib import Path


def output_format_for_path(path: Path, requested: str | None = None) -> str:
    """Return an output format aligned with ``path`` for MuseScore ``writeScore``.

    MuseScore appends ``.<format>`` when the supplied path does not already end
    with exactly that string. XML and MusicXML are equivalent writers, so when
    either alias is explicitly requested the existing ``.xml`` or
    ``.musicxml`` suffix wins. Compressed ``.mxl`` remains a distinct format.
    """

    suffix = path.suffix.lower().lstrip(".")
    if requested:
        normalized = requested.lower().lstrip(".")
        if not normalized:
            raise ValueError("format cannot be empty")
        if suffix:
            equivalent_xml = {"xml", "musicxml"}
            if normalized == suffix:
                return suffix
            if normalized in equivalent_xml and suffix in equivalent_xml:
                return suffix
            raise ValueError(
                f"Output extension '.{suffix}' does not match format '{normalized}'. "
                "Use a matching file extension because MuseScore may append the format."
            )
        return normalized
    if not suffix:
        raise ValueError("Output path requires a file extension or an explicit format")
    return suffix

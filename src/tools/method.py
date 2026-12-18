"""The transcription method, served to the client that has to follow it.

``docs/TRANSCRIBING.md`` is the order a transcription has to go in and why, and
the mistakes that still add up; ``docs/OMR.md`` says what each page
measurement means; ``docs/NOTATION.md`` is the measure notation. A client that
reaches the plugin only over MCP never sees the repository, so without this it
works from the short workflow resource and repeats every mistake the method
was written to prevent. The documents are long, so they are served a section
at a time: ask for the contents first, then for the section that applies.
"""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Any

from .common import READ_ONLY

#: The repository's docs/ folder, which a checkout serves from.
CHECKOUT_DOCS = Path(__file__).resolve().parents[2] / "docs"


def installed_docs() -> Path | None:
    """The documents an installed package carries, as ``src/docs``.

    pyproject.toml installs the served documents of docs/ as the data package
    ``src.docs``; a checkout has no such folder.
    """
    try:
        folder = Path(str(importlib.resources.files("src") / "docs"))
    except (ModuleNotFoundError, TypeError):
        return None
    return folder if folder.is_dir() else None


def docs_folder() -> Path:
    """Where the served documents are: the checkout first, then the package."""
    if (CHECKOUT_DOCS / "TRANSCRIBING.md").is_file():
        return CHECKOUT_DOCS
    return installed_docs() or CHECKOUT_DOCS


DOCS = docs_folder()

#: The documents served, by the name the tool takes.
DOCUMENTS = {
    "transcribing": "TRANSCRIBING.md",
    "omr": "OMR.md",
    "notation": "NOTATION.md",
    "transposition": "TRANSPOSITION.md",
    "orchestral": "ORCHESTRAL_WORKFLOW.md",
}

#: A section longer than this is cut, with a note saying where.
MAX_SECTION = 40_000


def sections(text: str) -> list[tuple[str, str]]:
    """The document split at its ``##`` headings, as (heading, text) pairs.

    Whatever comes before the first heading is the introduction. A ``###``
    subsection stays inside the section it belongs to.
    """
    out: list[tuple[str, list[str]]] = [("Introduction", [])]
    fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            fence = not fence
        if not fence and line.startswith("## "):
            out.append((line[3:].strip(), []))
        out[-1][1].append(line)
    return [(heading, "\n".join(lines).strip()) for heading, lines in out
            if "\n".join(lines).strip()]


def setup_method_tools(mcp: Any) -> None:
    @mcp.tool(title="Read the transcription method", annotations=READ_ONLY)
    def get_transcription_method(document: str = "transcribing",
                                 section: str | None = None) -> dict[str, Any]:
        """The written method for transcribing a score with this plugin.

        Without ``section``: the document's contents, every section with its
        length, so the one that applies can be asked for. With ``section``:
        that section in full - a heading, a number from the contents, or a
        word from the heading. Start with ``transcribing``, which says in what
        order the work has to go and why; ``omr`` explains the page
        measurements, ``notation`` the measure notation, ``transposition`` and
        ``orchestral`` the instrument and full-score workflows.
        """
        name = DOCUMENTS.get(document.strip().casefold())
        if name is None:
            raise ValueError(f"no document {document!r}; the documents are "
                             f"{sorted(DOCUMENTS)}")
        path = DOCS / name
        if not path.is_file():
            raise FileNotFoundError(f"{name} is not installed with this copy of the "
                                    f"plugin (looked in {DOCS})")
        parts = sections(path.read_text(encoding="utf-8"))
        if section is None:
            return {"document": document, "file": name,
                    "sections": [{"number": index, "heading": heading,
                                  "characters": len(body)}
                                 for index, (heading, body) in enumerate(parts, 1)]}
        wanted = section.strip()
        if wanted.isdigit() and 1 <= int(wanted) <= len(parts):
            chosen = [parts[int(wanted) - 1]]
        else:
            folded = wanted.casefold()
            chosen = [part for part in parts if part[0].casefold() == folded] or \
                [part for part in parts if folded in part[0].casefold()]
        if not chosen:
            raise ValueError(f"no section {section!r} in {name}; ask without a "
                             f"section for the contents")
        heading, body = chosen[0]
        result: dict[str, Any] = {"document": document, "heading": heading,
                                  "text": body[:MAX_SECTION]}
        if len(body) > MAX_SECTION:
            result["truncated_at"] = MAX_SECTION
        if len(chosen) > 1:
            result["also_matching"] = [other[0] for other in chosen[1:]]
        return result

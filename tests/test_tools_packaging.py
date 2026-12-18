"""What an installed copy of the server carries: every subpackage, and the documents.

pyproject.toml lists the packages rather than finding them, because one of
them is docs/ installed as ``src.docs`` so that ``get_transcription_method``
can serve the method from an installed wheel. A subpackage left off the list,
or a served document left out of the package data, would be missing only for
the people who install it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.tools import method

ROOT = Path(__file__).resolve().parents[1]

tomllib = pytest.importorskip("tomllib")


def setuptools_table() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "setuptools"]


def test_every_subpackage_of_src_is_installed() -> None:
    found = {"src"} | {
        "src." + folder.name for folder in (ROOT / "src").iterdir()
        if (folder / "__init__.py").is_file()
    }
    assert set(setuptools_table()["packages"]) == found | {"src.docs"}


def test_the_served_documents_are_the_package_data() -> None:
    table = setuptools_table()
    assert table["package-dir"] == {"src.docs": "docs"}
    assert sorted(table["package-data"]["src.docs"]) == sorted(method.DOCUMENTS.values())
    assert all((ROOT / "docs" / name).is_file() for name in method.DOCUMENTS.values())


def test_a_checkout_serves_its_own_docs() -> None:
    assert method.docs_folder() == ROOT / "docs"


def test_an_installed_copy_serves_the_packaged_docs(tmp_path: Path, monkeypatch) -> None:
    packaged = tmp_path / "site-packages" / "src" / "docs"
    packaged.mkdir(parents=True)
    (packaged / "TRANSCRIBING.md").write_text("## One\ntext\n", encoding="utf-8")
    monkeypatch.setattr(method, "CHECKOUT_DOCS", tmp_path / "no-checkout" / "docs")
    monkeypatch.setattr(method, "installed_docs", lambda: packaged)
    assert method.docs_folder() == packaged

"""Finding MuseScore by version rather than by one fixed name."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from src.musescore_versions import VERIFIED, Versions, status, version_key
from tests.conftest import posix_only


def _fake(directory: Path, name: str, version: str) -> Path:
    path = directory / name
    path.write_text(f"#!/bin/sh\necho 'MuseScore4 {version}'\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _versions(tmp_path: Path, *installed: tuple[str, str]) -> Versions:
    folder = tmp_path / "opt"
    folder.mkdir()
    for name, version in installed:
        _fake(folder, name, version)
    return Versions(tmp_path / "workspace", platform="linux",
                    locations=(str(folder / "*.AppImage"),), names=(), search_path=False)


@posix_only
def test_the_newest_installation_is_chosen(tmp_path: Path) -> None:
    """An update installs a new AppImage beside the old one; the new one is used."""
    versions = _versions(tmp_path, ("MuseScore-4.6.2.AppImage", "4.6.2"),
                         ("MuseScore-4.8.0.AppImage", "4.8.0"),
                         ("MuseScore-4.7.4.AppImage", "4.7.4"))
    chosen = versions.choose()
    assert chosen is not None
    assert chosen.version == "4.8.0"


@posix_only
def test_a_named_executable_overrides_the_choice(tmp_path: Path) -> None:
    versions = _versions(tmp_path, ("MuseScore-4.8.0.AppImage", "4.8.0"))
    older = _fake(tmp_path, "mscore-old", "4.5.0")
    chosen = versions.choose(str(older))
    assert chosen is not None and chosen.version == "4.5.0"


def test_musescore_3_and_versions_below_the_minimum_are_not_chosen(tmp_path: Path) -> None:
    versions = _versions(tmp_path, ("MuseScore-3.6.2.AppImage", "3.6.2"),
                         ("MuseScore-4.2.0.AppImage", "4.2.0"))
    assert versions.choose() is None


def test_a_link_and_its_target_count_once(tmp_path: Path) -> None:
    versions = _versions(tmp_path, ("MuseScore-4.7.4.AppImage", "4.7.4"))
    link = tmp_path / "opt" / "mscore4portable.AppImage"
    os.symlink(tmp_path / "opt" / "MuseScore-4.7.4.AppImage", link)
    assert len(versions.candidates()) == 1


@posix_only
def test_versions_are_cached_until_the_file_changes(tmp_path: Path) -> None:
    versions = _versions(tmp_path, ("MuseScore-4.7.4.AppImage", "4.7.4"))
    program = tmp_path / "opt" / "MuseScore-4.7.4.AppImage"
    assert versions.version_of(str(program)) == "4.7.4"
    cache = (tmp_path / "workspace" / "musescore-versions.json").read_text()
    assert "4.7.4" in cache
    _fake(tmp_path / "opt", "MuseScore-4.7.4.AppImage", "4.7.40")   # same path, new file
    assert Versions(tmp_path / "workspace").version_of(str(program)) == "4.7.40"


def test_status_names_verified_untested_and_too_old() -> None:
    assert status(VERIFIED[0])["status"] == "verified"
    assert status("4.9.1")["status"] == "untested"
    assert "check_musescore_update" in status("4.9.1")["message"]
    assert status("4.9.1", verified_here=("4.9.1",))["status"] == "verified_here"
    assert status("4.3.0")["status"] == "too_old"
    assert status(None)["status"] == "unknown"


def test_a_version_passed_here_is_remembered(tmp_path: Path) -> None:
    versions = Versions(tmp_path, platform="linux", locations=(), names=(), search_path=False)
    versions.mark_verified("4.9.1")
    assert Versions(tmp_path).verified_here == ("4.9.1",)


def test_version_numbers_compare_as_numbers() -> None:
    assert version_key("4.10.0") > version_key("4.9.9")
    assert version_key("4.7") < version_key("4.7.4")


@posix_only
def test_a_musescore_on_the_path_is_found_by_its_own_name(tmp_path: Path, monkeypatch) -> None:
    """An AppImage dropped in a folder on the PATH, with no link to it."""
    folder = tmp_path / "bin"
    folder.mkdir()
    _fake(folder, "MuseScore-Studio-4.7.5.AppImage", "4.7.5")
    monkeypatch.setenv("PATH", str(folder))
    versions = Versions(tmp_path / "workspace", platform="linux", locations=(), names=())
    chosen = versions.choose()
    assert chosen is not None and chosen.version == "4.7.5"


def _appimage(directory: Path, version: str) -> Path:
    """A stand-in AppImage: a shell script, taken for one by ``is_appimage``.

    It answers ``--appimage-extract`` by unpacking an ``AppRun`` that prints the
    version, and anything else - as a real AppImage that cannot mount - with
    FUSE's error and 127.
    """
    path = directory / f"MuseScore-{version}.AppImage"
    script = ("#!/bin/sh\n"
              'if [ "$1" = "--appimage-extract" ]; then\n'
              "  mkdir -p squashfs-root\n"
              f"  printf '#!/bin/sh\\necho MuseScore4 {version}\\n' > squashfs-root/AppRun\n"
              "  chmod +x squashfs-root/AppRun\n"
              "  exit 0\n"
              "fi\n"
              "echo 'fusermount: mount failed: Operation not permitted' >&2\n"
              "exit 127\n")
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


@posix_only
def test_an_appimage_that_cannot_mount_is_run_unpacked(tmp_path: Path, monkeypatch) -> None:
    """Started with no new privileges, an AppImage cannot mount itself: unpack it."""
    from src import musescore_versions as module

    marked = tmp_path / "marked"
    marked.write_bytes(b"\x7fELF" + b"\0" * 4 + b"AI\x02" + b"\0" * 8)
    assert module.is_appimage(marked) and not module.is_appimage(tmp_path / "missing")
    image = _appimage(tmp_path, "4.7.6")
    assert not module.is_appimage(image)
    monkeypatch.setattr(module, "is_appimage", lambda path: True)
    monkeypatch.setattr(module, "fuse_can_mount", lambda: False)
    folder = tmp_path / "unpacked"
    program = module.launcher(str(image), folder=folder)
    assert program.endswith("AppRun") and Path(program).is_file()
    assert module.launcher(str(image), folder=folder) == program     # unpacked once
    assert not [item for item in folder.iterdir() if item.name.startswith(".unpacking")]
    # the same build installed elsewhere shares the copy
    elsewhere = tmp_path / "opt"
    elsewhere.mkdir()
    twin = elsewhere / image.name
    twin.write_bytes(image.read_bytes())
    twin.chmod(0o755)
    assert module.launcher(str(twin), folder=folder) == program
    # replaced in place by another build: unpacked afresh, the old copy removed
    image.write_text(image.read_text(encoding="utf-8").replace("4.7.6", "4.7.60"),
                     encoding="utf-8")
    updated = module.launcher(str(image), folder=folder)
    assert updated != program and Path(updated).is_file()
    assert not Path(program).exists()
    assert [item.name for item in folder.iterdir()] == [Path(updated).parent.name]
    monkeypatch.setattr(module, "fuse_can_mount", lambda: True)
    assert module.launcher(str(image), folder=folder) == str(image.resolve())


@posix_only
def test_a_version_that_could_not_be_read_is_asked_again(tmp_path: Path, monkeypatch) -> None:
    """A failed answer - FUSE refusing, a copy still being written - is not kept."""
    from src import musescore_versions as module

    image = _appimage(tmp_path, "4.7.6")
    monkeypatch.setattr(module, "is_appimage", lambda path: True)
    monkeypatch.setattr(module, "EXTRACTED", tmp_path / "unpacked")
    monkeypatch.setattr(module, "fuse_can_mount", lambda: True)     # run as it is: 127
    versions = Versions(tmp_path / "workspace", platform="linux", locations=(),
                        names=(), search_path=False)
    assert versions.version_of(str(image)) is None
    monkeypatch.setattr(module, "fuse_can_mount", lambda: False)    # unpacked: answers
    assert versions.version_of(str(image)) == "4.7.6"


def test_the_check_command_is_spelled_for_this_platform() -> None:
    from src.musescore_versions import CHECK_COMMAND

    python = r".venv\Scripts\python.exe" if os.name == "nt" else ".venv/bin/python"
    assert CHECK_COMMAND.startswith(python + " ")

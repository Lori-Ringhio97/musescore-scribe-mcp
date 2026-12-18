"""Runtime configuration loaded from environment variables.

Security defaults
-----------------

* ``MUSESCORE_MCP_HOST`` is where this server connects to the bridge, and it
  must be a loopback address unless ``MUSESCORE_MCP_ALLOW_REMOTE=1`` is set
  explicitly: the connection is not encrypted and carries the session token,
  so a typo in an environment file cannot send either across a network. (The
  bridge's own listening socket is MuseScore's, opened by the QML plugin.)
* Filesystem access is limited to the canonical workspace plus roots named in
  ``MUSESCORE_MCP_ALLOWED_ROOTS``. The process working directory is *not*
  allowed implicitly; add it deliberately if a client needs it.
* Paths are resolved to their canonical form before the allow-list is checked,
  and the final component's parent chain is re-checked after symlink
  resolution, so a symlink inside an allowed root cannot escape it.
* A session token is created on first use, kept in the workspace, and required
  by the QML bridge for every command. It is never logged.
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ConfigurationError, PathNotAllowedError

#: The folder the workspace lives in, under the platform's data directory.
APP_DIR_NAME = "musescore-mcp"


def default_workspace() -> Path:
    """Where the workspace lives when ``MUSESCORE_MCP_WORKSPACE`` does not say.

    The platform's own place for application data - ``~/.local/share`` (or
    ``$XDG_DATA_HOME``) on Linux, ``~/Library/Application Support`` on macOS,
    ``%LOCALAPPDATA%`` on Windows - rather than a hidden folder in the home
    directory. It holds the canonical scores, their history and checkpoints,
    the MuseScore version cache, and the session token the installed plugin
    authenticates with.
    """
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_DIR_NAME / "workspace"


def _move_old_workspace(target: Path) -> None:
    """Move a workspace left in ``~/.musescore-mcp`` to its current place.

    Moved rather than started afresh, because it holds the session token the
    installed plugin was provisioned with: a new token would lock the plugin
    out until it is installed again.
    """
    old_root = Path.home() / ".musescore-mcp"
    old = old_root / "workspace"
    if not old.is_dir() or target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(old), str(target))
    try:
        old_root.rmdir()
    except OSError:
        pass


DEFAULT_MAX_PAYLOAD_BYTES = 8 * 1024 * 1024
DEFAULT_WORKSPACE_MAX_BYTES = 4 * 1024 * 1024 * 1024
TOKEN_ENV_VAR = "MUSESCORE_MCP_SESSION_TOKEN"
TOKEN_FILE_NAME = ".session-token"


def _read_token(path: Path) -> str:
    """The token kept in ``path``, or ``""`` if there is none to read."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _split_paths(value: str) -> list[Path]:
    return [
        Path(item).expanduser().resolve()
        for item in value.split(os.pathsep)
        if item.strip()
    ]


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, got {raw!r}") from exc
    return max(minimum, min(maximum, value))


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number, got {raw!r}") from exc
    return max(minimum, min(maximum, value))


def is_loopback(host: str) -> bool:
    """Return True when ``host`` can only be reached from this machine."""
    normalized = host.strip().strip("[]")
    if normalized.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _detect_musescore_candidates() -> list[str]:
    if sys.platform == "darwin":
        return [
            "/Applications/MuseScore 4.app/Contents/MacOS/mscore",
            "/Applications/MuseScore Studio 4.app/Contents/MacOS/mscore",
            "mscore",
            "musescore4",
            "musescore",
        ]
    if os.name == "nt":
        return [
            r"C:\Program Files\MuseScore 4\bin\MuseScore4.exe",
            r"C:\Program Files\MuseScore Studio 4\bin\MuseScore4.exe",
            "MuseScore4.exe",
            "mscore.exe",
        ]
    return [
        "musescore4",
        "mscore4portable",
        "musescore4portable",
        "mscore",
        "musescore",
        "MuseScore4",
        "/usr/local/bin/mscore4portable",
    ]


@dataclass(frozen=True, slots=True)
class Settings:
    websocket_host: str
    websocket_port: int
    connect_timeout_seconds: float
    command_timeout_seconds: float
    max_websocket_payload_bytes: int
    workspace_dir: Path
    allowed_roots: tuple[Path, ...]
    musescore_executable: str | None
    musescore_candidates: tuple[str, ...]
    export_timeout_seconds: float
    live_chunk_measures: int
    live_max_events_per_chunk: int
    log_level: str
    session_token: str = field(default="", repr=False, compare=False)
    allow_remote_bridge: bool = False
    workspace_max_bytes: int = DEFAULT_WORKSPACE_MAX_BYTES
    workspace_lock_timeout_seconds: float = 30.0
    #: Choose the newest installed MuseScore rather than the first name found.
    #: On in real use (``from_env``); off where a caller builds Settings itself.
    discover_musescore: bool = False

    @property
    def websocket_uri(self) -> str:
        host = self.websocket_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"          # an IPv6 address, as ::1, is bracketed in a URI
        return f"ws://{host}:{self.websocket_port}"

    @property
    def loopback_only(self) -> bool:
        return is_loopback(self.websocket_host)

    def public_summary(self) -> dict[str, object]:
        """Non-secret configuration suitable for logs and MCP responses."""
        return {
            "websocket_uri": self.websocket_uri,
            "loopback_only": self.loopback_only,
            "allow_remote_bridge": self.allow_remote_bridge,
            "workspace_dir": str(self.workspace_dir),
            "allowed_roots": [str(item) for item in self.allowed_roots],
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "command_timeout_seconds": self.command_timeout_seconds,
            "max_websocket_payload_bytes": self.max_websocket_payload_bytes,
            "workspace_max_bytes": self.workspace_max_bytes,
            "workspace_lock_timeout_seconds": self.workspace_lock_timeout_seconds,
            "live_chunk_measures": self.live_chunk_measures,
            "live_max_events_per_chunk": self.live_max_events_per_chunk,
            "musescore_executable": self.musescore_executable,
            "discover_musescore": self.discover_musescore,
            "session_token_configured": bool(self.session_token),
        }

    @classmethod
    def from_env(cls) -> Settings:
        explicit_workspace = os.environ.get("MUSESCORE_MCP_WORKSPACE")
        if explicit_workspace:
            workspace = Path(explicit_workspace).expanduser().resolve()
        else:
            workspace = default_workspace().expanduser().resolve()
            _move_old_workspace(workspace)
        workspace.mkdir(parents=True, exist_ok=True)

        explicit_roots = os.environ.get("MUSESCORE_MCP_ALLOWED_ROOTS", "")
        roots = _split_paths(explicit_roots) if explicit_roots else []
        # The workspace is always allowed. The process working directory is
        # deliberately not: an MCP client can be started from anywhere, and an
        # implicit cwd allow-list would silently expose whatever is there.
        if workspace not in roots:
            roots.append(workspace)

        host = os.environ.get("MUSESCORE_MCP_HOST", "127.0.0.1").strip() or "127.0.0.1"
        allow_remote = _env_flag("MUSESCORE_MCP_ALLOW_REMOTE")
        if not is_loopback(host) and not allow_remote:
            raise ConfigurationError(
                f"MUSESCORE_MCP_HOST={host!r} is not a loopback address. The "
                "MuseScore bridge edits local scores and has no transport "
                "encryption, so a non-loopback bind must be requested "
                "explicitly with MUSESCORE_MCP_ALLOW_REMOTE=1."
            )

        token = os.environ.get(TOKEN_ENV_VAR, "").strip()
        if not token:
            token = cls._load_or_create_token(workspace)

        executable = os.environ.get("MUSESCORE_EXECUTABLE") or None
        return cls(
            websocket_host=host,
            websocket_port=_env_int(
                "MUSESCORE_MCP_PORT", 8765, minimum=1, maximum=65535
            ),
            connect_timeout_seconds=_env_float(
                "MUSESCORE_MCP_CONNECT_TIMEOUT", 5.0, minimum=0.5, maximum=120.0
            ),
            command_timeout_seconds=_env_float(
                "MUSESCORE_MCP_COMMAND_TIMEOUT", 45.0, minimum=1.0, maximum=1800.0
            ),
            max_websocket_payload_bytes=_env_int(
                "MUSESCORE_MCP_MAX_PAYLOAD_BYTES",
                DEFAULT_MAX_PAYLOAD_BYTES,
                minimum=64 * 1024,
                # The QML bridge enforces the same ceiling; see
                # ``maximumMessageBytes`` in musescore-mcp-websocket.qml.
                maximum=DEFAULT_MAX_PAYLOAD_BYTES,
            ),
            workspace_dir=workspace,
            allowed_roots=tuple(roots),
            musescore_executable=executable,
            musescore_candidates=tuple(_detect_musescore_candidates()),
            discover_musescore=_env_flag("MUSESCORE_MCP_DISCOVER", True),
            export_timeout_seconds=_env_float(
                "MUSESCORE_MCP_EXPORT_TIMEOUT", 180.0, minimum=5.0, maximum=3600.0
            ),
            live_chunk_measures=_env_int(
                "MUSESCORE_MCP_LIVE_CHUNK_MEASURES", 4, minimum=1, maximum=128
            ),
            live_max_events_per_chunk=_env_int(
                "MUSESCORE_MCP_LIVE_MAX_EVENTS", 20000, minimum=100, maximum=1_000_000
            ),
            log_level=os.environ.get("MUSESCORE_MCP_LOG_LEVEL", "INFO").upper(),
            session_token=token,
            allow_remote_bridge=allow_remote,
            workspace_max_bytes=_env_int(
                "MUSESCORE_MCP_WORKSPACE_MAX_BYTES",
                DEFAULT_WORKSPACE_MAX_BYTES,
                minimum=0,
                maximum=1 << 42,
            ),
            workspace_lock_timeout_seconds=_env_float(
                "MUSESCORE_MCP_WORKSPACE_LOCK_TIMEOUT", 30.0, minimum=0.1, maximum=600.0
            ),
        )

    @staticmethod
    def _load_or_create_token(workspace: Path) -> str:
        """Read the shared session token, creating it on first use.

        The token lives beside the workspace so that the Python server and the
        QML plugin - which cannot receive command-line arguments - agree on it
        without the user copying anything. It is written with owner-only
        permissions where the platform supports them.

        It is written whole into a file of its own beside the token and linked
        into place, so that the file never holds half a token and, when two
        servers start at once on a new workspace, the first one's token is the
        one both keep.
        """
        path = workspace / TOKEN_FILE_NAME
        existing = _read_token(path)
        if existing:
            return existing
        token = secrets.token_urlsafe(32)
        try:
            # mkstemp makes the file readable and writable by its owner only.
            handle, name = tempfile.mkstemp(prefix=TOKEN_FILE_NAME + ".", dir=workspace)
            written = Path(name)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(token + "\n")
                try:
                    os.link(written, path)          # refused if a token is there
                except FileExistsError:
                    if not _read_token(path):       # an empty file is no token
                        os.replace(written, path)
                except OSError:                     # a file system without links
                    if not path.exists():
                        os.replace(written, path)
            finally:
                written.unlink(missing_ok=True)
        except OSError:
            # A read-only workspace still gets a working in-memory token; the
            # bridge simply cannot be authenticated in that configuration.
            return token
        return _read_token(path) or token

    # ------------------------------------------------------------ filesystem
    def resolve_allowed_path(
        self,
        path: str | Path,
        *,
        must_exist: bool = False,
        create_parent: bool = False,
    ) -> Path:
        """Resolve ``path`` and confirm it stays inside an allowed root.

        Resolution is done with symlinks followed, and the check is applied to
        the fully canonical path, so neither ``..`` traversal nor a symlink
        planted inside an allowed root can reach outside the allow-list.
        """
        raw = Path(path).expanduser()
        if "\x00" in str(raw):
            raise PathNotAllowedError("Path contains a null byte")
        resolved = raw.resolve(strict=False)
        # ``resolve`` already normalizes ``..`` and follows symlinks for the
        # parts that exist. For a not-yet-created file the parent chain is what
        # matters, so it is canonicalized separately.
        anchor = resolved if resolved.exists() else resolved.parent.resolve(strict=False)
        if not self._within_allowed(resolved) or not self._within_allowed(anchor):
            raise PathNotAllowedError(
                f"Path is outside the configured allow-list: {resolved}",
                details={
                    "allowed_roots": [str(item) for item in self.allowed_roots],
                    "hint": (
                        "Add the directory to MUSESCORE_MCP_ALLOWED_ROOTS, or "
                        "write inside the canonical workspace."
                    ),
                },
            )
        if must_exist and not resolved.exists():
            # said in words: a bare path is all a client shows of the error, and
            # it reads like the answer rather than the complaint
            missing = next((part for part in (resolved, *resolved.parents)
                            if part.parent.exists()), resolved)
            where = (f"; the folder {missing} is missing" if missing != resolved else "")
            raise FileNotFoundError(f"No such file or folder: {resolved}{where}")
        if create_parent:
            resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def _within_allowed(self, candidate: Path) -> bool:
        for root in self.allowed_roots:
            try:
                canonical_root = root.resolve(strict=False)
            except OSError:
                continue
            if candidate == canonical_root:
                return True
            try:
                candidate.relative_to(canonical_root)
            except ValueError:
                continue
            return True
        return False

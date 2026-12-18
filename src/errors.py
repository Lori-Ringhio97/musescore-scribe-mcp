"""Domain-specific exceptions used by the MuseScore MCP server."""

from __future__ import annotations

from typing import Any


class MuseScoreMCPError(RuntimeError):
    """Base exception for predictable server failures."""

    code = "MUSESCORE_MCP_ERROR"

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return payload


class ConfigurationError(MuseScoreMCPError):
    code = "CONFIGURATION_ERROR"


class PathNotAllowedError(MuseScoreMCPError):
    code = "PATH_NOT_ALLOWED"


class DocumentNotFoundError(MuseScoreMCPError):
    code = "DOCUMENT_NOT_FOUND"


class RevisionConflictError(MuseScoreMCPError):
    code = "REVISION_CONFLICT"


class ScoreValidationError(MuseScoreMCPError):
    code = "SCORE_VALIDATION_ERROR"


class MuseScoreConnectionError(MuseScoreMCPError):
    code = "MUSESCORE_CONNECTION_ERROR"


class MuseScoreProtocolError(MuseScoreMCPError):
    code = "MUSESCORE_PROTOCOL_ERROR"


class MuseScoreBridgeError(MuseScoreMCPError):
    code = "MUSESCORE_BRIDGE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        bridge_code: str | None = None,
        details: Any | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.bridge_code = bridge_code

    def as_dict(self) -> dict[str, Any]:
        payload = super().as_dict()
        if self.bridge_code:
            payload["bridge_code"] = self.bridge_code
        return payload


class MuseScoreCommandTimeout(MuseScoreMCPError):
    code = "MUSESCORE_COMMAND_TIMEOUT"


class MuseScoreExecutableNotFound(MuseScoreMCPError):
    code = "MUSESCORE_EXECUTABLE_NOT_FOUND"


class MuseScoreExportError(MuseScoreMCPError):
    code = "MUSESCORE_EXPORT_ERROR"


class WorkspaceQuotaError(MuseScoreMCPError):
    code = "WORKSPACE_QUOTA_EXCEEDED"


class WorkspaceLockError(MuseScoreMCPError):
    code = "WORKSPACE_LOCK_TIMEOUT"


class MuseScoreAuthenticationError(MuseScoreMCPError):
    code = "MUSESCORE_AUTHENTICATION_FAILED"


class PostconditionError(MuseScoreMCPError):
    """A MuseScore command reported success but the expected result is absent."""

    code = "POSTCONDITION_FAILED"

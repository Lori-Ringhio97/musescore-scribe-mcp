"""MCP tool registration entry points."""

from .connection import setup_connection_tools
from .documents import setup_document_tools
from .engraved import setup_engraved_tools
from .exports import setup_export_tools
from .inspection import setup_inspection_tools
from .instruments import setup_instrument_tools
from .legacy import setup_legacy_tools
from .lifecycle import setup_lifecycle_tools
from .method import setup_method_tools
from .notation import setup_notation_tools
from .omr import omr_available, setup_omr_tools
from .recognize import setup_recognition_tools
from .score_files import setup_score_file_tools

__all__ = [
    "omr_available",
    "setup_connection_tools",
    "setup_document_tools",
    "setup_engraved_tools",
    "setup_export_tools",
    "setup_inspection_tools",
    "setup_instrument_tools",
    "setup_legacy_tools",
    "setup_lifecycle_tools",
    "setup_method_tools",
    "setup_notation_tools",
    "setup_omr_tools",
    "setup_recognition_tools",
    "setup_score_file_tools",
]

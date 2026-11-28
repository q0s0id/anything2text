"""anything2text: turn files into complete, AI-readable JSON and Markdown."""
__version__ = "0.3.0"

from .core import Blob, Report, Options  # noqa: F401
from .registry import convert_file, convert_bytes, all_converters  # noqa: F401

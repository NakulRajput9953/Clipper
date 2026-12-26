"""Top-level package alias for backend.app.

Enables running commands like 'python -m app.pipeline.transcribe' directly
from the repository root without manually setting PYTHONPATH.
"""

from backend import app as _backend_app
from backend.app import *  # noqa: F403

# Keep both `app.pipeline` and new `app.sources` module commands available.
__path__ = list(_backend_app.__path__)

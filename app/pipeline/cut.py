"""Compatibility entry point for the Stage 3 clip-cutting command.

This small wrapper lets the documented ``python -m app.pipeline.cut`` command
reuse the implementation that lives with the backend application package.
"""

from backend.app.pipeline.cut import main

if __name__ == "__main__":
    main()

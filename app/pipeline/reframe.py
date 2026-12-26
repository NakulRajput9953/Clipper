"""Compatibility entry point for the Stage 4 reframe command.

It keeps ``python -m app.pipeline.reframe`` working.
The implementation remains in the backend package.
"""

from backend.app.pipeline.reframe import main

if __name__ == "__main__":
    main()

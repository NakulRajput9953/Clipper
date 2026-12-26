"""Command-line and module alias for Stage 2 select_moments.

Re-exports select_moments and provides the CLI entrypoint when running
as 'uv run python -m app.pipeline.select_moments <transcript_path>'.
"""

from backend.app.pipeline.select_moments import (
    MomentList,
    filter_and_rank,
    main,
    select_moments,
    snap_to_word_boundary,
)

__all__ = [
    "MomentList",
    "filter_and_rank",
    "main",
    "select_moments",
    "snap_to_word_boundary",
]

if __name__ == "__main__":
    main()

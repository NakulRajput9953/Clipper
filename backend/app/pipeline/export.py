"""Stage 6: Export and storage cleanup.

Finalizes rendered clips into storage/outputs and cleans up intermediate
artifacts from storage/work.
"""

from pathlib import Path


def export_clips(
    source_clips: list[Path],
    destination_dir: Path,
    job_id: str,
) -> list[Path]:
    """Copy or move finished clips into permanent output storage.

    Args:
        source_clips: List of paths to final rendered clips.
        destination_dir: Path to storage/outputs/{job_id}/.
        job_id: Unique job identifier.

    Returns:
        List of paths to finalized clips in storage/outputs.
    """
    raise NotImplementedError("Stage 6: Export packaging will be implemented in Stage 6.")


def cleanup_work_dir(work_dir: Path) -> None:
    """Safely remove temporary working files (extracted audio, chunks, logs).

    Args:
        work_dir: Path to the job's temporary directory in storage/work/{job_id}/.
    """
    raise NotImplementedError("Stage 6: Cleanup will be implemented in Stage 6.")

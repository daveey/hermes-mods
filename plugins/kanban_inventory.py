"""Local board replicas are retired; enumerate boards through Aurora CP."""
from pathlib import Path


def board_db_files(directory, *, include_unreadable=False, reuse_validated=False) -> list[Path]:
    raise RuntimeError('Local Kanban inventory is retired; use Aurora CP board inventory')

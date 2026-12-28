"""Imports scripts/preprocess.py (which itself imports scripts/espn_positions.py
as a top-level module), so the pipeline reuses exactly the transforms that
built the committed 2025-26 parquet files. Same sys.path approach as
scripts/ingest_live_data.py has always used."""

import sys
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import preprocess  # noqa: E402

__all__ = ["preprocess"]

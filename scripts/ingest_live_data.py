"""Kept for familiarity: a thin wrapper around pipeline.manual_load, which
replaced this script's old TRUNCATE-and-reload (design doc §4.3.6).

    PIPELINE_DATABASE_URL=... .venv/bin/python3 scripts/ingest_live_data.py \\
        <player.xlsx> <team.xlsx>

It loads only on a full validation pass, from a clean checkout at the head
of main. There is no flag to skip either check.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.manual_load import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())

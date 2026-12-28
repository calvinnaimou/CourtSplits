"""Season labels ("2025-26"), worked out from game_id.

NBA game IDs are 8 digits: one digit for the game type (2 regular season,
4 playoffs, ...), then two digits for the season's starting year, then the
game number -- 22500001 is a 2025-26 regular-season game, 62600001 the
2026-27 NBA Cup final. This is the single place that rule lives; the data
layer, query engine and (later) the live-data pipeline all call it.
"""

from collections.abc import Iterable

import pandas as pd


def season_of(game_id) -> str:
    """22600001 -> "2026-27". Raises ValueError for anything that isn't an
    8-digit game_id."""
    text = str(game_id)
    if not (len(text) == 8 and text.isdigit()):
        raise ValueError(f"game_id must be 8 digits, got {game_id!r}")
    start = int(text[1:3])
    return f"20{start:02d}-{(start + 1) % 100:02d}"


def add_season_column(df: pd.DataFrame) -> pd.DataFrame:
    """Copy of df with a "season" column. Only the handful of distinct
    game_ids get passed through season_of(), not every row."""
    out = df.copy()
    if out.empty:
        out["season"] = pd.Series(dtype="string")
        return out
    labels = {gid: season_of(gid) for gid in out["game_id"].unique()}
    out["season"] = out["game_id"].map(labels).astype("string")
    return out


def sorted_seasons(seasons: Iterable[str]) -> list[str]:
    """Distinct seasons, newest first. "YYYY-YY" labels sort correctly as
    plain strings."""
    return sorted({str(s) for s in seasons}, reverse=True)

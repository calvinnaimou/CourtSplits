"""Live/current-season data, read from Postgres (see db/schema.sql).
Historical seasons come from the committed parquet files instead --
engine/data.py combines both. This module is only ever touched when
DATABASE_URL is set; importing it is always safe (psycopg is imported
lazily inside the fetch functions, never at module load), so local dev, CI,
and the existing test suite are unaffected when there's no database.

Two reads, with very different costs (design doc §2.8):
  fetch_status()   -- one tiny query: the global dataset_version plus each
                      live season's freshness fields. Run at most once a
                      minute, while handling a request.
  fetch_snapshot() -- every row of all three live tables, read inside ONE
                      read-only REPEATABLE READ transaction together with
                      dataset_version, so the three tables always come from
                      the same validated load. Run only when dataset_version
                      has changed (or on a cold start).
Both return None on any failure -- a database hiccup degrades to the last
good data (or historical-only), never a 500.
"""

import logging

import pandas as pd

logger = logging.getLogger(__name__)

_SELECT = {
    "player_boxscore": "SELECT * FROM player_boxscore",
    "player_dnp": "SELECT * FROM player_dnp",
    "team_boxscore": "SELECT * FROM team_boxscore",
}

_DATE_COLUMNS = {
    "player_boxscore": ["date"],
    "player_dnp": ["date"],
    "team_boxscore": ["date"],
}

# Matches the real parquet dtypes (see data/processed/*.parquet) so
# pd.concat-ing historical + live rows in engine/data.py doesn't silently
# upcast a column (e.g. pandas "string" + plain "object" -> "object").
# Date columns are handled separately via _DATE_COLUMNS/pd.to_datetime.
_DTYPES = {
    "player_boxscore": {
        "dataset": "string", "game_id": "int64", "player_id": "int64",
        "player_name": "string", "position": "string", "team": "string",
        "opponent": "string", "venue": "string", "starter": "bool", "min": "float64",
        "fgm": "int64", "fga": "int64", "fg3m": "int64", "fg3a": "int64",
        "ftm": "int64", "fta": "int64", "oreb": "int64", "dreb": "int64",
        "reb": "int64", "ast": "int64", "pf": "int64", "stl": "int64",
        "tov": "int64", "blk": "int64", "pts": "int64", "usage_rate": "float64",
        "days_rest_raw": "string", "is_home": "bool", "days_rest_bucket": "string",
        "pra": "int64", "pts_ast": "int64", "pts_reb": "int64", "reb_ast": "int64",
        "fg2m": "int64", "fg2a": "int64", "fg2_pct": "float64", "season_type": "string",
        "season": "string",
    },
    "player_dnp": {
        "game_id": "int64", "team": "string", "opponent": "string",
        "player_id": "int64", "player_name": "string", "status": "string", "reason": "string",
        "season": "string",
    },
    "team_boxscore": {
        "dataset": "string", "game_id": "int64", "team": "string", "venue": "string",
        "q1": "int64", "q2": "int64", "q3": "int64", "q4": "int64",
        "ot1": "float64", "ot2": "float64", "ot3": "float64", "ot4": "float64", "ot5": "float64",
        "team_points": "int64", "team_min": "int64",
        "fgm": "int64", "fga": "int64", "fg3m": "int64", "fg3a": "int64",
        "ftm": "int64", "fta": "int64", "oreb": "int64", "dreb": "int64",
        "reb": "int64", "ast": "int64", "pf": "int64", "stl": "int64",
        "tov": "int64", "tov_total": "int64", "blk": "int64",
        "poss": "float64", "pace": "float64", "oeff": "float64", "deff": "float64",
        "team_rest_days_raw": "string",
        "starter_1": "string", "starter_2": "string", "starter_3": "string",
        "starter_4": "string", "starter_5": "string",
        "crew_chief": "string", "referee_umpire": "string",
        "opening_odds": "string", "opening_spread": "float64", "opening_total": "float64",
        "line_movement_1": "string", "line_movement_2": "string", "line_movement_3": "string",
        "closing_odds": "string", "closing_spread": "float64", "closing_total": "float64",
        "moneyline": "string", "halftime": "string",
        "box_score_url": "string", "full_game_odds_url": "string",
        "is_home": "bool", "is_back_to_back": "bool", "in_back_to_back": "bool",
        "opponent": "string", "opponent_points": "int64",
        "win": "bool", "margin": "int64", "combined_total": "int64", "season_type": "string",
        "covered_spread_closing": "bool", "covered_spread_opening": "bool",
        "season": "string",
    },
}


LIVE_TABLES = ("player_boxscore", "player_dnp", "team_boxscore")
CONNECT_TIMEOUT_SECONDS = 5

_STATUS_COLUMNS = (
    "season", "loaded_version", "loaded_through", "verified_through",
    "verified_through_version", "last_checked_at", "last_outcome", "last_message",
)


def _connect(database_url: str, repeatable_read: bool = False):
    import psycopg

    conn = psycopg.connect(database_url, connect_timeout=CONNECT_TIMEOUT_SECONDS)
    # Second guard on top of the API's read-only database role (§4.3.2):
    # every transaction this module opens is READ ONLY.
    conn.read_only = True
    if repeatable_read:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    return conn


def _read_status(cur) -> dict:
    cur.execute("SELECT dataset_version FROM dataset_meta WHERE id = 1")
    row = cur.fetchone()
    version = int(row[0]) if row else 0
    cur.execute(f"SELECT {', '.join(_STATUS_COLUMNS)} FROM refresh_state")
    seasons = {r[0]: dict(zip(_STATUS_COLUMNS, r)) for r in cur.fetchall()}
    return {"dataset_version": version, "seasons": seasons}


def fetch_status(database_url: str) -> dict | None:
    """{"dataset_version": int, "seasons": {season: {refresh_state fields}}},
    or None on any failure."""
    try:
        with _connect(database_url) as conn, conn.cursor() as cur:
            return _read_status(cur)
    except Exception:
        logger.exception("live status check failed; keeping current data")
        return None


def _typed_frame(table: str, columns: list[str], rows: list) -> pd.DataFrame:
    df = pd.DataFrame.from_records(rows, columns=columns)
    if df.empty:
        return df
    for col in _DATE_COLUMNS[table]:
        df[col] = pd.to_datetime(df[col])
    return df.astype(_DTYPES[table])


def fetch_snapshot(database_url: str) -> dict | None:
    """{"version": int, "frames": {table: DataFrame}, "loaded_through":
    {season: date}}, all read at one consistent point in time, or None on
    any failure."""
    try:
        with _connect(database_url, repeatable_read=True) as conn, conn.cursor() as cur:
            with conn.transaction():
                status = _read_status(cur)
                frames = {}
                for table in LIVE_TABLES:
                    cur.execute(_SELECT[table])
                    columns = [d.name for d in cur.description]
                    frames[table] = _typed_frame(table, columns, cur.fetchall())
    except Exception:
        logger.exception("live snapshot fetch failed; keeping current data")
        return None
    return {
        "version": status["dataset_version"],
        "frames": frames,
        "loaded_through": {
            season: fields["loaded_through"] for season, fields in status["seasons"].items()
        },
    }

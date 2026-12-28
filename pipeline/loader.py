"""The one-transaction, season-scoped, compare-and-set load (design doc
§2.5.5, §4.3.6). Moved here from scripts/ingest_live_data.py, which used to
TRUNCATE whole tables; now only the active season's rows are replaced, so
completed seasons are never touched.
"""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from pipeline.state import _json, lock

LIVE_TABLES = ("player_boxscore", "player_dnp", "team_boxscore")
LOADED = "loaded"
SUPERSEDED = "superseded"


@dataclass(frozen=True)
class LoadResult:
    status: str
    dataset_version: int | None = None
    reason: str | None = None


def rows_for_insert(df: pd.DataFrame) -> list[tuple]:
    """Plain Python values (int/float/str/bool/date/None), the way psycopg
    wants them -- NaN/NaT/pd.NA all become SQL NULL via the same df.notna()
    check regardless of which one a column uses."""
    df = df.copy()
    for col in [c for c in df.columns if pd.api.types.is_datetime64_any_dtype(df[c])]:
        df[col] = df[col].dt.date
    df = df.astype(object).where(df.notna(), None)
    return [tuple(row) for row in df.itertuples(index=False, name=None)]


def load(conn, *, season: str, frames: dict, run_start_version: int, file_date: date,
         fingerprint: str, content_hash: str, player_file: dict, team_file: dict,
         loaded_through: date, verified_through: date) -> LoadResult:
    """Runs inside the caller's transaction (PgStore._run commits it, or rolls
    it back on any exception -- so a failure partway leaves the previous
    data). Returns SUPERSEDED, writing nothing, if another writer got there
    first."""
    with conn.cursor() as cur:
        lock(cur)
        cur.execute("SELECT dataset_version FROM dataset_meta WHERE id = 1")
        version = int(cur.fetchone()[0])
        if version != run_start_version:
            return LoadResult(SUPERSEDED, reason="dataset_version changed since run start")
        cur.execute("SELECT player_file FROM refresh_state WHERE season = %s", (season,))
        row = cur.fetchone()
        stored = (row[0] or {}).get("file_date") if row else None
        if stored and file_date < date.fromisoformat(stored):
            return LoadResult(SUPERSEDED, reason="files older than the loaded data")

        for table in LIVE_TABLES:
            df = frames[table]
            cur.execute(f"DELETE FROM {table} WHERE season = %s", (season,))
            if len(df):
                columns = list(df.columns)
                sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})"
                cur.executemany(sql, rows_for_insert(df))

        cur.execute("UPDATE dataset_meta SET dataset_version = dataset_version + 1 WHERE id = 1 RETURNING dataset_version")
        new_version = int(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO refresh_state (season, loaded_version, loaded_through, verified_through,"
            " verified_through_version, loaded_fingerprint, loaded_content_hash, player_file, team_file, loaded_at)"
            " VALUES (%(season)s, %(v)s, %(lt)s, %(vt)s, %(v)s, %(fp)s, %(ch)s, %(pf)s, %(tf)s, now())"
            " ON CONFLICT (season) DO UPDATE SET loaded_version = EXCLUDED.loaded_version,"
            " loaded_through = EXCLUDED.loaded_through,"
            " verified_through = GREATEST(refresh_state.verified_through, EXCLUDED.verified_through),"
            " verified_through_version = EXCLUDED.verified_through_version,"
            " loaded_fingerprint = EXCLUDED.loaded_fingerprint, loaded_content_hash = EXCLUDED.loaded_content_hash,"
            " player_file = EXCLUDED.player_file, team_file = EXCLUDED.team_file, loaded_at = EXCLUDED.loaded_at",
            {"season": season, "v": new_version, "lt": loaded_through, "vt": verified_through,
             "fp": fingerprint, "ch": content_hash, "pf": _json(player_file), "tf": _json(team_file)},
        )
    return LoadResult(LOADED, dataset_version=new_version)

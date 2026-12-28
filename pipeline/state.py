"""dataset_meta, refresh_state and refresh_runs (design doc §2.4.3, §2.5.5).

Concurrency rules, all enforced here and in loader.py:
  1. Every transaction that writes live tables, dataset_meta or
     refresh_state first takes the same pg_advisory_xact_lock(LOCK_KEY).
  2. A run snapshots (dataset_version, loaded_fingerprint, loaded_through,
     player_file) at its start -- read_run_start().
  3./4. Loads and Path D0 fingerprint writes are compare-and-set against
     that dataset_version.
  5. verified_through only moves forward (GREATEST), and only together with
     the dataset_version it was computed against.
  6. Outcomes only move forward by run start time.
  7. Each conditional write returns whether it wrote, so the orchestrator
     pings only after actually writing "current".
refresh_runs rows are always appended (no lock: nothing reads them for
decisions).

Each method opens its own short connection -- never one session held for
the whole run, so no lock and no awake compute while downloading or
calling ESPN. psycopg is imported lazily, like engine/live_db.py.
"""

import time
from dataclasses import dataclass
from datetime import date, datetime

LOCK_KEY = 7_262_026_001  # arbitrary constant shared by every writer
CONNECT_TIMEOUT_SECONDS = 15
CONNECT_ATTEMPTS = 3


class StateError(Exception):
    """The database couldn't be reached or a state query failed."""


@dataclass(frozen=True)
class RunStart:
    dataset_version: int
    loaded_fingerprint: str | None
    loaded_content_hash: str | None
    loaded_through: date | None
    verified_through: date | None
    player_file: dict | None
    last_outcome: str | None
    last_outcome_fingerprint: str | None
    stored_game_ids: frozenset

    @property
    def stored_file_date(self) -> date | None:
        value = (self.player_file or {}).get("file_date")
        return date.fromisoformat(value) if value else None


def connect(database_url: str, attempts: int = CONNECT_ATTEMPTS, sleep=time.sleep):
    import psycopg

    for attempt in range(1, attempts + 1):
        try:
            return psycopg.connect(database_url, connect_timeout=CONNECT_TIMEOUT_SECONDS)
        except psycopg.OperationalError as exc:
            if attempt == attempts:
                raise StateError(f"database unreachable ({type(exc).__name__})") from None
            sleep(2 ** attempt)


def lock(cur) -> None:
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))


def _json(value):
    from psycopg.types.json import Jsonb

    return None if value is None else Jsonb(value)


class PgStore:
    def __init__(self, database_url: str, sleep=time.sleep):
        self._url = database_url
        self._sleep = sleep

    def _run(self, fn):
        """fn(conn, cur) in one transaction: committed if it returns,
        rolled back if it raises."""
        import psycopg

        conn = connect(self._url, sleep=self._sleep)
        try:
            with conn, conn.cursor() as cur:
                return fn(conn, cur)
        except psycopg.Error as exc:
            raise StateError(f"state query failed ({type(exc).__name__})") from None
        finally:
            conn.close()

    def ensure_season(self, season: str, initial_verified_through: date) -> None:
        def fn(conn, cur):
            lock(cur)
            cur.execute(
                "INSERT INTO refresh_state (season, verified_through) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (season, initial_verified_through),
            )
        self._run(fn)

    def read_run_start(self, season: str) -> RunStart:
        def fn(conn, cur):
            cur.execute("SELECT dataset_version FROM dataset_meta WHERE id = 1")
            version = int(cur.fetchone()[0])
            cur.execute(
                "SELECT loaded_fingerprint, loaded_content_hash, loaded_through, verified_through, player_file,"
                " last_outcome, last_outcome_fingerprint FROM refresh_state WHERE season = %s", (season,),
            )
            row = cur.fetchone() or (None,) * 7
            cur.execute("SELECT DISTINCT game_id FROM team_boxscore WHERE season = %s", (season,))
            ids = frozenset(r[0] for r in cur.fetchall())
            return RunStart(version, row[0], row[1], row[2], row[3], row[4], row[5], row[6], ids)
        return self._run(fn)

    def read_freshness(self, season: str) -> tuple:
        """(verified_through, dataset_version) read together."""
        def fn(conn, cur):
            cur.execute(
                "SELECT s.verified_through, m.dataset_version FROM refresh_state s, dataset_meta m"
                " WHERE s.season = %s AND m.id = 1", (season,),
            )
            row = cur.fetchone()
            return (row[0], int(row[1])) if row else (None, None)
        return self._run(fn)

    def record_fingerprint_no_load(self, season: str, run_start_version: int, fingerprint: str,
                                   player_file: dict, team_file: dict) -> bool:
        """Path D0: only if dataset_version is unchanged since run start."""
        def fn(conn, cur):
            lock(cur)
            cur.execute("SELECT dataset_version FROM dataset_meta WHERE id = 1")
            if int(cur.fetchone()[0]) != run_start_version:
                return False
            cur.execute(
                "UPDATE refresh_state SET loaded_fingerprint = %s, player_file = %s, team_file = %s"
                " WHERE season = %s", (fingerprint, _json(player_file), _json(team_file), season),
            )
            return cur.rowcount == 1
        return self._run(fn)

    def advance_freshness(self, season: str, new_verified_through: date, computed_version: int) -> bool:
        def fn(conn, cur):
            lock(cur)
            cur.execute("SELECT dataset_version FROM dataset_meta WHERE id = 1")
            if int(cur.fetchone()[0]) != computed_version:
                return False
            cur.execute(
                "UPDATE refresh_state SET verified_through = GREATEST(verified_through, %s),"
                " verified_through_version = %s WHERE season = %s",
                (new_verified_through, computed_version, season),
            )
            return cur.rowcount == 1
        return self._run(fn)

    def record_outcome(self, season: str, run_started_at: datetime, outcome: str, message: str | None,
                       fingerprint: str | None, keep_message: bool = False) -> bool:
        def fn(conn, cur):
            lock(cur)
            message_sql = "last_message" if keep_message else "%(message)s"
            cur.execute(
                "UPDATE refresh_state SET last_checked_at = now(), last_outcome_started_at = %(started)s,"
                " last_outcome = %(outcome)s, last_outcome_fingerprint = %(fingerprint)s,"
                f" last_message = {message_sql}"
                " WHERE season = %(season)s"
                " AND (last_outcome_started_at IS NULL OR last_outcome_started_at <= %(started)s)",
                {"started": run_started_at, "outcome": outcome, "fingerprint": fingerprint,
                 "message": message, "season": season},
            )
            return cur.rowcount == 1
        return self._run(fn)

    def append_run(self, row: dict) -> None:
        def fn(conn, cur):
            cur.execute(
                "INSERT INTO refresh_runs (run_id, started_at, finished_at, season, git_sha, outcome, fingerprint,"
                " fixes, omissions, warnings, discrepancies, game_id_changes_applied)"
                " VALUES (%(run_id)s, %(started_at)s, %(finished_at)s, %(season)s, %(git_sha)s, %(outcome)s,"
                " %(fingerprint)s, %(fixes)s, %(omissions)s, %(warnings)s, %(discrepancies)s,"
                " %(game_id_changes_applied)s)",
                {**row, **{k: _json(row.get(k)) for k in
                           ("fixes", "omissions", "warnings", "discrepancies", "game_id_changes_applied")}},
            )
        self._run(fn)

    def load(self, **kwargs):
        from pipeline import loader

        return self._run(lambda conn, cur: loader.load(conn, **kwargs))


def file_metadata(drive_file, file_date: date) -> dict:
    """refresh_state.player_file / team_file: name, MD5, Drive ID and
    modified time (both null for a manual load), plus the filename date the
    'never older than what's loaded' rules compare against."""
    return {**drive_file.metadata(), "file_date": file_date.isoformat()}


__all__ = ["PgStore", "RunStart", "StateError", "connect", "lock", "file_metadata", "LOCK_KEY"]

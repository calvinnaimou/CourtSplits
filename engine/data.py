"""Loads the game data the query engine works on, and keeps it consistent.

Historical seasons live in the committed parquet files under
data/processed/ and never change, so they stay behind a plain lru_cache.
Without DATABASE_URL set (local dev, CI, the test suite) that's all there
is: every accessor returns the historical frames, plus an in-memory
"season" column worked out from game_id (engine/seasons.py).

With DATABASE_URL set, live seasons are read from Postgres and combined
with the historical rows into one immutable *snapshot* (design doc §2.8):

- All three live tables are read in one transaction, together with the
  dataset_version they belong to, so a snapshot never mixes two loads.
- At most once a minute (LIVE_CHECK_INTERVAL_SECONDS), while handling a
  request, a tiny status query checks dataset_version. Only when it has
  changed is a new snapshot downloaded; otherwise just the small status
  record (freshness, last pipeline outcome) is replaced. No background
  thread, so the database can pause when the site is idle.
- One download at a time: a request that arrives during a download keeps
  using the current snapshot. Only a request with no live snapshot at all
  (a cold start) waits for it.
- Failures are never cached as data. If the database is unreachable, the
  last good snapshot keeps being served; with none, historical-only, and
  data_status() says so.
- Each request binds one (snapshot, status) pair up front (see
  bind_request() and the middleware in api/main.py), so code that calls
  the accessors several times in one request -- game_detail() calls each
  of them twice -- can't see two different versions.
"""

import contextvars
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import pandas as pd

from engine.live_db import fetch_snapshot, fetch_status
from engine.seasons import add_season_column, sorted_seasons

PROCESSED = Path(__file__).resolve().parent.parent / "data" / "processed"

# Primary keys (what a live row replaces) and the sort order combined frames
# get, per table -- the same as before the snapshot rewrite.
_TABLE_KEYS = {
    "player_boxscore": (["game_id", "player_id"], ["player_id", "date"]),
    "player_dnp": (["game_id", "player_id"], ["player_id", "date"]),
    "team_boxscore": (["game_id", "team"], ["team", "date"]),
}


def _check_interval_seconds() -> float:
    return float(os.environ.get("LIVE_CHECK_INTERVAL_SECONDS", 60))


@lru_cache
def _historical_player_boxscore() -> pd.DataFrame:
    return add_season_column(pd.read_parquet(PROCESSED / "player_boxscore.parquet"))


@lru_cache
def _historical_player_dnp() -> pd.DataFrame:
    return add_season_column(pd.read_parquet(PROCESSED / "player_dnp.parquet"))


@lru_cache
def _historical_team_boxscore() -> pd.DataFrame:
    return add_season_column(pd.read_parquet(PROCESSED / "team_boxscore.parquet"))


_HISTORICAL = {
    "player_boxscore": _historical_player_boxscore,
    "player_dnp": _historical_player_dnp,
    "team_boxscore": _historical_team_boxscore,
}


@dataclass(frozen=True)
class Snapshot:
    """One consistent set of the three frames. Never mutated after it's
    built, so a request holding one can't see it change underneath it."""

    frames: dict[str, pd.DataFrame]
    live: bool  # False = historical parquet only
    version: int | None = None  # dataset_version the live rows came from
    loaded_through: dict[str, date] = field(default_factory=dict)


@lru_cache
def _historical_snapshot() -> Snapshot:
    return Snapshot(frames={table: load() for table, load in _HISTORICAL.items()}, live=False)


def _combine(historical: pd.DataFrame, live: pd.DataFrame, table: str) -> pd.DataFrame:
    if live is None or live.empty:
        return historical
    keys, sort_cols = _TABLE_KEYS[table]
    # keep="last" -- if a game somehow exists in both (it shouldn't: game_ids
    # never repeat across seasons), the live row wins as the fresher one.
    combined = pd.concat([historical, live], ignore_index=True)
    combined = combined.drop_duplicates(subset=keys, keep="last")
    return combined.sort_values(sort_cols).reset_index(drop=True)


def _build_snapshot(fetched: dict) -> Snapshot:
    frames = {
        table: _combine(_HISTORICAL[table](), fetched["frames"].get(table), table)
        for table in _HISTORICAL
    }
    return Snapshot(
        frames=frames,
        live=True,
        version=fetched["version"],
        loaded_through=dict(fetched["loaded_through"]),
    )


@dataclass(frozen=True)
class _Current:
    """What a request binds: the live snapshot (None until one has loaded),
    the latest status record, and whether the last status check worked.
    Replaced as a whole, never edited, so readers always get a matching set."""

    snapshot: Snapshot | None = None
    status: dict | None = None
    status_confirmed: bool = False


class _LiveState:
    def __init__(self):
        self.current = _Current()
        self.last_check: float | None = None
        # Held for a whole check (status query + any snapshot download), so
        # only one thread talks to the database at a time (single flight).
        self.refresh_lock = threading.Lock()


_live = _LiveState()
_bound: contextvars.ContextVar[_Current | None] = contextvars.ContextVar("_bound", default=None)


def live_configured() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def refresh_if_due() -> None:
    """Check the database if the last check is more than the interval old.
    Blocking (does network I/O); the API middleware runs it in a worker
    thread, once per request."""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        return
    has_snapshot = _live.current.snapshot is not None
    # With a snapshot in hand, never wait on another thread's check or
    # download -- just keep serving what we have. Without one (cold start),
    # wait for it, then use whatever it produced.
    if not _live.refresh_lock.acquire(blocking=not has_snapshot):
        return
    try:
        now = time.monotonic()
        if _live.last_check is not None and now - _live.last_check < _check_interval_seconds():
            return
        _live.last_check = now

        status = fetch_status(database_url)
        current = _live.current
        if status is None:
            _live.current = _Current(current.snapshot, current.status, status_confirmed=False)
            return

        snapshot = current.snapshot
        if snapshot is None or snapshot.version != status["dataset_version"]:
            fetched = fetch_snapshot(database_url)
            if fetched is not None:
                snapshot = _build_snapshot(fetched)
        _live.current = _Current(snapshot, status, status_confirmed=True)
    finally:
        _live.refresh_lock.release()


def bind_request() -> contextvars.Token | None:
    """Pin the current (snapshot, status) pair for the rest of this request.
    Call refresh_if_due() first. Returns None (binds nothing) without
    DATABASE_URL, so behavior is unchanged there."""
    if not live_configured():
        return None
    return _bound.set(_live.current)


def unbind_request(token: contextvars.Token | None) -> None:
    if token is not None:
        _bound.reset(token)


def _current() -> _Current:
    """The bound pair inside a request; otherwise (tests, scripts) the
    process-wide one, checked first if a check is due."""
    bound = _bound.get()
    if bound is not None:
        return bound
    if not live_configured():
        return _Current()
    refresh_if_due()
    return _live.current


def _snapshot() -> Snapshot:
    return _current().snapshot or _historical_snapshot()


def player_boxscore() -> pd.DataFrame:
    return _snapshot().frames["player_boxscore"]


def player_dnp() -> pd.DataFrame:
    return _snapshot().frames["player_dnp"]


def team_boxscore() -> pd.DataFrame:
    return _snapshot().frames["team_boxscore"]


def available_seasons() -> list[str]:
    """Every season in the data being served, newest first."""
    frames = _snapshot().frames
    return sorted_seasons(
        set(frames["team_boxscore"]["season"].unique()) | set(frames["player_boxscore"]["season"].unique())
    )


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def data_status() -> dict:
    """Inputs for the "Data through ..." label (GET /data-status). No game
    data, only dates, outcome names and season labels."""
    current = _current()
    snapshot = current.snapshot
    result = {
        "live_configured": live_configured(),
        "live_available": snapshot is not None,
        "status_confirmed": current.status_confirmed,
        "active_season": None,
        "data_through": None,
        "last_checked_at": None,
        "last_outcome": None,
        "seasons": available_seasons(),
    }
    status_seasons = (current.status or {}).get("seasons") or {}
    # The newest season with a successfully loaded dataset. The pipeline
    # creates a season's refresh_state row on its first run, before anything
    # loads (e.g. a new season configured ahead of opening night); until that
    # season loads, the label keeps describing the previous one (§2.7).
    loaded = [s for s, f in status_seasons.items() if f.get("loaded_version") is not None]
    snapshot_loaded = [s for s, d in (snapshot.loaded_through if snapshot else {}).items() if d is not None]
    live_seasons = sorted_seasons(loaded) or sorted_seasons(snapshot_loaded)
    if not live_seasons:
        return result
    season = live_seasons[0]
    fields = status_seasons.get(season, {})
    result["active_season"] = season
    result["last_checked_at"] = _iso(fields.get("last_checked_at"))
    result["last_outcome"] = fields.get("last_outcome")
    if snapshot is not None:
        # §2.8 rule 3: verified_through only describes the data being served
        # if it was computed against this exact snapshot's version; otherwise
        # fall back to the snapshot's own loaded_through, which always does.
        if fields.get("verified_through_version") == snapshot.version and fields.get("verified_through"):
            result["data_through"] = _iso(fields["verified_through"])
        else:
            result["data_through"] = _iso(snapshot.loaded_through.get(season))
    return result


@lru_cache
def teams() -> pd.DataFrame:
    # No live counterpart -- 30 static rows, roster/conference/division
    # don't change mid-season.
    return pd.read_parquet(PROCESSED / "teams.parquet")


def _reset_live_state_for_tests() -> None:
    global _live
    _live = _LiveState()

"""Against a real Postgres: db/schema.sql, db/roles.sql, the pipeline's
state store and loader (pipeline/state.py, pipeline/loader.py), and the
API's snapshot reads (engine/live_db.py, engine/data.py). Skipped unless
TEST_DATABASE_URL is set. All rows are made up (tests/pipeline/synthetic_feed.py).

One-time setup (local Postgres, e.g. Homebrew postgresql@16, with local
passwordless login for the test role -- the Homebrew default):

    createdb courtsplitz_test
    TEST_DATABASE_URL=postgresql://localhost/courtsplitz_test \\
        .venv/bin/python3 -m pytest tests/test_live_db.py -q

The tests (re)apply schema.sql and roles.sql themselves, and drop the
courtsplits_api role again at the end. Use a throwaway database: every
pipeline table in it is dropped and recreated.
"""

import os
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to run")

sys.path.insert(0, str(Path(__file__).resolve().parent / "pipeline"))

LIVE = ("player_boxscore", "player_dnp", "team_boxscore")
STATE = ("dataset_meta", "refresh_state", "refresh_runs")
GRANTED = ("player_boxscore", "player_dnp", "team_boxscore", "dataset_meta", "refresh_state")
API_ROLE = "courtsplits_api"
SEASON = "2026-27"


def sql(statement, params=None, url=None):
    import psycopg

    with psycopg.connect(url or TEST_DATABASE_URL, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute(statement, params)
        return cur.fetchall() if cur.description else None


def psql_file(path):
    subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", TEST_DATABASE_URL, "-f", path],
                   check=True, capture_output=True, text=True)


def drop_api_role():
    if sql("SELECT 1 FROM pg_roles WHERE rolname = %s", (API_ROLE,)):
        sql(f"DROP OWNED BY {API_ROLE}")
        sql(f"DROP ROLE {API_ROLE}")


@pytest.fixture(scope="module", autouse=True)
def database():
    drop_api_role()
    sql("DROP TABLE IF EXISTS " + ", ".join(LIVE + STATE + ("request_log",)) + " CASCADE")
    psql_file("db/schema.sql")
    psql_file("db/schema.sql")  # idempotent
    psql_file("db/roles.sql")
    psql_file("db/roles.sql")   # idempotent
    yield
    drop_api_role()


@pytest.fixture(autouse=True)
def clean():
    sql("TRUNCATE " + ", ".join(LIVE) + ", refresh_state, refresh_runs")
    sql("UPDATE dataset_meta SET dataset_version = 0")
    yield


@pytest.fixture(scope="module")
def feed_frames(tmp_path_factory):
    """Typed, validated frames of a made-up feed, via the real pipeline."""
    from pipeline import checks
    from synthetic_feed import FIRST_GAME, last_day, raw_feed, write_feed

    raw = raw_feed()
    paths = write_feed(raw, tmp_path_factory.mktemp("feed"), last_day(raw))
    report = checks.run_checks(*paths, season=SEASON, file_date=last_day(raw), first_game_date=FIRST_GAME)
    assert report.status == checks.PASS
    return report.frames


def variant(frames, marker=None, season=None, id_offset=0):
    out = {t: df.copy() for t, df in frames.items()}
    for t, df in out.items():
        if marker is not None:
            df["dataset" if "dataset" in df.columns else "reason"] = marker
        if season is not None:
            df["season"] = season
        df["game_id"] = df["game_id"] + id_offset
    return out


def store():
    from pipeline.state import PgStore

    return PgStore(TEST_DATABASE_URL)


def load(frames, version, file_date=date(2026, 10, 22), season=SEASON, fingerprint="fp", ensure=True):
    from synthetic_feed import feed_names

    s = store()
    if ensure:
        s.ensure_season(season, date(2026, 10, 19))
    name = feed_names(file_date)
    return s.load(season=season, frames=frames, run_start_version=version, file_date=file_date,
                  fingerprint=fingerprint, content_hash="ch-" + fingerprint,
                  player_file={"name": name[0], "md5": "1" * 32, "drive_id": None, "modified_time": None,
                               "file_date": file_date.isoformat()},
                  team_file={"name": name[1], "md5": "2" * 32, "drive_id": None, "modified_time": None,
                             "file_date": file_date.isoformat()},
                  loaded_through=date(2026, 10, 22), verified_through=file_date)


def count(table, season=None):
    if season:
        return sql(f"SELECT count(*) FROM {table} WHERE season = %s", (season,))[0][0]
    return sql(f"SELECT count(*) FROM {table}")[0][0]


def version():
    return sql("SELECT dataset_version FROM dataset_meta WHERE id = 1")[0][0]


# --- schema.sql and roles.sql ------------------------------------------------

def test_schema_applies_cleanly():
    tables = {r[0] for r in sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert set(LIVE + STATE) <= tables
    assert version() == 0


def api_url():
    from psycopg.conninfo import make_conninfo

    return make_conninfo(TEST_DATABASE_URL, user=API_ROLE)


def test_api_role_attributes():
    (row,) = sql("SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication, rolinherit"
                 " FROM pg_roles WHERE rolname = %s", (API_ROLE,))
    assert row == (False, False, False, False, False, False)
    assert sql("SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member"
               " WHERE r.rolname = %s", (API_ROLE,))[0][0] == 0
    if sql("SELECT 1 FROM pg_roles WHERE rolname = 'neon_superuser'"):  # only exists on Neon
        assert sql("SELECT pg_has_role(%s, 'neon_superuser', 'member')", (API_ROLE,))[0][0] is False
    assert sql("SHOW default_transaction_read_only", url=api_url())[0][0] == "on"


def test_api_role_can_select_the_five_tables():
    for table in GRANTED:
        sql(f"SELECT * FROM {table} LIMIT 1", url=api_url())


WRITES = {
    "insert": "INSERT INTO {t} DEFAULT VALUES",
    "update": "UPDATE {t} SET season = season",
    "delete": "DELETE FROM {t}",
    "truncate": "TRUNCATE {t}",
}


@pytest.mark.parametrize("kind", WRITES)
@pytest.mark.parametrize("table", LIVE + STATE)
def test_api_role_cannot_write_even_with_read_only_turned_off(kind, table):
    import psycopg

    statement = WRITES[kind].format(t=table)
    if kind == "update":
        statement = f"UPDATE {table} SET " + ("dataset_version = dataset_version" if table == "dataset_meta"
                                              else "season = season")
    with psycopg.connect(api_url(), autocommit=True) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.Error):  # first guard: read-only transactions
            cur.execute(statement)
        cur.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):  # the real control: grants
            cur.execute(statement)


@pytest.mark.parametrize("statement", [
    "SELECT * FROM refresh_runs",
    "SELECT * FROM request_log",
    "CREATE TABLE api_made_this (x int)",
    "CREATE ROLE api_made_this",
])
def test_api_role_cannot_read_runs_or_create_anything(statement):
    import psycopg

    with psycopg.connect(api_url(), autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(statement)


# --- Loader ------------------------------------------------------------------

def test_season_scoped_load_replaces_only_that_season(feed_frames):
    old_season = variant(feed_frames, season="2025-26", id_offset=-100000)
    assert load(old_season, 0, season="2025-26").status == "loaded"
    assert load(feed_frames, 1).status == "loaded"
    smaller = {t: df.iloc[: len(df) // 2] for t, df in variant(feed_frames, marker="v2").items()}
    result = load(smaller, 2, file_date=date(2026, 10, 23))
    assert result.status == "loaded" and result.dataset_version == 3 == version()
    for table in LIVE:
        assert count(table, "2025-26") == len(old_season[table])
        assert count(table, SEASON) == len(smaller[table])
    (state,) = sql("SELECT loaded_version, verified_through, verified_through_version, player_file->>'file_date'"
                   " FROM refresh_state WHERE season = %s", (SEASON,))
    assert state == (3, date(2026, 10, 23), 3, "2026-10-23")


def test_round_trip_matches_the_frames(feed_frames):
    from engine.live_db import fetch_snapshot

    load(feed_frames, 0)
    snap = fetch_snapshot(TEST_DATABASE_URL)
    for table in LIVE:
        got = snap["frames"][table].sort_values(list(feed_frames[table].columns[:3])).reset_index(drop=True)
        want = feed_frames[table].sort_values(list(feed_frames[table].columns[:3])).reset_index(drop=True)
        assert list(got.columns) == list(want.columns)
        dtypes = lambda df: {c: str(d) for c, d in df.dtypes.items() if c != "date"}  # noqa: E731
        assert dtypes(got) == dtypes(want)
        assert got.astype(str).equals(want[got.columns].astype(str)), table


def test_failure_partway_rolls_back(feed_frames):
    from pipeline.state import StateError

    load(feed_frames, 0)
    broken = variant(feed_frames, marker="broken")
    broken["team_boxscore"].loc[broken["team_boxscore"].index[0], "team"] = None  # NOT NULL, loaded last
    with pytest.raises(StateError):
        load(broken, 1, file_date=date(2026, 10, 23))
    assert version() == 1
    for table in LIVE:
        assert count(table, SEASON) == len(feed_frames[table])
    assert sql("SELECT count(*) FROM player_boxscore WHERE dataset = 'broken'")[0][0] == 0


def test_advisory_lock_serializes_loaders_and_second_is_superseded(feed_frames):
    """M3 (a): two loaders start from the same dataset_version; the one
    queued behind the lock finds it changed and leaves the first's rows."""
    import psycopg
    from pipeline.state import lock

    result = {}
    store().ensure_season(SEASON, date(2026, 10, 19))  # so only the loader's own lock can make it wait
    first = psycopg.connect(TEST_DATABASE_URL)
    t = threading.Thread(target=lambda: result.update(
        r=load(variant(feed_frames, marker="second"), 0, ensure=False)))
    try:
        with first.cursor() as cur:
            lock(cur)  # first writer holds the lock mid-transaction
            t.start()
            time.sleep(0.5)
            waited = t.is_alive()
            cur.execute("UPDATE dataset_meta SET dataset_version = dataset_version + 1")
        first.commit()
    finally:
        first.close()  # never leave the lock held for the tests after this one
        t.join(10)
    assert waited, "second loader should have waited on the advisory lock"
    assert result["r"].status == "superseded"
    assert count("player_boxscore") == 0 and version() == 1


def test_m3a_two_loaders_from_same_version(feed_frames):
    assert load(variant(feed_frames, marker="first"), 0).status == "loaded"
    assert load(variant(feed_frames, marker="second"), 0).status == "superseded"
    assert {r[0] for r in sql("SELECT DISTINCT dataset FROM player_boxscore")} == {"first"}


def test_m3b_older_file_date_is_superseded(feed_frames):
    load(feed_frames, 0, file_date=date(2026, 10, 23))
    result = load(variant(feed_frames, marker="old"), 1, file_date=date(2026, 10, 22))
    assert result.status == "superseded" and version() == 1


def test_m3c_freshness_never_moves_back_and_needs_the_same_version(feed_frames):
    s = store()
    load(feed_frames, 0, file_date=date(2026, 10, 22))
    assert s.advance_freshness(SEASON, date(2026, 10, 25), 1) is True
    assert s.advance_freshness(SEASON, date(2026, 10, 23), 1) is True  # GREATEST keeps 10-25
    assert s.read_freshness(SEASON) == (date(2026, 10, 25), 1)
    assert s.advance_freshness(SEASON, date(2026, 10, 30), 0) is False  # stale version
    assert s.read_freshness(SEASON)[0] == date(2026, 10, 25)


def test_m3d_older_run_cannot_overwrite_a_newer_outcome():
    s = store()
    s.ensure_season(SEASON, date(2026, 10, 19))
    t0 = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
    assert s.record_outcome(SEASON, t0 + timedelta(minutes=5), "current", "newer", "fp2") is True
    assert s.record_outcome(SEASON, t0, "pending", "older", "fp1") is False
    assert sql("SELECT last_outcome, last_message FROM refresh_state")[0] == ("current", "newer")
    assert s.record_outcome(SEASON, t0 + timedelta(minutes=6), "blocked_data", None, "fp3", keep_message=True)
    assert sql("SELECT last_outcome, last_message FROM refresh_state")[0] == ("blocked_data", "newer")


def test_m3e_d0_fingerprint_write_needs_the_same_version(feed_frames):
    s = store()
    load(feed_frames, 0, fingerprint="fp-loaded")
    assert s.record_fingerprint_no_load(SEASON, 0, "fp-new", {}, {}) is False
    assert sql("SELECT loaded_fingerprint FROM refresh_state")[0][0] == "fp-loaded"
    assert s.record_fingerprint_no_load(SEASON, 1, "fp-new", {"name": "x"}, {"name": "y"}) is True
    assert sql("SELECT loaded_fingerprint FROM refresh_state")[0][0] == "fp-new"


def test_run_start_and_runs_row(feed_frames):
    s = store()
    load(feed_frames, 0)
    start = s.read_run_start(SEASON)
    assert start.dataset_version == 1 and start.loaded_fingerprint == "fp"
    assert start.stored_game_ids == frozenset(feed_frames["team_boxscore"]["game_id"])
    assert start.stored_file_date == date(2026, 10, 22)
    s.append_run({"run_id": "1", "started_at": datetime.now(timezone.utc), "finished_at": None, "season": SEASON,
                  "git_sha": "a" * 40, "outcome": "current", "fingerprint": "fp", "fixes": [{"rule": "x"}],
                  "omissions": None, "warnings": None, "discrepancies": {"core": []},
                  "game_id_changes_applied": None})
    assert sql("SELECT outcome, fixes FROM refresh_runs")[0] == ("current", [{"rule": "x"}])


def test_unreachable_database_raises_state_error():
    from pipeline.state import PgStore, StateError

    with pytest.raises(StateError):
        PgStore("postgresql://localhost:1/nothing", sleep=lambda s: None).read_run_start(SEASON)


# --- API snapshot reads ------------------------------------------------------

def test_fetch_snapshot_is_consistent_while_loads_commit(feed_frames):
    """Every snapshot's three tables come from the load matching its version."""
    from engine.live_db import fetch_snapshot

    load(variant(feed_frames, marker="v1"), 0)
    stop, errors, seen = threading.Event(), [], set()

    def loader():
        v = 1
        while not stop.is_set() and v < 15:
            if load(variant(feed_frames, marker=f"v{v + 1}"), v).status == "loaded":
                v += 1

    t = threading.Thread(target=loader)
    t.start()
    try:
        for _ in range(40):
            snap = fetch_snapshot(TEST_DATABASE_URL)
            assert snap is not None
            v = snap["version"]
            seen.add(v)
            frames = snap["frames"]
            markers = (set(frames["player_boxscore"]["dataset"]) | set(frames["team_boxscore"]["dataset"])
                       | set(frames["player_dnp"]["reason"]))
            if markers != {f"v{v}"}:
                errors.append((v, markers))
            for table in LIVE:
                assert len(frames[table]) == len(feed_frames[table])
    finally:
        stop.set()
        t.join(30)
    assert not errors
    assert len(seen) > 1, "the loads should have committed during the reads"


@pytest.fixture
def live_env(monkeypatch):
    from engine import data

    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LIVE_CHECK_INTERVAL_SECONDS", "0")
    data._reset_live_state_for_tests()
    yield data
    data._reset_live_state_for_tests()


def test_status_change_without_version_change_keeps_the_snapshot(feed_frames, live_env, monkeypatch):
    data = live_env
    load(feed_frames, 0, file_date=date(2026, 10, 22))
    data.refresh_if_due()
    first = data._live.current.snapshot
    assert first is not None and first.version == 1
    assert data.data_status()["data_through"] == "2026-10-22"
    assert SEASON in data.available_seasons()

    from engine import live_db
    calls = []
    real = live_db.fetch_snapshot
    monkeypatch.setattr(data, "fetch_snapshot", lambda url: calls.append(1) or real(url))
    sql("UPDATE refresh_state SET verified_through = '2026-10-24', verified_through_version = 1")
    data.refresh_if_due()
    assert calls == [] and data._live.current.snapshot is first
    assert data.data_status()["data_through"] == "2026-10-24"


def test_snapshot_failure_keeps_the_old_snapshot(feed_frames, live_env, monkeypatch):
    data = live_env
    load(feed_frames, 0)
    data.refresh_if_due()
    first = data._live.current.snapshot
    load(variant(feed_frames, marker="v2"), 1, file_date=date(2026, 10, 23))
    monkeypatch.setattr(data, "fetch_snapshot", lambda url: None)
    data.refresh_if_due()
    assert data._live.current.snapshot is first and data._live.current.status["dataset_version"] == 2
    monkeypatch.undo()
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LIVE_CHECK_INTERVAL_SECONDS", "0")
    data.refresh_if_due()  # the next attempt isn't blocked
    assert data._live.current.snapshot.version == 2
    assert set(data.player_boxscore().query("season == @SEASON")["dataset"]) == {"v2"}


def test_cold_start_with_database_unreachable(live_env, monkeypatch):
    data = live_env
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:1/nothing")
    status = data.data_status()
    assert status["live_configured"] is True and status["live_available"] is False
    assert status["status_confirmed"] is False
    assert set(data.player_boxscore()["season"]) == {"2025-26"}  # historical only, no error


# --- End to end: the real flow against the real store -------------------------

def test_manual_load_then_scheduled_run_end_to_end(tmp_path):
    from engine.live_db import fetch_snapshot
    from pipeline import manual_load, orchestrator
    from synthetic_feed import last_day, raw_feed, write_feed
    from test_manual_load import clock_after, espn_from

    raw = raw_feed()
    player, team = write_feed(raw, tmp_path, last_day(raw))
    sha = "e" * 40
    deps = manual_load.build_deps(player, team, store(), git_check=lambda repo: sha,
                                  espn_day=espn_from(raw), clock=clock_after(last_day(raw)))
    rec = orchestrator.run(deps)
    assert (rec.path, rec.outcome, rec.outcome_written, rec.pinged) == ("D", "current", True, False)
    (state,) = sql("SELECT loaded_version, loaded_through, verified_through, last_outcome,"
                   " player_file->>'drive_id', player_file->>'file_date' FROM refresh_state")
    assert state == (1, last_day(raw), last_day(raw), "current", None, last_day(raw).isoformat())
    snap = fetch_snapshot(TEST_DATABASE_URL)
    assert snap["version"] == 1 and len(snap["frames"]["team_boxscore"]) == len(raw["team"])

    # Same bytes, same commit, from "Drive": Path A, no reload, ping.
    pings = []
    files = deps.drive.files

    class Drive:
        def list(self, kind):
            return [files[kind]]

    rec2 = orchestrator.run(orchestrator.Deps(
        git_sha=sha, run_id="2", head_of_main=lambda: sha, store=store(), drive=Drive(),
        espn_day=espn_from(raw), ping=lambda: pings.append(1) or True, clock=clock_after(last_day(raw))))
    assert (rec2.path, rec2.outcome, pings) == ("A", "current", [1])
    assert version() == 1
    assert [r[0] for r in sql("SELECT run_id FROM refresh_runs ORDER BY id")][1] == "2"

"""The live-data snapshot in engine/data.py (design doc §2.8, §4.3.2):
one version per request (H3), one download at a time (L7), and what happens
when the database fails. No database needed: fetch_status/fetch_snapshot
are replaced by a fake whose "dataset" is a made-up next season built from
the committed 2025-26 data (see conftest._fake_next_season)."""

import threading
import time
from datetime import date, datetime, timezone

import pytest

import engine.data as data
import engine.game_detail as game_detail_module
from api.main import app
from engine.data import player_boxscore, team_boxscore
from tests.conftest import _fake_next_season


class FakeDB:
    def __init__(self, player_df, dnp_df, team_df):
        self.version = 1
        self.status_fail = False
        self.snapshot_fail = False
        self.snapshot_delay = 0.0
        self.status_calls = 0
        self.snapshot_calls = 0
        self.verified_through = date(2026, 10, 25)
        self.verified_through_version = 1
        # v1 = the first 7 days of the made-up season, v2 = the first 14.
        self.frames = {
            v: {
                "player_boxscore": _fake_next_season(player_df, days),
                "player_dnp": _fake_next_season(dnp_df, days),
                "team_boxscore": _fake_next_season(team_df, days),
            }
            for v, days in ((1, 7), (2, 14))
        }

    def loaded_through(self, version):
        return self.frames[version]["team_boxscore"]["date"].max().date()

    def fetch_status(self, database_url):
        self.status_calls += 1
        if self.status_fail:
            return None
        return {
            "dataset_version": self.version,
            "seasons": {
                "2026-27": {
                    "season": "2026-27",
                    "loaded_version": self.version,
                    "loaded_through": self.loaded_through(self.version),
                    "verified_through": self.verified_through,
                    "verified_through_version": self.verified_through_version,
                    "last_checked_at": datetime(2026, 10, 26, 13, 30, tzinfo=timezone.utc),
                    "last_outcome": "current",
                    "last_message": "ok",
                }
            },
        }

    def fetch_snapshot(self, database_url):
        self.snapshot_calls += 1
        time.sleep(self.snapshot_delay)
        if self.snapshot_fail:
            return None
        return {
            "version": self.version,
            "frames": self.frames[self.version],
            "loaded_through": {"2026-27": self.loaded_through(self.version)},
        }


@pytest.fixture()
def db(monkeypatch, player_df, dnp_df, team_df):
    fake = FakeDB(player_df, dnp_df, team_df)
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/not-used")
    monkeypatch.setattr(data, "fetch_status", fake.fetch_status)
    monkeypatch.setattr(data, "fetch_snapshot", fake.fetch_snapshot)
    data._reset_live_state_for_tests()
    yield fake
    data._reset_live_state_for_tests()


def force_due():
    data._live.last_check = None


def n_live_team_rows():
    return int((team_boxscore()["season"] == "2026-27").sum())


# --- basics ------------------------------------------------------------------

def test_live_snapshot_is_merged_and_served(db, api_client, team_df):
    assert api_client.get("/seasons").json() == {"seasons": ["2026-27", "2025-26"], "default": "2026-27"}
    assert n_live_team_rows() == len(db.frames[1]["team_boxscore"])
    assert int((team_boxscore()["season"] == "2025-26").sum()) == len(team_df)
    status = api_client.get("/data-status").json()
    assert status["live_configured"] and status["live_available"] and status["status_confirmed"]
    assert status["active_season"] == "2026-27"
    assert status["data_through"] == "2026-10-25"  # verified_through: versions match
    assert status["last_outcome"] == "current"


def test_status_checked_at_most_once_per_interval(db, api_client):
    for _ in range(5):
        api_client.get("/seasons")
    assert db.status_calls == 1 and db.snapshot_calls == 1


def test_status_change_without_version_change_does_not_redownload(db):
    data.refresh_if_due()
    db.verified_through = date(2026, 10, 27)  # e.g. a no-game day verified
    force_due()
    assert data.data_status()["data_through"] == "2026-10-27"
    assert db.snapshot_calls == 1 and db.status_calls == 2


def test_new_version_downloads_new_snapshot(db):
    data.refresh_if_due()
    db.version = db.verified_through_version = 2
    force_due()
    assert n_live_team_rows() == len(db.frames[2]["team_boxscore"])
    assert db.snapshot_calls == 2


# --- H3: one snapshot per request ---------------------------------------------

@pytest.fixture()
def two_reads_route():
    """A throwaway sync route that reads the same accessor twice, with a
    'refresh by another thread' swapped in between the two reads."""
    swapped = {}

    def two_reads():
        first = n_live_team_rows()
        swapped["fn"]()
        second = n_live_team_rows()
        return {"first": first, "second": second}

    app.add_api_route("/__test/two-reads", two_reads, methods=["GET"])
    yield swapped
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != "/__test/two-reads"]


def _swap_to_version_2(db):
    db.version = 2
    data._live.current = data._Current(
        data._build_snapshot(db.fetch_snapshot(None)), db.fetch_status(None), True
    )


def test_a_mid_request_swap_does_not_mix_versions(db, api_client, two_reads_route):
    two_reads_route["fn"] = lambda: _swap_to_version_2(db)
    body = api_client.get("/__test/two-reads").json()
    v1_rows = len(db.frames[1]["team_boxscore"])
    assert body == {"first": v1_rows, "second": v1_rows}
    # Outside any request the swap is visible -- so the binding above is
    # what kept the request consistent (this also pins U27: the binding set
    # in the middleware reaches a sync route running in the threadpool).
    assert n_live_team_rows() == len(db.frames[2]["team_boxscore"])


def test_game_detail_sees_one_version_across_its_reads(db, api_client, monkeypatch):
    v1 = db.frames[1]
    gid = int(v1["team_boxscore"]["game_id"].iloc[0])
    # Version 2 renames everyone in that game, so a mixed read would show it.
    v2_players = db.frames[2]["player_boxscore"]
    v2_players.loc[v2_players["game_id"] == gid, "player_name"] = "Swapped Player"

    real_team_boxscore = game_detail_module.team_boxscore
    calls = {"n": 0}

    def team_boxscore_then_swap():
        df = real_team_boxscore()
        calls["n"] += 1
        if calls["n"] == 1:
            _swap_to_version_2(db)
        return df

    monkeypatch.setattr(game_detail_module, "team_boxscore", team_boxscore_then_swap)
    body = api_client.get(f"/games/{gid}").json()
    names = [p["player_name"] for t in body["teams"].values() for p in t["players"]]
    assert calls["n"] >= 2 and names and "Swapped Player" not in names


# --- L7: single flight ---------------------------------------------------------

def _run_threads(n, target):
    results = [None] * n

    def work(i):
        results[i] = target()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return results


def test_cold_start_downloads_once_and_everyone_waits_for_it(db):
    db.snapshot_delay = 0.3

    def request():
        data.refresh_if_due()
        return data._current().snapshot is not None

    assert _run_threads(10, request) == [True] * 10
    assert db.snapshot_calls == 1


def test_with_a_snapshot_requests_do_not_wait_for_a_download(db):
    data.refresh_if_due()
    db.version = 2
    db.snapshot_delay = 1.0
    force_due()
    downloader = threading.Thread(target=data.refresh_if_due)
    downloader.start()
    time.sleep(0.1)  # let it take the lock and start "downloading"

    def request():
        started = time.monotonic()
        data.refresh_if_due()
        return time.monotonic() - started, data._current().snapshot.version

    results = _run_threads(5, request)
    assert all(elapsed < 0.5 and version == 1 for elapsed, version in results)
    downloader.join()
    assert data._current().snapshot.version == 2
    assert db.snapshot_calls == 2  # the first load plus exactly one more


# --- failures -------------------------------------------------------------------

def test_failed_download_keeps_old_snapshot_and_retries_later(db):
    data.refresh_if_due()
    db.version = db.verified_through_version = 2
    db.snapshot_fail = True
    force_due()
    status = data.data_status()
    assert data._current().snapshot.version == 1 and status["status_confirmed"]
    # verified_through was computed against v2, but v1 is what's served, so
    # the label falls back to v1's own loaded_through (§2.8 rule 3).
    assert status["data_through"] == db.loaded_through(1).isoformat()
    db.snapshot_fail = False
    force_due()
    assert data._current().snapshot.version == 2


def test_database_down_after_load_keeps_serving_snapshot(db, api_client):
    api_client.get("/seasons")
    db.status_fail = True
    force_due()
    status = api_client.get("/data-status").json()
    assert status["live_available"] and not status["status_confirmed"]
    assert api_client.get("/seasons").json()["seasons"] == ["2026-27", "2025-26"]


def test_cold_start_with_database_down_is_historical_only_and_visible(db, api_client):
    db.status_fail = True
    status = api_client.get("/data-status").json()
    assert status["live_configured"] and not status["live_available"]
    assert status["seasons"] == ["2025-26"] and status["data_through"] is None
    assert api_client.post("/teams/query", json={"team_name": "Boston"}).status_code == 200


def test_status_ok_but_snapshot_fails_on_cold_start(db):
    db.snapshot_fail = True
    status = data.data_status()
    assert status["live_available"] is False and status["status_confirmed"] is True
    assert player_boxscore()["season"].unique().tolist() == ["2025-26"]


# --- freshness label season (independent review, finding 2) -----------------

def test_label_keeps_the_previous_season_until_a_new_season_has_loaded(db, monkeypatch):
    """The pipeline creates the next season's refresh_state row on its first
    run, before any of that season's files load. The label must keep
    describing the newest season with a loaded dataset (§2.7)."""
    plain = db.fetch_status
    new_row = {"season": "2027-28", "loaded_version": None, "loaded_through": None,
               "verified_through": date(2027, 10, 19), "verified_through_version": None,
               "last_checked_at": datetime(2027, 10, 2, 13, 30, tzinfo=timezone.utc),
               "last_outcome": "current", "last_message": "nothing expected yet"}

    def with_unloaded_next_season(url):
        status = plain(url)
        if status is not None:
            status["seasons"]["2027-28"] = dict(new_row)
        return status

    monkeypatch.setattr(data, "fetch_status", with_unloaded_next_season)
    force_due()
    status = data.data_status()
    assert status["active_season"] == "2026-27"
    assert status["data_through"] == "2026-10-25" and status["last_outcome"] == "current"

    # Once the new season has loaded, it becomes the label's season.
    new_row.update(loaded_version=db.version, loaded_through=date(2027, 10, 21),
                   verified_through=date(2027, 10, 21), verified_through_version=db.version)
    force_due()
    status = data.data_status()
    assert status["active_season"] == "2027-28" and status["data_through"] == "2027-10-21"

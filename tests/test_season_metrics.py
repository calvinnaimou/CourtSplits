"""Design doc §4.3.3 M1 and M2: the new in-memory `season` column must not
leak into any existing response, and choosing a season must never turn a
valid input into a 404/400."""

import pandas as pd
import pytest

from engine.data import PROCESSED
from engine.errors import NotFoundError
from engine.query import player_season, query_player, query_team
from tests.conftest import _fake_next_season

PTS10 = [{"metric": "pts", "threshold": 10, "direction": "over"}]

# Field sets of today's (pre-season-filter) responses.
PLAYER_ROW_KEYS = {"game_id", "date", "opponent", "venue", "season_type", "values", "minutes",
                   "player_name", "position", "team", "starter", "days_rest_bucket", "stats"}
TEAM_ROW_KEYS = {"game_id", "date", "opponent", "venue", "season_type", "values",
                 "team", "win", "is_back_to_back", "team_rest_days", "stats"}


# --- M1 ---------------------------------------------------------------------

def test_season_is_not_offered_as_a_metric(api_client):
    assert "season" not in api_client.get("/players/metrics").json()
    assert "season" not in api_client.get("/teams/metrics").json()


def test_season_cannot_be_used_as_a_condition(api_client):
    res = api_client.post("/players/query", json={"conditions": [{"metric": "season", "threshold": 1}]})
    assert res.status_code == 400
    res = api_client.post("/teams/query", json={"team_name": "Boston", "conditions": [{"metric": "season", "threshold": 1}]})
    assert res.status_code == 400


def test_result_rows_have_exactly_the_old_fields(api_client):
    rows = api_client.post("/players/query", json={"conditions": PTS10, "page_size": 3}).json()["games"]
    assert rows and all(set(r) == PLAYER_ROW_KEYS for r in rows)
    rows = api_client.post("/teams/query", json={"team_name": "Boston", "page_size": 3}).json()["games"]
    assert rows and all(set(r) == TEAM_ROW_KEYS for r in rows)
    name = api_client.get("/players").json()[0]
    body = api_client.post("/players/season", json={"player_name": name, "season_type": "both"}).json()
    assert set(body) == {"player_name", "season_type", "games_played", "averages", "games"}
    assert body["games"] and all(set(r) == PLAYER_ROW_KEYS for r in body["games"])


def test_game_detail_has_exactly_the_parquet_fields(api_client, team_df):
    team_cols = set(pd.read_parquet(PROCESSED / "team_boxscore.parquet").columns)
    player_cols = set(pd.read_parquet(PROCESSED / "player_boxscore.parquet").columns)
    body = api_client.get(f"/games/{int(team_df['game_id'].iloc[0])}").json()
    for team in body["teams"].values():
        assert set(team["team_stats"]) == team_cols
        assert all(set(p) == player_cols for p in team["players"])
        assert all(set(d) == {"player_name", "status", "reason"} for d in team["dnp"])


# --- M2 ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def player_df_with_newcomer(player_df):
    """A made-up 2026-27 in which one player exists only in that season."""
    fake = _fake_next_season(player_df)
    first = fake["player_name"].iloc[0]
    fake.loc[fake["player_name"] == first, "player_name"] = "Made Up Rookie"
    return pd.concat([player_df, fake], ignore_index=True)


def test_known_player_with_no_games_in_season_gets_empty_result_not_404(player_df_with_newcomer):
    res = query_player(player_df_with_newcomer, player_name="Made Up Rookie", conditions=PTS10, season="2025-26")
    assert (res["sample_size"], res["hits"], res["games"], res["occurrence_rate_pct"]) == (0, 0, [], None)
    log = player_season(player_df_with_newcomer, "Made Up Rookie", season_type="both", season="2025-26")
    assert log["games_played"] == 0 and log["games"] == []
    assert all(v is None for v in log["averages"].values())
    # ... and they do have games in their own season.
    assert query_player(player_df_with_newcomer, player_name="Made Up Rookie", conditions=[{"metric": "pts", "threshold": 0}])["sample_size"] > 0


def test_name_in_no_season_still_404s(player_df_with_newcomer):
    for season in (None, "2025-26", "all"):
        with pytest.raises(NotFoundError):
            query_player(player_df_with_newcomer, player_name="Nobody At All", conditions=PTS10, season=season)
        with pytest.raises(NotFoundError):
            player_season(player_df_with_newcomer, "Nobody At All", season=season)


@pytest.fixture(scope="module")
def team_df_with_triple_ot(team_df):
    """A made-up 2026-27 containing a triple-overtime game -- OT3 never
    happened in 2025-26."""
    fake = _fake_next_season(team_df)
    gid = fake["game_id"].iloc[0]
    fake.loc[fake["game_id"] == gid, ["ot1", "ot2", "ot3"]] = 10.0
    return pd.concat([team_df, fake], ignore_index=True)


def test_period_present_only_in_other_season_is_valid_with_zero_hits(team_df, team_df_with_triple_ot):
    ot3 = [{"periods": ["ot3"], "threshold": 1}]
    res = query_team(team_df_with_triple_ot, team_name="Boston", conditions=ot3, season="2025-26")
    assert res["sample_size"] > 0 and res["hits"] == 0
    # Unchanged single-season behavior: OT3 is invalid when it never happened anywhere.
    with pytest.raises(ValueError, match="never-occurring"):
        query_team(team_df, team_name="Boston", conditions=ot3)


def test_validation_does_not_depend_on_selected_season(team_df_with_triple_ot, player_df_with_newcomer):
    for season in ("2025-26", "2026-27", "all"):
        with pytest.raises(ValueError, match="unknown metric"):
            query_team(team_df_with_triple_ot, team_name="Boston", conditions=[{"metric": "nope", "threshold": 1}], season=season)
        with pytest.raises(ValueError, match="unknown line_filter metric"):
            query_team(team_df_with_triple_ot, team_name="Boston", line_filters=[{"metric": "nope", "threshold": 1}], season=season)
        with pytest.raises(ValueError, match="unknown opponent"):
            query_player(player_df_with_newcomer, conditions=PTS10, opponent="Nowhere", season=season)
        # OT3 is valid in every season choice, because it occurred in one of them.
        query_team(team_df_with_triple_ot, team_name="Boston", conditions=[{"periods": ["ot3"], "threshold": 1}], season=season)

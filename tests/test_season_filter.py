"""The season filter (design doc §4.3.3), using a made-up second season
built in memory (see conftest._fake_next_season)."""

import pandas as pd
import pytest

from engine.query import player_season, query_player, query_team

PTS10 = [{"metric": "pts", "threshold": 10, "direction": "over"}]
PLAYER_QUERIES = [
    dict(conditions=PTS10),
    dict(player_name="Nikola Jokic", conditions=PTS10, last_n_games=10),
    dict(conditions=[{"metric": "ast", "threshold": 8}], team="Denver", season_type="regular"),
    dict(player_name="Stephen Curry", conditions=PTS10, home_away="away", page=2, page_size=5),
]
TEAM_QUERIES = [
    dict(team_name="Boston"),
    dict(team_name="Boston", conditions=[{"metric": "team_points", "threshold": 120}], last_n_games=15),
    dict(opponent="Memphis", line_filters=[{"metric": "closing_spread", "threshold": 3}]),
    dict(back_to_back=True, conditions=[{"periods": ["q1", "q4"], "threshold": 60}]),
]


def _player_name(df, name_like):
    return next(n for n in df["player_name"].unique() if name_like in n)


@pytest.fixture(scope="module")
def jokic(player_df):
    return _player_name(player_df, "Jokic")


@pytest.fixture(scope="module")
def curry(player_df):
    return _player_name(player_df, "Stephen Curry")


def _resolve(q, jokic, curry):
    q = dict(q)
    if q.get("player_name") == "Nikola Jokic":
        q["player_name"] = jokic
    elif q.get("player_name") == "Stephen Curry":
        q["player_name"] = curry
    return q


@pytest.mark.parametrize("q", PLAYER_QUERIES)
def test_2025_26_player_results_identical_to_single_season(q, player_df, two_season_player_df, jokic, curry):
    q = _resolve(q, jokic, curry)
    assert query_player(two_season_player_df, season="2025-26", **q) == query_player(player_df, **q)


@pytest.mark.parametrize("q", TEAM_QUERIES)
def test_2025_26_team_results_identical_to_single_season(q, team_df, two_season_team_df):
    assert query_team(two_season_team_df, season="2025-26", **q) == query_team(team_df, **q)


def test_player_season_2025_26_identical(player_df, two_season_player_df, jokic):
    assert player_season(two_season_player_df, jokic, season="2025-26") == player_season(player_df, jokic)


def test_default_is_latest_season(two_season_team_df):
    default = query_team(two_season_team_df, team_name="Boston")
    explicit = query_team(two_season_team_df, team_name="Boston", season="2026-27")
    assert default == explicit
    fake = two_season_team_df[(two_season_team_df["season"] == "2026-27") & (two_season_team_df["team"] == "Boston")]
    assert default["sample_size"] == len(fake) > 0


def test_all_seasons_covers_both(two_season_team_df):
    counts = {s: query_team(two_season_team_df, team_name="Boston", season=s)["sample_size"]
              for s in ("2025-26", "2026-27", "all")}
    assert counts["all"] == counts["2025-26"] + counts["2026-27"]


def test_unknown_season_is_a_value_error(two_season_team_df, two_season_player_df):
    with pytest.raises(ValueError, match="unknown season"):
        query_team(two_season_team_df, team_name="Boston", season="1999-00")
    with pytest.raises(ValueError, match="unknown season"):
        query_player(two_season_player_df, conditions=PTS10, season="2024-25")


def test_last_n_games_is_capped_by_the_selected_season(player_df, jokic):
    from tests.conftest import _fake_next_season

    fake = _fake_next_season(player_df, days=60)
    fake = fake[fake["player_name"] == jokic].sort_values("date").head(6)
    df = pd.concat([player_df, fake], ignore_index=True)
    low = [{"metric": "pts", "threshold": 0}]
    assert query_player(df, player_name=jokic, conditions=low, last_n_games=10)["sample_size"] == 6
    assert query_player(df, player_name=jokic, conditions=low, last_n_games=10, season="all")["sample_size"] == 10


def test_current_team_only_uses_the_selected_season(player_df, jokic):
    from tests.conftest import _fake_next_season

    fake = _fake_next_season(player_df)
    fake.loc[fake["player_name"] == jokic, "team"] = "Boston"  # "traded" in the made-up season
    df = pd.concat([player_df, fake], ignore_index=True)
    low = [{"metric": "pts", "threshold": 0}]
    old = query_player(df, player_name=jokic, conditions=low, season="2025-26")
    new = query_player(df, player_name=jokic, conditions=low)  # default: 2026-27
    assert old["sample_size"] > 0 and {g["team"] for g in old["games"]} == {"Denver"}
    assert new["sample_size"] > 0 and {g["team"] for g in new["games"]} == {"Boston"}
    # Under "all", current team = latest team overall (documented behavior).
    every = query_player(df, player_name=jokic, conditions=low, season="all", page_size=500)
    assert {g["team"] for g in every["games"]} == {"Boston"}


def test_team_query_still_needs_a_filter_and_season_does_not_count(two_season_team_df):
    with pytest.raises(ValueError, match="at least one filter"):
        query_team(two_season_team_df, season="2025-26")
    with pytest.raises(ValueError, match="at least one filter"):
        query_team(two_season_team_df, season="all")

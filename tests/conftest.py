import pandas as pd
import pytest

from engine.data import player_boxscore, player_dnp, team_boxscore, teams


@pytest.fixture(scope="session", autouse=True)
def _no_live_db():
    """Several tests assert exact historical totals (e.g. exactly 1230
    regular-season games) -- if a dev happens to have DATABASE_URL set in
    their shell for unrelated reasons, those would fail confusingly against
    a live-merged dataset instead of the plain historical one they expect."""
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("DATABASE_URL", raising=False)
        yield


@pytest.fixture(scope="session")
def player_df() -> pd.DataFrame:
    return player_boxscore()


@pytest.fixture(scope="session")
def team_df() -> pd.DataFrame:
    return team_boxscore()


@pytest.fixture(scope="session")
def dnp_df() -> pd.DataFrame:
    return player_dnp()


@pytest.fixture(scope="session")
def teams_df() -> pd.DataFrame:
    return teams()


@pytest.fixture()
def api_client():
    from fastapi.testclient import TestClient

    from api.main import app

    return TestClient(app)


def _fake_next_season(df: pd.DataFrame, days: int = 14) -> pd.DataFrame:
    """The first `days` days of 2025-26, relabelled as a made-up 2026-27:
    game_ids shifted from 225xxxxx to 226xxxxx, dates moved a year on.
    Lets the season filter be tested with two seasons, using no new data."""
    first = df["date"].min()
    fake = df[df["date"] < first + pd.Timedelta(days=days)].copy()
    fake["game_id"] = fake["game_id"] + 100_000
    fake["date"] = fake["date"] + pd.Timedelta(days=364)
    fake["season"] = pd.Series("2026-27", index=fake.index, dtype="string")
    return fake


@pytest.fixture(scope="session")
def two_season_player_df(player_df) -> pd.DataFrame:
    return pd.concat([player_df, _fake_next_season(player_df)], ignore_index=True)


@pytest.fixture(scope="session")
def two_season_team_df(team_df) -> pd.DataFrame:
    return pd.concat([team_df, _fake_next_season(team_df)], ignore_index=True)

import pandas as pd

from pipeline.espn_teams import ESPN_TEAM_IDS


def test_map_covers_exactly_the_30_short_names():
    short_names = set(pd.read_parquet("data/processed/teams.parquet")["short_name"])
    assert len(short_names) == 30
    assert len(ESPN_TEAM_IDS) == 30
    assert set(ESPN_TEAM_IDS.values()) == short_names

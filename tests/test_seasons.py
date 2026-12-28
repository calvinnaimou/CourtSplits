import pandas as pd
import pytest

from engine.seasons import add_season_column, season_of, sorted_seasons


@pytest.mark.parametrize("game_id, expected", [
    (22500001, "2025-26"), (62500001, "2025-26"),  # 2025-26 range seen in the data
    (22600001, "2026-27"), (62600001, "2026-27"),  # 2026-27 range seen in the data
    (12600050, "2026-27"), (32600001, "2026-27"), (42600123, "2026-27"), (52600006, "2026-27"),
    (29900001, "2099-00"),  # century wrap in the second half of the label
    ("22600001", "2026-27"),
])
def test_season_of(game_id, expected):
    assert season_of(game_id) == expected


@pytest.mark.parametrize("bad", [1, 2250001, 225000011, "abcdefgh", "", None, -2250001])
def test_season_of_rejects_non_8_digit_ids(bad):
    with pytest.raises(ValueError):
        season_of(bad)


def test_add_season_column_does_not_modify_input():
    df = pd.DataFrame({"game_id": [22500001, 22600002, 42500010]})
    out = add_season_column(df)
    assert "season" not in df.columns
    assert out["season"].tolist() == ["2025-26", "2026-27", "2025-26"]
    assert str(out["season"].dtype) == "string"


def test_add_season_column_on_empty_frame():
    out = add_season_column(pd.DataFrame({"game_id": pd.Series(dtype="int64")}))
    assert "season" in out.columns and out.empty


def test_sorted_seasons_newest_first_and_distinct():
    assert sorted_seasons(["2025-26", "2026-27", "2025-26", "2027-28"]) == ["2027-28", "2026-27", "2025-26"]


def test_historical_data_is_all_2025_26(player_df, team_df, dnp_df):
    for df in (player_df, team_df, dnp_df):
        assert df["season"].unique().tolist() == ["2025-26"]

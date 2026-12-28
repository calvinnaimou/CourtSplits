"""validate.py: each blocking rule fails on one targeted change to a valid,
made-up feed (conftest.py); each warning rule warns."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from pipeline.config import GameIdChange
from pipeline.validate import check_structure, redact, validate
from synthetic_feed import SEASON, last_day, raw_feed, write_feed

G1, G_OT1, G_OT2 = 22600001, 22600002, 22600004
LAST = date(2026, 10, 22)


def run(frames, **kw):
    player, dnp, team = frames
    args = dict(season=SEASON, file_date=LAST, first_game_date=date(2026, 10, 20))
    args.update(kw)
    return validate(player, dnp, team, **args)


def checks(items):
    return {i["check"] for i in items}


def player_row(player, game=G1, starter=False):
    rows = player[(player["game_id"] == game) & (player["starter"] == starter)]
    return rows.index[0]


def set_line(frames, idx, **new):
    """Change one player's stat line and the team row with it, so only the
    rule under test can fire."""
    player, _, team = frames
    r = player.loc[idx]
    t = team.index[(team["game_id"] == r["game_id"]) & (team["team"] == r["team"])][0]
    for col, value in new.items():
        delta = value - player.at[idx, col]
        player.at[idx, col] = value
        if col == "pts":
            team.at[t, "team_points"] += delta
            team.at[t, "q4"] += delta
        elif col in team.columns and col != "min":
            team.at[t, col] += delta


def test_valid_feed_passes(frames):
    r = run(frames)
    assert r.blocks == [] and r.frames is not None
    assert checks(r.warnings) == {"fallback_position"}  # made-up names have no position sheet entry
    assert r.trailing_dates == [] and r.latest_game_date == LAST
    assert set(r.frames["player_boxscore"]["season"]) == {SEASON}


@pytest.mark.parametrize("change,check", [
    (dict(reb=99), "identity_reb"),
    (dict(fgm=50), "identity_fgm_fga"),
    (dict(fg3a=0, fg3m=1), "identity_fg3m_fg3a"),
    (dict(fg3a=60), "identity_fg3a_fga"),
    (dict(ftm=30), "identity_ftm_fta"),
    (dict(pts=61), "identity_points"),
    (dict(stl=-1), "negative_value"),
])
def test_per_row_identities_block(frames, change, check):
    player = frames[0]
    idx = player_row(player)
    for col, value in change.items():
        player.at[idx, col] = value
    assert check in checks(run(frames).blocks)


def test_team_points_must_equal_player_points(frames):
    team = frames[2]
    t = team.index[team["game_id"] == G1][0]
    team.at[t, "team_points"] += 2
    team.at[t, "q1"] += 2
    assert checks(run(frames).blocks) == {"team_points_vs_players"}


def test_quarters_must_add_up(frames):
    frames[2].loc[frames[2].index[0], "q1"] += 1
    assert "quarters_vs_final" in checks(run(frames).blocks)


def test_starters(frames):
    player, _, team = frames
    player.at[player_row(player, starter=True), "starter"] = False
    assert "starters" in checks(run(frames).blocks)


def test_starter_names_must_match_team_file(frames):
    team = frames[2]
    team.loc[team.index[0], "starter_1"] = "Someone Else"
    assert checks(run(frames).blocks) == {"starters"}


def test_owners_example_omitted_player_with_rebounds_and_assists_blocks(frames):
    """An omitted player with 0 points, 8 rebounds, 5 assists: points still
    reconcile, but the team's rebounds and assists exceed the players'."""
    player = frames[0]
    idx = player_row(player)
    set_line(frames, idx, fgm=0, fga=0, fg3m=0, fg3a=0, ftm=0, fta=0, pts=0, oreb=3, dreb=5, reb=8, ast=5,
             stl=0, blk=0, tov=0, pf=0)
    frames = (player.drop(index=idx), frames[1], frames[2])
    r = run(frames)
    exceeds = [b for b in r.blocks if b["check"] == "team_exceeds_players"]
    assert len(exceeds) == 1 and exceeds[0]["game_id"] == G1
    assert exceeds[0]["values"] == {"oreb": 3, "dreb": 5, "reb": 8, "ast": 5}
    assert "team_points_vs_players" not in checks(r.blocks)


def test_players_exceeding_team_only_warns(frames):
    team = frames[2]
    t = team.index[team["game_id"] == G1][0]
    team.at[t, "tov"] -= 1
    team.at[t, "ast"] -= 2
    r = run(frames)
    assert r.blocks == []
    (w,) = [w for w in r.warnings if w["check"] == "players_exceed_team"]
    assert w["values"] == {"ast": -2, "tov": -1}


def test_tov_total_below_players_warns(frames):
    team = frames[2]
    team.loc[team.index[0], "tov_total"] = 0
    r = run(frames)
    assert r.blocks == [] and "tov_total_below_players" in checks(r.warnings)


@pytest.mark.parametrize("game", [G1, G_OT1, G_OT2])
@pytest.mark.parametrize("minutes_change,expected", [
    (-1.0, None), (-1.01, "warn"), (-10.0, "warn"), (-10.01, "block"), (1.0, None), (1.01, "excess"),
])
def test_minutes_thresholds(frames, game, minutes_change, expected):
    player = frames[0]
    player.at[player_row(player, game=game), "min"] += minutes_change
    r = run(frames)
    shortfall_blocks = [b for b in r.blocks if b["check"] == "minutes_shortfall"]
    shortfall_warns = [w for w in r.warnings if w["check"] == "minutes_shortfall"]
    excess = [w for w in r.warnings if w["check"] == "minutes_excess"]
    assert bool(shortfall_blocks) == (expected == "block")
    assert bool(shortfall_warns) == (expected == "warn")
    assert bool(excess) == (expected == "excess")
    for found in shortfall_blocks + shortfall_warns + excess:
        assert found["game_id"] == game


def test_wrong_season_blocks(frames):
    for df in frames:
        df.loc[df["game_id"] == G1, "game_id"] = 22500001
    assert "wrong_season" in checks(run(frames).blocks)


def test_player_team_not_in_game(frames):
    player = frames[0]
    team_names = set(frames[2].loc[frames[2]["game_id"] == G1, "team"])
    other = next(t for t in ["Boston", "Miami", "Denver", "Utah", "Chicago"] if t not in team_names)
    player.at[player_row(player), "team"] = other
    assert "player_team_not_in_game" in checks(run(frames).blocks)


def test_player_and_team_dates_disagree(frames):
    player = frames[0]
    player.at[player_row(player), "date"] += pd.Timedelta(days=1)
    assert "game_dates_disagree" in checks(run(frames).blocks)


def test_two_team_rows_per_game(frames):
    team = frames[2]
    frames = (frames[0], frames[1], team.drop(index=team.index[team["game_id"] == G1][0]))
    assert "team_rows_per_game" in checks(run(frames).blocks)


def test_game_sets_must_match(frames):
    player = frames[0]
    frames = (player[player["game_id"] != G1], frames[1], frames[2])
    assert "game_missing_from_player_file" in checks(run(frames).blocks)


def test_duplicate_primary_key(frames):
    dnp = frames[1]
    frames = (frames[0], pd.concat([dnp, dnp.iloc[[0]]], ignore_index=True), frames[2])
    assert "duplicate_key" in checks(run(frames).blocks)


def test_dtype_conversion_refuses_silent_coercion(frames):
    player = frames[0]
    player["fgm"] = player["fgm"].astype("float64")
    player.at[player.index[0], "fgm"] = 3.5
    assert "dtype" in checks(run(frames).blocks)


def test_null_in_boolean_column_blocks(frames):
    player = frames[0]
    player["starter"] = player["starter"].astype(object)
    player.at[player.index[0], "starter"] = np.nan
    assert "dtype_null" in checks(run(frames).blocks)


# --- H1: filename date vs latest game date -----------------------------------

def test_h1_filename_date_equal_to_latest_game(frames):
    r = run(frames, file_date=LAST)
    assert not r.blocks and r.trailing_dates == []


def test_h1_filename_date_after_latest_game_returns_trailing_dates(frames):
    r = run(frames, file_date=LAST + timedelta(days=2))
    assert not r.blocks
    assert r.trailing_dates == [LAST + timedelta(days=1), LAST + timedelta(days=2)]


def test_h1_filename_date_before_latest_game_blocks(frames):
    assert "filename_date_before_latest_game" in checks(run(frames, file_date=LAST - timedelta(days=1)).blocks)


# --- L3: overtime counted per game -------------------------------------------

def test_l3_rows_disagreeing_on_overtime_warn_and_use_larger_count(frames):
    team = frames[2]
    t = team.index[team["game_id"] == G_OT1][0]
    team.at[t, "q4"] += team.at[t, "ot1"]
    team.at[t, "ot1"] = np.nan  # this row now shows no overtime; the other shows one
    r = run(frames)
    assert "overtime_rows_disagree" in checks(r.warnings)
    # Both teams' players played 265 minutes: no shortfall for either, so
    # both used the larger (1-OT) count.
    assert not [i for i in r.blocks + r.warnings if i["check"].startswith("minutes")]


def test_l3_extra_overtime_marker_applies_to_both_teams(frames):
    team = frames[2]
    t = team.index[team["game_id"] == G1][0]
    team.at[t, "ot1"] = 0
    r = run(frames)
    assert "overtime_rows_disagree" in checks(r.warnings)
    short = [b for b in r.blocks if b["check"] == "minutes_shortfall"]
    assert len(short) == 2 and all(b["values"]["shortfall"] == 25.0 for b in short)


# --- Nothing goes backwards and L4 game-ID changes ---------------------------

def test_stored_game_missing_blocks(frames):
    r = run(frames, stored_game_ids={G1, 22600099})
    assert [b["game_id"] for b in r.blocks if b["check"] == "stored_game_missing"] == [22600099]


def test_latest_date_moving_back_blocks(frames):
    assert "latest_date_moved_back" in checks(run(frames, stored_loaded_through=LAST + timedelta(days=1)).blocks)


def _renumber(frames, old=G1, new=22600099):
    for df in frames:
        df.loc[df["game_id"] == old, "game_id"] = new
    team = frames[2]
    rows = team[team["game_id"] == new]
    return rows["date"].iloc[0].date(), frozenset(rows["team"])


def _change(game_date, teams, old=G1, new=22600099):
    return GameIdChange(SEASON, old, new, game_date, teams, "support reply", date(2026, 10, 23))


def test_l4_matching_game_id_change_excuses_the_missing_id(frames):
    game_date, teams = _renumber(frames)
    r = run(frames, stored_game_ids={G1}, game_id_changes=[_change(game_date, teams)])
    assert r.blocks == []
    assert r.game_id_changes_applied == [{"old_game_id": G1, "new_game_id": 22600099}]


@pytest.mark.parametrize("variant", ["date", "teams", "absent"])
def test_l4_mismatched_entry_still_blocks(frames, variant):
    game_date, teams = _renumber(frames)
    if variant == "date":
        entry = _change(game_date + timedelta(days=1), teams)
    elif variant == "teams":
        entry = _change(game_date, frozenset({"Gotham", "Metropolis"}))
    else:
        entry = _change(game_date, teams, new=22600098)
    r = run(frames, stored_game_ids={G1}, game_id_changes=[entry])
    assert "stored_game_missing" in checks(r.blocks)
    assert r.game_id_changes_applied == [] and r.game_id_changes_unmatched


def test_l4_entry_cannot_excuse_another_check(frames):
    game_date, teams = _renumber(frames)
    team = frames[2]
    team.loc[team.index[team["game_id"] == 22600099][0], "q1"] += 1
    r = run(frames, stored_game_ids={G1}, game_id_changes=[_change(game_date, teams)])
    assert checks(r.blocks) == {"quarters_vs_final"}


# --- Structure ---------------------------------------------------------------

def test_structure_passes_on_valid_files(base_paths):
    sheets, blocks = check_structure(*base_paths, SEASON)
    assert blocks == [] and sheets == {"player": "NBA-2026-27-PLAYER", "dnp": "DNP-DND-NWT", "team": "NBA-2026-27-TEAM"}


def test_structure_header_change_blocks(base_raw, tmp_path):
    raw = {k: v.copy() for k, v in base_raw.items()}
    raw["team"] = raw["team"].rename(columns={"CLOSING TOTAL": "CLOSE TOTAL"})
    _, blocks = check_structure(*write_feed(raw, tmp_path, last_day(raw)), SEASON)
    assert checks(blocks) == {"structure_headers"}


def test_structure_column_order_change_blocks(base_raw, tmp_path):
    raw = {k: v.copy() for k, v in base_raw.items()}
    cols = list(raw["player"].columns)
    cols[10], cols[11] = cols[11], cols[10]
    raw["player"] = raw["player"][cols]
    _, blocks = check_structure(*write_feed(raw, tmp_path, last_day(raw)), SEASON)
    assert blocks[0]["values"]["order_differs"] is True


def test_structure_wrong_season_sheet_blocks(base_raw, tmp_path):
    _, blocks = check_structure(*write_feed(base_raw, tmp_path, last_day(base_raw), season="2027-28"), SEASON)
    assert "wrong_season" in checks(blocks)


def test_structure_missing_dnp_sheet_blocks(base_raw, tmp_path):
    player_path, team_path = write_feed(base_raw, tmp_path, last_day(base_raw))
    with pd.ExcelWriter(player_path) as w:
        base_raw["player"].to_excel(w, sheet_name="NBA-2026-27-PLAYER", index=False)
    _, blocks = check_structure(player_path, team_path, SEASON)
    assert "structure_dnp_sheet" in checks(blocks)


def test_redact_strips_values():
    assert redact([{"check": "x", "game_id": 1, "values": {"shortfall": 3.3}}]) == [{"check": "x", "game_id": 1}]


# --- Missing betting lines (independent review, finding 1) --------------------

LINE_COLUMNS = ["opening_spread", "opening_total", "closing_spread", "closing_total"]


@pytest.mark.parametrize("column", LINE_COLUMNS)
@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_missing_or_non_finite_betting_line_blocks(frames, column, bad):
    team = frames[2]
    team[column] = team[column].astype("float64")
    team.at[team.index[0], column] = bad
    r = run(frames)
    blocked = [b for b in r.blocks if b["check"] == "missing_betting_line"]
    assert len(blocked) == 1 and r.frames is None
    assert blocked[0]["game_id"] == int(team.at[team.index[0], "game_id"])
    assert blocked[0]["values"]["columns"] == [column]
    assert "values" not in redact(blocked)[0]  # identifiers only outside the dry run


def test_zero_betting_lines_are_legitimate(frames):
    team = frames[2]
    team.loc[team.index[:2], ["opening_spread", "closing_spread"]] = 0.0  # pick'em
    r = run(frames)
    assert r.blocks == [] and r.frames is not None
    assert (r.frames["team_boxscore"]["closing_spread"] == 0).sum() == 2


def test_blank_spread_cell_in_the_workbook_blocks_end_to_end(tmp_path):
    from pipeline import checks as pipeline_checks

    raw = raw_feed()
    raw["team"].loc[0, "CLOSING SPREAD"] = np.nan  # an empty Excel cell
    player_path, team_path = write_feed(raw, tmp_path, last_day(raw))
    report = pipeline_checks.run_checks(player_path, team_path, season=SEASON, file_date=last_day(raw),
                                        first_game_date=date(2026, 10, 20))
    assert report.status == pipeline_checks.BLOCKED and report.frames is None
    assert "missing_betting_line" in checks(report.blocks)

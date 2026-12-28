"""Auto-fixes and omissions for DNP entries (design doc §2.6, §4.3.6).

DNP entries are secondary information (display only), so an ambiguous one
is left out and logged, never blocking. Only these rules remove entries:

  fixes
    exact_duplicate     identical rows -> keep one
    rule_1_date         same player and game listed under different dates ->
                        keep the one copy dated like the team file's game
    rule_2_played       the player has a stat line in that same game -> the
                        DNP entry contradicts it and goes
  omissions
    ambiguous_duplicate same player and game, but zero or several copies
                        match the game date, or they differ in status or
                        reason
    unknown_game        the game isn't in the team file
    team_not_in_game    the entry's team isn't one of that game's two teams

A DNP entry is NEVER removed because the player has no stat row for that
game -- that is what every legitimate DNP entry looks like -- nor because
the player has no stat rows anywhere in the season (revision 3, C5).

The fixes/omissions lists carry identifiers only (rule, game, player, team),
never stat values, so they're safe for run logs and refresh_runs.
"""

import pandas as pd

KEY = ["game_id", "player_id"]


def _ident(row, rule: str) -> dict:
    return {
        "rule": rule, "game_id": int(row["game_id"]), "player_id": int(row["player_id"]),
        "player_name": None if pd.isna(row["player_name"]) else str(row["player_name"]),
        "team": None if pd.isna(row["team"]) else str(row["team"]),
    }


def _game_dates(team: pd.DataFrame) -> pd.Series:
    """game_id -> its single date in the team file (games whose two rows
    disagree on the date get NaT; validation blocks those anyway)."""
    dates = pd.to_datetime(team["date"]).dt.normalize()
    per_game = dates.groupby(team["game_id"]).agg(lambda s: s.iloc[0] if s.nunique() == 1 else pd.NaT)
    return per_game


def repair(player: pd.DataFrame, dnp: pd.DataFrame, team: pd.DataFrame) -> tuple:
    """Returns (player, repaired dnp, team, fixes, omissions)."""
    fixes, omissions = [], []
    dnp = dnp.copy()
    dnp["date"] = pd.to_datetime(dnp["date"])

    # Exact duplicates.
    exact = dnp.duplicated(keep="first")
    fixes += [_ident(r, "exact_duplicate") for _, r in dnp[exact].iterrows()]
    dnp = dnp[~exact]

    # Rule 1 / ambiguous duplicates.
    game_dates = _game_dates(team)
    dup_mask = dnp.duplicated(KEY, keep=False)
    keep_index = []
    # Copies may also differ in opponent (the mis-dated copy carries the
    # other date's opponent, as in the real 2026-27 file); only a status or
    # reason difference makes the entry itself ambiguous (§4.3.6).
    others = ["status", "reason"]
    for _, group in dnp[dup_mask].groupby(KEY, sort=True):
        game_date = game_dates.get(group["game_id"].iloc[0], pd.NaT)
        same_otherwise = len(group[others].astype(str).drop_duplicates()) == 1
        matches = group[group["date"].dt.normalize() == game_date] if pd.notna(game_date) else group.iloc[0:0]
        if same_otherwise and len(matches) == 1:
            keep_index.append(matches.index[0])
            fixes += [_ident(r, "rule_1_date") for i, r in group.iterrows() if i != matches.index[0]]
        else:
            omissions += [_ident(r, "ambiguous_duplicate") for _, r in group.iterrows()]
    dnp = pd.concat([dnp[~dup_mask], dnp.loc[keep_index]])

    # Rule 2: a stat line for the same player in the same game.
    played = pd.MultiIndex.from_frame(player[KEY].drop_duplicates())
    contradicted = pd.MultiIndex.from_frame(dnp[KEY]).isin(played)
    fixes += [_ident(r, "rule_2_played") for _, r in dnp[contradicted].iterrows()]
    dnp = dnp[~contradicted]

    # Game or team not in the box scores.
    game_teams = team.groupby("game_id")["team"].agg(lambda s: frozenset(s))
    unknown = ~dnp["game_id"].isin(game_teams.index)
    omissions += [_ident(r, "unknown_game") for _, r in dnp[unknown].iterrows()]
    dnp = dnp[~unknown]
    wrong_team = [r["team"] not in game_teams[r["game_id"]] for _, r in dnp.iterrows()]
    wrong_team = pd.Series(wrong_team, index=dnp.index, dtype=bool)
    omissions += [_ident(r, "team_not_in_game") for _, r in dnp[wrong_team].iterrows()]
    dnp = dnp[~wrong_team]

    dnp = dnp.sort_values(["player_id", "date"]).reset_index(drop=True)
    return player, dnp, team, fixes, omissions

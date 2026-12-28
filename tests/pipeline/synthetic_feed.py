"""Made-up BigDataBall-shaped feeds for the pipeline tests.

No purchased data: players are invented ("Test Player 7-3"), stat lines are
generated to be internally consistent (identities hold, team totals equal
player sums, 240 + 25 x OT minutes), and only the public team names are
real -- they have to be, since validation maps teams by those names.

raw_feed() builds the three raw sheets as DataFrames with BigDataBall's
exact headers; write_feed() saves them as two .xlsx workbooks named like
the real feeds; preprocessed() runs the real scripts/preprocess.py over them.
"""

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline.validate import DNP_HEADERS, PLAYER_HEADERS, TEAM_HEADERS

TEAMS = ["Boston", "Miami", "Denver", "Utah", "Chicago", "Toronto", "Phoenix", "Dallas"]
FIRST_GAME = date(2026, 10, 20)
SEASON = "2026-27"


def _player_line(rng, minutes):
    fgm = int(rng.integers(0, 9))
    fg3m = int(rng.integers(0, fgm + 1))
    ftm = int(rng.integers(0, 5))
    oreb, dreb = int(rng.integers(0, 3)), int(rng.integers(0, 6))
    return {
        "MIN": minutes, "FG": fgm, "FGA": fgm + 2, "3P": fg3m, "3PA": fg3m + 1, "FT": ftm, "FTA": ftm + 1,
        "OR": oreb, "DR": dreb, "TOT": oreb + dreb, "A": int(rng.integers(0, 6)), "PF": int(rng.integers(0, 4)),
        "ST": int(rng.integers(0, 3)), "TO": int(rng.integers(0, 3)), "BL": int(rng.integers(0, 2)),
        "PTS": 2 * fgm + fg3m + ftm,
    }


def raw_feed(n_days: int = 3, games_per_day: int = 2, overtime: dict | None = None,
             first_day: date = FIRST_GAME, seed: int = 7) -> dict:
    """{"player": df, "dnp": df, "team": df}. overtime: {game_index: periods}."""
    rng = np.random.default_rng(seed)
    overtime = overtime or {}
    player_rows, dnp_rows, team_rows = [], [], []
    game_index = 0
    for day_offset in range(n_days):
        day = first_day + timedelta(days=day_offset)
        order = list(rng.permutation(TEAMS))
        for g in range(games_per_day):
            game_index += 1
            game_id = 22600000 + game_index
            home, away = order[2 * g], order[2 * g + 1]
            ot = overtime.get(game_index, 0)
            for team, opp, venue in ((home, away, "H"), (away, home, "R")):
                t_idx = TEAMS.index(team)
                lines = []
                for slot in range(10):
                    starter = slot < 5
                    minutes = (30.0 if starter else 18.0) + (5.0 * ot if starter else 0.0)
                    line = _player_line(rng, minutes)
                    name = f"Test Player {t_idx}-{slot}"
                    lines.append((name, starter, line))
                    player_rows.append({
                        "BIGDATABALL DATASET": "NBA 2026-2027 Regular Season", "GAME-ID": game_id,
                        "DATE": day.strftime("%m/%d/%Y"), "PLAYER-ID": 9_100_000 + t_idx * 100 + slot,
                        "PLAYER FULL NAME": name, "POSITION": "G", "OWN TEAM": team, "OPPONENT TEAM": opp,
                        "VENUE (R/H/N)": venue, "STARTER (Y/N)": "Y" if starter else "N", **line,
                        "USAGE RATE (%)": 20.0, "DAYS REST": 1,
                    })
                totals = {k: sum(l[2][k] for l in lines) for k in lines[0][2] if k != "MIN"}
                pts = totals["PTS"]
                ot_points = [3] * ot
                reg = pts - sum(ot_points)
                quarters = [reg // 4, reg // 4, reg // 4, reg - 3 * (reg // 4)]
                ot_cols = {f"OT{i}": (ot_points[i - 1] if i <= ot else np.nan) for i in range(1, 6)}
                team_rows.append({
                    "BIGDATABALL DATASET": "NBA 2026-2027 Regular Season", "GAME-ID": game_id,
                    "DATE": day.strftime("%m/%d/%Y"), "TEAM": team, "VENUE (R/H/N)": venue,
                    "1Q": quarters[0], "2Q": quarters[1], "3Q": quarters[2], "4Q": quarters[3], **ot_cols,
                    "F": pts, "MIN": 240 + 25 * ot,
                    **{k: totals[k] for k in ("FG", "FGA", "3P", "3PA", "FT", "FTA", "OR", "DR", "TOT",
                                              "A", "PF", "ST", "TO")},
                    "TO TO": totals["TO"] + 1, "BL": totals["BL"], "PTS": pts,
                    "POSS": 100.0, "PACE": 99.5, "OEFF": 110.0, "DEFF": 108.0, "TEAM REST DAYS": "1",
                    "STARTING LINEUPS": lines[0][0], "Unnamed: 38": lines[1][0], "Unnamed: 39": lines[2][0],
                    "Unnamed: 40": lines[3][0], "Unnamed: 41": lines[4][0],
                    "CREW CHIEF": "Test Ref", "REFEREE & UMPIRE": "Test Ref 2", "OPENING ODDS": "-3 -10",
                    "OPENING SPREAD": -3.0 if venue == "H" else 3.0, "OPENING TOTAL": 220.5,
                    "LINE MOVEMENT #1": "x", "LINE MOVEMENT #2": "x", "LINE MOVEMENT #3": "x",
                    "CLOSING ODDS": "-3 -10", "CLOSING SPREAD": -3.0 if venue == "H" else 3.0,
                    "CLOSING TOTAL": 221.5, "MONEYLINE": "-150", "HALFTIME": "110.5u 10",
                    "BOX SCORE URL": "https://example.invalid/box", "FULL GAME ODDS URL": "https://example.invalid/odds",
                })
                # One DNP entry per team-game, for a player with no stat row.
                dnp_rows.append({
                    "GAME DATE": pd.Timestamp(day), "GAME-ID": game_id, "TEAM": team, "OPPONENT": opp,
                    "PLAYER-ID": 9_100_000 + t_idx * 100 + 50, "PLAYER NAME": f"Test Reserve {t_idx}",
                    "STATUS": "DNP", "REASON": "COACH'S DECISION",
                })
    return {
        "player": pd.DataFrame(player_rows, columns=PLAYER_HEADERS),
        "dnp": pd.DataFrame(dnp_rows, columns=DNP_HEADERS),
        "team": pd.DataFrame(team_rows, columns=TEAM_HEADERS),
    }


def feed_names(file_date: date) -> tuple:
    stamp = file_date.strftime("%m-%d-%Y")
    return f"{stamp}-nba-season-player-feed.xlsx", f"{stamp}-nba-season-team-feed.xlsx"


def write_feed(raw: dict, directory: Path, file_date: date, season: str = SEASON) -> tuple:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    player_name, team_name = feed_names(file_date)
    player_path, team_path = directory / player_name, directory / team_name
    with pd.ExcelWriter(player_path) as w:
        raw["player"].to_excel(w, sheet_name=f"NBA-{season}-PLAYER", index=False)
        raw["dnp"].to_excel(w, sheet_name="DNP-DND-NWT", index=False)
        pd.DataFrame({"x": [1]}).to_excel(w, sheet_name="METADATA", index=False)
    with pd.ExcelWriter(team_path) as w:
        raw["team"].to_excel(w, sheet_name=f"NBA-{season}-TEAM", index=False)
        pd.DataFrame({"x": [1]}).to_excel(w, sheet_name="METADATA", index=False)
    return player_path, team_path


def preprocessed(player_path, team_path, season: str = SEASON) -> tuple:
    from pipeline.preprocessing import preprocess

    return (
        preprocess.preprocess_player_boxscore(player_path, f"NBA-{season}-PLAYER"),
        preprocess.preprocess_player_dnp(player_path, "DNP-DND-NWT"),
        preprocess.preprocess_team_boxscore(team_path, f"NBA-{season}-TEAM"),
    )


def last_day(raw: dict) -> date:
    return pd.to_datetime(raw["team"]["DATE"], format="%m/%d/%Y").max().date()

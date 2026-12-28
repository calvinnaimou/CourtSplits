"""Structure, game-level and player-level validation (design doc §2.5.3,
§4.6.2).

Every finding is an Item: a check name plus identifiers (game, team,
player), and optionally "values" -- measured numbers such as a minutes
shortfall. Values are for the owner's local dry run only; redact() strips
them before anything goes to the GitHub run log or refresh_runs, which may
carry only counts, game IDs and player/team names.

Blocks are core-data problems (the update is refused); warnings are logged
and the data still loads.
"""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from engine.live_db import _DTYPES
from engine.seasons import season_of
from pipeline.preprocessing import preprocess
from pipeline.timeutil import date_range

# --- Structure --------------------------------------------------------------

PLAYER_SHEET_RE = re.compile(r"^NBA-(\d{4})-(\d{2})-PLAYER$")
TEAM_SHEET_RE = re.compile(r"^NBA-(\d{4})-(\d{2})-TEAM$")
DNP_SHEET = "DNP-DND-NWT"

# Exact cleaned headers of the 2026-27 files (identical to 2025-26's).
PLAYER_HEADERS = [
    "BIGDATABALL DATASET", "GAME-ID", "DATE", "PLAYER-ID", "PLAYER FULL NAME", "POSITION",
    "OWN TEAM", "OPPONENT TEAM", "VENUE (R/H/N)", "STARTER (Y/N)", "MIN", "FG", "FGA", "3P",
    "3PA", "FT", "FTA", "OR", "DR", "TOT", "A", "PF", "ST", "TO", "BL", "PTS",
    "USAGE RATE (%)", "DAYS REST",
]
DNP_HEADERS = ["GAME DATE", "GAME-ID", "TEAM", "OPPONENT", "PLAYER-ID", "PLAYER NAME", "STATUS", "REASON"]
TEAM_HEADERS = [
    "BIGDATABALL DATASET", "GAME-ID", "DATE", "TEAM", "VENUE (R/H/N)", "1Q", "2Q", "3Q", "4Q",
    "OT1", "OT2", "OT3", "OT4", "OT5", "F", "MIN", "FG", "FGA", "3P", "3PA", "FT", "FTA", "OR",
    "DR", "TOT", "A", "PF", "ST", "TO", "TO TO", "BL", "PTS", "POSS", "PACE", "OEFF", "DEFF",
    "TEAM REST DAYS", "STARTING LINEUPS", "Unnamed: 38", "Unnamed: 39", "Unnamed: 40",
    "Unnamed: 41", "CREW CHIEF", "REFEREE & UMPIRE", "OPENING ODDS", "OPENING SPREAD",
    "OPENING TOTAL", "LINE MOVEMENT #1", "LINE MOVEMENT #2", "LINE MOVEMENT #3", "CLOSING ODDS",
    "CLOSING SPREAD", "CLOSING TOTAL", "MONEYLINE", "HALFTIME", "BOX SCORE URL",
    "FULL GAME ODDS URL",
]

# --- Thresholds (§4.6.2) ----------------------------------------------------

COUNTING_STATS = ["fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "oreb", "dreb", "reb", "ast", "stl", "blk", "pf", "tov"]
OT_COLUMNS = ["ot1", "ot2", "ot3", "ot4", "ot5"]
REGULATION_MINUTES = 240
OT_MINUTES = 25
MINUTES_WARN = 1.0
MINUTES_BLOCK = 10.0
PRIMARY_KEYS = {
    "player_boxscore": ["game_id", "player_id"],
    "player_dnp": ["game_id", "player_id"],
    "team_boxscore": ["game_id", "team"],
}
FALLBACK_POSITION_SOURCES = {"espn", "raw"}
# Betting lines every team row must have (independent review, finding 1):
# covered_spread_* is derived as (margin + spread) > 0, so a blank spread
# would silently load as "didn't cover". 0 (a pick'em spread) is legitimate.
REQUIRED_LINE_COLUMNS = ["opening_spread", "opening_total", "closing_spread", "closing_total"]


def item(check: str, game_id=None, team=None, player=None, values=None) -> dict:
    out = {"check": check}
    if game_id is not None:
        out["game_id"] = int(game_id)
    if team is not None:
        out["team"] = str(team)
    if player is not None:
        out["player"] = str(player)
    if values:
        out["values"] = values
    return out


def redact(items: list) -> list:
    return [{k: v for k, v in i.items() if k != "values"} for i in items]


@dataclass
class Result:
    blocks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    trailing_dates: list = field(default_factory=list)
    game_id_changes_applied: list = field(default_factory=list)
    game_id_changes_unmatched: list = field(default_factory=list)
    frames: dict | None = None  # typed, with season; set when conversion succeeded
    latest_game_date: date | None = None

    @property
    def blocked(self) -> bool:
        return bool(self.blocks)


def _sheet_season(match) -> str:
    return f"{match.group(1)}-{match.group(2)}"


def check_structure(player_path, team_path, season: str, excel_file=pd.ExcelFile) -> tuple:
    """({"player": sheet, "dnp": sheet, "team": sheet}, blocks)."""
    blocks, sheets = [], {}
    for kind, path, pattern in (("player", player_path, PLAYER_SHEET_RE), ("team", team_path, TEAM_SHEET_RE)):
        try:
            book = excel_file(path)
            names = book.sheet_names
        except Exception as exc:
            blocks.append(item("structure_unreadable", values={"file": kind, "error": type(exc).__name__}))
            continue
        main = [(n, m) for n in names if (m := pattern.match(n))]
        if len(main) != 1:
            blocks.append(item("structure_main_sheet", values={"file": kind, "found": [n for n, _ in main]}))
            continue
        name, match = main[0]
        if _sheet_season(match) != season:
            blocks.append(item("wrong_season", values={"sheet": name, "active_season": season}))
            continue
        sheets[kind] = (book, name)
        if kind == "player":
            if DNP_SHEET not in names:
                blocks.append(item("structure_dnp_sheet"))
            else:
                sheets["dnp"] = (book, DNP_SHEET)
    expected = {"player": PLAYER_HEADERS, "dnp": DNP_HEADERS, "team": TEAM_HEADERS}
    out = {}
    for kind, (book, name) in sheets.items():
        header = pd.read_excel(book, sheet_name=name, nrows=0).columns
        header = list(preprocess.clean_column_names(header))
        if header != expected[kind]:
            missing = [h for h in expected[kind] if h not in header]
            extra = [h for h in header if h not in expected[kind]]
            blocks.append(item("structure_headers", values={"sheet": kind, "missing": missing, "unexpected": extra,
                                                           "order_differs": not missing and not extra}))
        out[kind] = name
    return out, blocks


# --- Typing -----------------------------------------------------------------

def to_typed(df: pd.DataFrame, table: str, season: str) -> tuple:
    """(typed frame, blocks): the exact columns and dtypes of the live tables
    (engine/live_db.py _DTYPES + date), with `season` added. Refuses rather
    than letting pandas silently coerce: NaN in a bool column would become
    True, and 3.5 cast to int64 would become 3."""
    blocks = []
    df = preprocess.coerce_object_columns(df.copy())
    df["season"] = season
    dtypes = _DTYPES[table]
    expected_cols = set(dtypes) | {"date"}
    if set(df.columns) != expected_cols:
        blocks.append(item("dtype_columns", values={
            "table": table, "missing": sorted(expected_cols - set(df.columns)),
            "unexpected": sorted(set(df.columns) - expected_cols)}))
        return None, blocks
    try:
        df["date"] = pd.to_datetime(df["date"])
    except (ValueError, TypeError):
        blocks.append(item("dtype", values={"table": table, "column": "date"}))
    if df["date"].isna().any():
        blocks.append(item("dtype_null", values={"table": table, "column": "date"}))
    for col, dtype in dtypes.items():
        s = df[col]
        if dtype in ("int64", "bool") and s.isna().any():
            blocks.append(item("dtype_null", values={"table": table, "column": col}))
            continue
        try:
            if dtype == "int64":
                numeric = pd.to_numeric(s)
                if not (numeric == numeric.round()).all():
                    raise ValueError("non-integer")
                df[col] = numeric.astype("int64")
            elif dtype == "bool":
                if not s.isin([True, False]).all():
                    raise ValueError("non-boolean")
                df[col] = s.astype("bool")
            elif dtype == "float64":
                df[col] = pd.to_numeric(s).astype("float64")
            else:
                df[col] = s.astype(dtype)
        except (ValueError, TypeError):
            blocks.append(item("dtype", values={"table": table, "column": col}))
    if blocks:
        return None, blocks
    return df, blocks


# --- Game-level and player-level checks -------------------------------------

def _game_level(player, dnp, team, season, file_date, first_game_date, result: Result) -> None:
    blocks, warnings = result.blocks, result.warnings

    for table, df in (("player_boxscore", player), ("player_dnp", dnp), ("team_boxscore", team)):
        bad = sorted({int(g) for g in df["game_id"] if _safe_season(g) != season})
        blocks += [item("wrong_season", game_id=g, values={"table": table}) for g in bad]
        dupes = df[df.duplicated(PRIMARY_KEYS[table], keep=False)]
        for key, _ in dupes.groupby(PRIMARY_KEYS[table]):
            blocks.append(item("duplicate_key", game_id=key[0], values={"table": table, "key": [str(k) for k in key]}))

    player_games, team_games = set(player["game_id"]), set(team["game_id"])
    for g in sorted(player_games - team_games):
        blocks.append(item("game_missing_from_team_file", game_id=g))
    for g in sorted(team_games - player_games):
        blocks.append(item("game_missing_from_player_file", game_id=g))

    per_game = team.groupby("game_id")
    ok_games = set()
    for g, rows in per_game:
        if len(rows) != 2 or rows["team"].nunique() != 2:
            blocks.append(item("team_rows_per_game", game_id=g, values={"rows": len(rows)}))
            continue
        if rows["date"].nunique() != 1:
            blocks.append(item("game_dates_disagree", game_id=g))
            continue
        ok_games.add(g)
    good_team = team[team["game_id"].isin(ok_games)]
    game_teams = good_team.groupby("game_id")["team"].agg(frozenset)
    game_date = good_team.groupby("game_id")["date"].first()

    known = player[player["game_id"].isin(ok_games)]
    for _, r in known.iterrows():
        if r["team"] not in game_teams[r["game_id"]]:
            blocks.append(item("player_team_not_in_game", game_id=r["game_id"], team=r["team"], player=r["player_name"]))
        elif r["date"] != game_date[r["game_id"]]:
            blocks.append(item("game_dates_disagree", game_id=r["game_id"], team=r["team"], player=r["player_name"]))

    lines = team[REQUIRED_LINE_COLUMNS].to_numpy(dtype="float64")
    for (_, r), finite in zip(team.iterrows(), np.isfinite(lines)):
        if not finite.all():
            missing = [c for c, ok in zip(REQUIRED_LINE_COLUMNS, finite) if not ok]
            blocks.append(item("missing_betting_line", game_id=r["game_id"], team=r["team"],
                               values={"columns": missing}))

    quarters = team[["q1", "q2", "q3", "q4"]].sum(axis=1) + team[OT_COLUMNS].fillna(0).sum(axis=1)
    for _, r in team[quarters != team["team_points"]].iterrows():
        blocks.append(item("quarters_vs_final", game_id=r["game_id"], team=r["team"]))

    # Filename date vs latest game date (H1).
    if len(team):
        latest = team["date"].max().date()
        result.latest_game_date = latest
        if file_date < latest:
            blocks.append(item("filename_date_before_latest_game", values={"file_date": str(file_date), "latest": str(latest)}))
        else:
            result.trailing_dates = list(date_range(latest + timedelta(days=1), file_date))
    elif file_date >= first_game_date:
        result.trailing_dates = list(date_range(first_game_date, file_date))

    # Overtime counted per game across both rows (L3).
    ot_counts = team[OT_COLUMNS].notna().sum(axis=1)
    for g, counts in ot_counts.groupby(team["game_id"]):
        if g in ok_games and counts.nunique() > 1:
            warnings.append(item("overtime_rows_disagree", game_id=g, values={"counts": sorted(int(c) for c in counts)}))


def _safe_season(game_id):
    try:
        return season_of(game_id)
    except (ValueError, TypeError):
        return None


def _player_level(player, team, result: Result) -> None:
    blocks, warnings = result.blocks, result.warnings

    # Per-row identities.
    p = player
    rules = {
        "identity_reb": p["oreb"] + p["dreb"] != p["reb"],
        "identity_fgm_fga": p["fgm"] > p["fga"],
        "identity_fg3m_fg3a": p["fg3m"] > p["fg3a"],
        "identity_fg3a_fga": p["fg3a"] > p["fga"],
        "identity_ftm_fta": p["ftm"] > p["fta"],
        "identity_points": 2 * p["fgm"] + p["fg3m"] + p["ftm"] != p["pts"],
        "negative_value": (p[COUNTING_STATS + ["pts"]] < 0).any(axis=1) | (p["min"] < 0),
        "minutes_missing": p["min"].isna(),
    }
    for check, mask in rules.items():
        for _, r in p[mask].iterrows():
            blocks.append(item(check, game_id=r["game_id"], team=r["team"], player=r["player_name"]))

    tg = team.set_index(["game_id", "team"])
    sums = p.groupby(["game_id", "team"])[COUNTING_STATS + ["pts", "min"]].sum()
    rows = p.groupby(["game_id", "team"]).size()
    starters = p[p["starter"]].groupby(["game_id", "team"])["player_name"].agg(list)
    ot = team[OT_COLUMNS].notna().sum(axis=1).groupby(team["game_id"]).max()

    for key, t in tg.iterrows():
        g, name = key
        if key not in sums.index:
            blocks.append(item("too_few_player_rows", game_id=g, team=name, values={"rows": 0}))
            continue
        s = sums.loc[key]
        if rows[key] < 5:
            blocks.append(item("too_few_player_rows", game_id=g, team=name, values={"rows": int(rows[key])}))
        if s["pts"] != t["team_points"]:
            blocks.append(item("team_points_vs_players", game_id=g, team=name,
                               values={"team": int(t["team_points"]), "players": int(s["pts"])}))
        listed = starters.get(key, [])
        expected = {t[f"starter_{i}"] for i in range(1, 6)}
        if len(listed) != 5 or set(listed) != expected:
            blocks.append(item("starters", game_id=g, team=name, values={"count": len(listed)}))
        over = {c: int(t[c] - s[c]) for c in COUNTING_STATS if t[c] > s[c]}
        under = {c: int(t[c] - s[c]) for c in COUNTING_STATS if t[c] < s[c]}
        if over:
            blocks.append(item("team_exceeds_players", game_id=g, team=name, values=over))
        if under:
            warnings.append(item("players_exceed_team", game_id=g, team=name, values=under))
        if t["tov_total"] < s["tov"]:
            warnings.append(item("tov_total_below_players", game_id=g, team=name,
                                 values={"gap": int(t["tov_total"] - s["tov"])}))
        expected_min = REGULATION_MINUTES + OT_MINUTES * int(ot.get(g, 0))
        shortfall = round(expected_min - float(s["min"]), 2)
        if shortfall > MINUTES_BLOCK:
            blocks.append(item("minutes_shortfall", game_id=g, team=name, values={"shortfall": shortfall}))
        elif shortfall > MINUTES_WARN:
            warnings.append(item("minutes_shortfall", game_id=g, team=name, values={"shortfall": shortfall}))
        elif -shortfall > MINUTES_WARN:
            warnings.append(item("minutes_excess", game_id=g, team=name, values={"excess": -shortfall}))

    names = pd.Series(sorted(p["player_name"].dropna().unique()))
    if len(names):
        sources = preprocess.position_sources(names)
        for name, source in zip(names, sources):
            if source in FALLBACK_POSITION_SOURCES:
                warnings.append(item("fallback_position", player=name, values={"source": source}))


def _nothing_backwards(team, stored_game_ids, stored_loaded_through, game_id_changes, season, result: Result) -> None:
    if stored_loaded_through is not None and result.latest_game_date is not None \
            and result.latest_game_date < stored_loaded_through:
        result.blocks.append(item("latest_date_moved_back", values={
            "latest": str(result.latest_game_date), "loaded_through": str(stored_loaded_through)}))
    if stored_loaded_through is not None and result.latest_game_date is None and stored_game_ids:
        result.blocks.append(item("latest_date_moved_back", values={"latest": None}))
    present = set(team["game_id"])
    missing = sorted(set(stored_game_ids) - present)
    changes = {c.old_game_id: c for c in game_id_changes if c.season == season}
    info = team.groupby("game_id").agg(date=("date", "first"), teams=("team", frozenset))
    for old in missing:
        change = changes.get(old)
        if change is not None and change.new_game_id in info.index:
            new = info.loc[change.new_game_id]
            if new["date"].date() == change.date and new["teams"] == change.teams:
                result.game_id_changes_applied.append({"old_game_id": old, "new_game_id": change.new_game_id})
                continue
        if change is not None:
            result.game_id_changes_unmatched.append({"old_game_id": old, "new_game_id": change.new_game_id})
        result.blocks.append(item("stored_game_missing", game_id=old))


def validate(player: pd.DataFrame, dnp: pd.DataFrame, team: pd.DataFrame, *, season: str,
             file_date: date, first_game_date: date, stored_game_ids=frozenset(),
             stored_loaded_through: date | None = None, game_id_changes=()) -> Result:
    """Takes the repaired preprocessing output; returns a Result whose
    `frames` are the typed live-table frames when nothing blocked."""
    result = Result()
    typed = {}
    for table, df in (("player_boxscore", player), ("player_dnp", dnp), ("team_boxscore", team)):
        frame, blocks = to_typed(df, table, season)
        result.blocks += blocks
        typed[table] = frame
    if result.blocks:
        return result  # nothing below is reliable on untyped data
    p, d, t = typed["player_boxscore"], typed["player_dnp"], typed["team_boxscore"]
    _game_level(p, d, t, season, file_date, first_game_date, result)
    _player_level(p, t, result)
    _nothing_backwards(t, stored_game_ids, stored_loaded_through, game_id_changes, season, result)
    if not result.blocks:
        result.frames = typed
    return result

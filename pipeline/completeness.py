"""Completeness against ESPN, and the freshness advance (design doc §2.5.4).

Range checked: first_game_date - 7 days (the guard) through the file's
filename date, which may be later than its latest game (H1 trailing dates).

  guard (core, blocks)   a counted, completed ESPN game in the 7 days before
                         the configured first game date, or a BigDataBall game
                         dated before it: the configured date is wrong
  schedule (pending)     espn_unavailable, missing_game, unexpected_game,
                         unresolved_game

Exceptions (config/schedule_exceptions.json) waive only missing_game,
unexpected_game and unresolved_game for one game (season + date + both
teams + type). They can't waive espn_unavailable or anything core.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from pipeline import espn
from pipeline.timeutil import date_range

GUARD_DAYS = 7
# Core blocks whose verdict comes from ESPN rather than from the files. They
# still block, but are never remembered as "known-bad input" (Path B): ESPN
# can be wrong for a while, so they're re-checked on every run (§1.6.2).
ESPN_DEPENDENT_BLOCKS = {"first_game_date_too_late"}


@dataclass
class CompletenessResult:
    blocks: list = field(default_factory=list)
    discrepancies: list = field(default_factory=list)  # unwaived schedule problems
    waived: list = field(default_factory=list)
    games_matched: int = 0

    @property
    def pending(self) -> bool:
        return bool(self.discrepancies)


def games_by_date(team: pd.DataFrame) -> dict:
    """{date: {frozenset({team_a, team_b}), ...}} from the typed team frame."""
    out: dict = {}
    if team.empty:
        return out
    for (_, day), teams in team.groupby(["game_id", team["date"].dt.date])["team"]:
        out.setdefault(day, set()).add(frozenset(teams))
    return out


def _entry(kind: str, day: date, teams=None, detail: str | None = None) -> dict:
    out = {"type": kind, "date": day.isoformat()}
    if teams:
        out["teams"] = sorted(teams)
    if detail:
        out["detail"] = detail
    return out


def _waiver(exceptions, season: str, kind: str, day: date, teams):
    for e in exceptions:
        if e.season == season and e.type == kind and e.date == day and e.teams == teams:
            return e
    return None


def _day_discrepancies(result: espn.DayResult, bdb: set) -> list:
    """(type, teams, detail) for one date in the verification range."""
    out = []
    if result.kind == espn.UNAVAILABLE:
        return [("espn_unavailable", None, result.detail)]
    open_teams = set()
    for ev in result.open_events:
        out.append(("unresolved_game", ev.teams if len(ev.teams) == 2 else None, ev.detail))
        if len(ev.teams) == 2:
            open_teams.add(ev.teams)
    for pair in sorted(result.finals - bdb, key=sorted):
        out.append(("missing_game", pair, None))
    for pair in sorted(bdb - result.finals - open_teams, key=sorted):
        out.append(("unexpected_game", pair, None))
    return out


def check(espn_day, team: pd.DataFrame, *, season: str, first_game_date: date, file_date: date,
          exceptions=()) -> CompletenessResult:
    """espn_day: date -> espn.DayResult (an EspnClient)."""
    res = CompletenessResult()
    bdb = games_by_date(team)

    early = sorted(d for d in bdb if d < first_game_date)
    for d in early:
        res.blocks.append({"check": "game_before_first_game_date", "date": d.isoformat()})
    for d in date_range(first_game_date - timedelta(days=GUARD_DAYS), first_game_date - timedelta(days=1)):
        day = espn_day(d)
        if day.finals:
            res.blocks.append({"check": "first_game_date_too_late", "date": d.isoformat(),
                               "teams": [sorted(p) for p in sorted(day.finals, key=sorted)]})
        elif day.kind == espn.UNAVAILABLE:
            res.discrepancies.append(_entry("espn_unavailable", d, detail=day.detail))
        elif day.kind == espn.UNRESOLVED:
            res.discrepancies += [_entry("unresolved_game", d, ev.teams or None, ev.detail) for ev in day.open_events]

    for d in date_range(first_game_date, file_date):
        day = espn_day(d)
        games = bdb.get(d, set())
        res.games_matched += len(day.finals & games)
        for kind, teams, detail in _day_discrepancies(day, games):
            waiver = _waiver(exceptions, season, kind, d, teams) if teams else None
            if waiver is not None:
                res.waived.append(_entry(kind, d, teams))
            else:
                res.discrepancies.append(_entry(kind, d, teams, detail))
    return res


def passable(day: espn.DayResult, season: str, exceptions=()) -> bool:
    """May the freshness advance move past this date? Only a resolved-empty
    date, or one whose only open events are waived unresolved games (e.g. a
    long suspension) and which has no finals awaiting load."""
    if day.kind == espn.RESOLVED_EMPTY:
        return True
    if day.kind != espn.UNRESOLVED or day.finals:
        return False
    return all(len(ev.teams) == 2 and _waiver(exceptions, season, "unresolved_game", day.day, ev.teams)
               for ev in day.open_events)


def advance(espn_day, verified_through: date, yesterday: date, *, season: str, exceptions=()) -> tuple:
    """(new verified_through, the first date that stopped it or None)."""
    vt = verified_through
    for d in date_range(verified_through + timedelta(days=1), yesterday):
        day = espn_day(d)
        if not passable(day, season, exceptions):
            return vt, day
        vt = d
    return vt, None


def initial_verified_through(first_game_date: date) -> date:
    return first_game_date - timedelta(days=1)

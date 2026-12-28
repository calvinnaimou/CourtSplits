from datetime import date, timedelta

import pandas as pd

from pipeline import completeness as c
from pipeline import espn
from pipeline.config import ScheduleException

SEASON = "2026-27"
FIRST = date(2026, 10, 20)
BOS_MIA = frozenset({"Boston", "Miami"})
DEN_UTA = frozenset({"Denver", "Utah"})


def day(d, kind=espn.RESOLVED_EMPTY, finals=(), open_teams=None):
    open_events = (espn.OpenEvent(frozenset(open_teams), "status STATUS_SUSPENDED"),) if open_teams else ()
    return espn.DayResult(d, kind, frozenset(finals), open_events)


class Espn:
    """date -> DayResult; anything not listed is resolved empty."""

    def __init__(self, days=None):
        self.days = {d.day: d for d in (days or [])}
        self.asked = []

    def __call__(self, d):
        self.asked.append(d)
        return self.days.get(d, day(d))


def team_frame(games):
    rows = []
    for i, (d, pair) in enumerate(games):
        for t in sorted(pair):
            rows.append({"game_id": 22600001 + i, "team": t, "date": pd.Timestamp(d)})
    return pd.DataFrame(rows, columns=["game_id", "team", "date"])


def exc(d, teams, kind):
    return ScheduleException(SEASON, d, frozenset(teams), kind, "checked", date(2026, 11, 1))


def check(espn_days, games, file_date, exceptions=()):
    return c.check(Espn(espn_days), team_frame(games), season=SEASON, first_game_date=FIRST,
                   file_date=file_date, exceptions=exceptions)


def test_all_matched():
    r = check([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA])], [(FIRST, BOS_MIA)], FIRST)
    assert not r.pending and not r.blocks and r.games_matched == 1


def test_missing_unexpected_unresolved():
    d2 = FIRST + timedelta(days=1)
    r = check([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA, DEN_UTA]),
               day(d2, espn.UNRESOLVED, [], open_teams=DEN_UTA)],
              [(FIRST, BOS_MIA), (d2, BOS_MIA)], d2)
    kinds = sorted((x["type"], x["date"]) for x in r.discrepancies)
    assert kinds == [("missing_game", "2026-10-20"), ("unexpected_game", "2026-10-21"), ("unresolved_game", "2026-10-21")]
    assert r.pending and not r.blocks


def test_unavailable_is_pending_and_never_waivable():
    r = check([day(FIRST, espn.UNAVAILABLE)], [], FIRST, exceptions=[exc(FIRST, BOS_MIA, "missing_game")])
    assert [x["type"] for x in r.discrepancies] == ["espn_unavailable"]


def test_waived_only_by_a_matching_exception():
    days = [day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA])]
    assert not check(days, [], FIRST, [exc(FIRST, BOS_MIA, "missing_game")]).pending
    for wrong in (exc(FIRST, BOS_MIA, "unexpected_game"), exc(FIRST, DEN_UTA, "missing_game"),
                  exc(FIRST + timedelta(days=1), BOS_MIA, "missing_game"),
                  ScheduleException("2025-26", FIRST, BOS_MIA, "missing_game", "x", FIRST)):
        assert check(days, [], FIRST, [wrong]).pending


def test_exceptions_cant_waive_core_guard():
    guard_day = FIRST - timedelta(days=3)
    r = check([day(guard_day, espn.RESOLVED_WITH_GAMES, [BOS_MIA])], [], FIRST,
              [exc(guard_day, BOS_MIA, "missing_game"), exc(guard_day, BOS_MIA, "unexpected_game")])
    assert [b["check"] for b in r.blocks] == ["first_game_date_too_late"]


def test_seven_day_guard_range():
    e = Espn()
    c.check(e, team_frame([]), season=SEASON, first_game_date=FIRST, file_date=FIRST)
    assert e.asked[0] == FIRST - timedelta(days=7) and e.asked[-1] == FIRST
    # A preseason game 8 days before isn't asked about at all; inside the window, preseason is excluded
    # by espn.classify_day (resolved empty), so only counted finals block.
    assert not check([day(FIRST - timedelta(days=1), espn.RESOLVED_EMPTY)], [], FIRST).blocks


def test_bigdataball_game_before_first_game_date_blocks():
    early = FIRST - timedelta(days=2)
    assert [b["check"] for b in check([], [(early, BOS_MIA)], FIRST).blocks] == ["game_before_first_game_date"]


def test_h1_trailing_dates_resolved_empty_pass():
    d2, d3 = FIRST + timedelta(days=1), FIRST + timedelta(days=2)
    r = check([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA])], [(FIRST, BOS_MIA)], d3)
    assert not r.pending
    vt, stop = c.advance(Espn([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA])]), d3, d3, season=SEASON)
    assert vt == d3 and stop is None


def test_h1_trailing_date_with_games_is_missing_game_pending():
    d2 = FIRST + timedelta(days=1)
    r = check([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA]), day(d2, espn.RESOLVED_WITH_GAMES, [DEN_UTA])],
              [(FIRST, BOS_MIA)], d2)
    assert r.pending and not r.blocks
    assert [(x["type"], x["date"]) for x in r.discrepancies] == [("missing_game", "2026-10-21")]


def test_h1_trailing_date_unavailable_is_pending():
    d2 = FIRST + timedelta(days=1)
    r = check([day(FIRST, espn.RESOLVED_WITH_GAMES, [BOS_MIA]), day(d2, espn.UNAVAILABLE)], [(FIRST, BOS_MIA)], d2)
    assert [x["type"] for x in r.discrepancies] == ["espn_unavailable"] and not r.blocks


def test_advance_passes_empty_days_and_stops_at_games_or_unresolved():
    start = date(2026, 12, 20)
    days = [day(date(2026, 12, 23), espn.RESOLVED_WITH_GAMES, [BOS_MIA])]
    vt, stop = c.advance(Espn(days), start, date(2026, 12, 27), season=SEASON)
    assert vt == date(2026, 12, 22) and stop.day == date(2026, 12, 23)
    vt, stop = c.advance(Espn([day(date(2026, 12, 21), espn.UNRESOLVED, open_teams=BOS_MIA)]), start,
                         date(2026, 12, 27), season=SEASON)
    assert vt == start and stop.kind == espn.UNRESOLVED
    vt, stop = c.advance(Espn([day(date(2026, 12, 21), espn.UNAVAILABLE)]), start, date(2026, 12, 27), season=SEASON)
    assert vt == start
    assert c.advance(Espn(), start, start, season=SEASON) == (start, None)


def test_advance_passes_a_waived_suspension_with_no_finals():
    d = date(2026, 12, 21)
    e = Espn([day(d, espn.UNRESOLVED, open_teams=BOS_MIA)])
    vt, _ = c.advance(e, date(2026, 12, 20), d, season=SEASON, exceptions=[exc(d, BOS_MIA, "unresolved_game")])
    assert vt == d


def test_c3_initial_verified_through():
    assert c.initial_verified_through(FIRST) == date(2026, 10, 19)

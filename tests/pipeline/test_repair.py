import pandas as pd

from pipeline.repair import repair

D1, D2 = pd.Timestamp("2026-11-07"), pd.Timestamp("2026-11-08")
TEAM = pd.DataFrame({
    "game_id": [1, 1, 2, 2], "team": ["Boston", "Miami", "Denver", "Utah"], "date": [D1, D1, D2, D2],
})
PLAYER = pd.DataFrame({"game_id": [1, 2], "player_id": [10, 20]})


def dnp(*rows):
    cols = ["date", "game_id", "team", "opponent", "player_id", "player_name", "status", "reason"]
    return pd.DataFrame([dict(zip(cols, r)) for r in rows], columns=cols)


def row(game=1, player=11, date=D1, team="Boston", opp="Miami", status="DNP", reason="COACH'S DECISION"):
    return (date, game, team, opp, player, f"Made Up {player}", status, reason)


def run(*rows, player=PLAYER):
    _, out, _, fixes, omissions = repair(player, dnp(*rows), TEAM)
    return out, fixes, omissions


def keys(df):
    return sorted(zip(df["game_id"], df["player_id"]))


def test_exact_duplicates_collapse_to_one():
    out, fixes, omissions = run(row(), row(), row())
    assert keys(out) == [(1, 11)]
    assert [f["rule"] for f in fixes] == ["exact_duplicate", "exact_duplicate"] and not omissions


def test_rule_1_keeps_the_copy_dated_like_the_game():
    out, fixes, _ = run(row(date=D2, opp="Denver"), row(date=D1))
    assert keys(out) == [(1, 11)] and out["date"].iloc[0] == D1 and out["opponent"].iloc[0] == "Miami"
    assert [f["rule"] for f in fixes] == ["rule_1_date"]


def test_omitted_when_zero_or_two_copies_match_or_reason_differs():
    for rows in ((row(date=D2), row(date=pd.Timestamp("2026-11-09"))),     # zero match
                 (row(date=D1, opp="Miami"), row(date=D1, opp="Denver")),  # two match
                 (row(date=D1), row(date=D2, reason="INJURY"))):            # reason differs
        out, fixes, omissions = run(*rows)
        assert out.empty and not fixes
        assert {o["rule"] for o in omissions} == {"ambiguous_duplicate"} and len(omissions) == 2


def test_rule_2_only_for_the_same_player_in_the_same_game():
    out, fixes, _ = run(row(game=1, player=10), row(game=2, player=10, date=D2, team="Denver", opp="Utah"))
    # Player 10 played game 1: that DNP entry goes. Game 2 has no stat row for him: kept.
    assert keys(out) == [(2, 10)]
    assert [(f["rule"], f["game_id"]) for f in fixes] == [("rule_2_played", 1)]


def test_unknown_game_or_team_not_in_game_omitted():
    out, _, omissions = run(row(game=99), row(game=1, player=12, team="Denver"))
    assert out.empty
    assert sorted(o["rule"] for o in omissions) == ["team_not_in_game", "unknown_game"]


def test_c5_dnp_without_stat_row_is_kept():
    out, fixes, omissions = run(row(game=1, player=11))
    assert keys(out) == [(1, 11)] and not fixes and not omissions


def test_c5_player_with_only_dnp_entries_all_season_keeps_them_all():
    out, *_ = run(row(game=1, player=77), row(game=2, player=77, date=D2, team="Denver", opp="Utah"),
                  player=PLAYER)
    assert keys(out) == [(1, 77), (2, 77)]


def test_c5_stat_line_in_one_game_keeps_dnp_in_another():
    out, *_ = run(row(game=2, player=10, date=D2, team="Denver", opp="Utah"))
    assert keys(out) == [(2, 10)]


def test_fixes_and_omissions_hold_identifiers_only():
    _, fixes, omissions = run(row(), row(), row(game=99), row(game=1, player=10))
    for entry in fixes + omissions:
        assert set(entry) == {"rule", "game_id", "player_id", "player_name", "team"}

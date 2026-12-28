import json
from datetime import date

import pytest

from pipeline.config import ConfigError, load_config, parse_exceptions, parse_game_id_changes, parse_live_config

TEAMS = {"Boston", "Miami", "Denver", "Utah"}
LIVE = {
    "active_season": "2026-27", "first_game_date": "2026-10-20",
    "file_patterns": {"player": r"^(\d{2})-(\d{2})-(\d{4})-nba-season-player-feed\.xlsx$",
                      "team": r"^(\d{2})-(\d{2})-(\d{4})-nba-season-team-feed\.xlsx$"},
}
EXC = {"season": "2026-27", "date": "2026-11-03", "teams": ["Boston", "Miami"], "type": "missing_game",
       "reason": "league site shows game postponed", "added": "2026-11-04"}
GID = {"season": "2026-27", "old_game_id": "22600010", "new_game_id": "22600099", "date": "2026-11-03",
       "teams": ["Boston", "Miami"], "reason": "BigDataBall support reply", "added": "2026-11-04"}


def b(obj):
    return json.dumps(obj).encode()


def test_repository_config_files_are_valid():
    cfg = load_config()
    assert cfg.live.active_season == "2026-27"
    assert cfg.live.first_game_date == date(2026, 10, 20)
    assert cfg.exceptions == () and cfg.game_id_changes == ()


def test_valid_files():
    live = parse_live_config(b(LIVE))
    assert live.file_patterns["player"].match("12-26-2026-nba-season-player-feed.xlsx")
    (e,) = parse_exceptions(b([EXC]), TEAMS)
    assert e.teams == frozenset({"Boston", "Miami"}) and e.date == date(2026, 11, 3)
    (g,) = parse_game_id_changes(b([GID]), TEAMS)
    assert (g.old_game_id, g.new_game_id) == (22600010, 22600099)


@pytest.mark.parametrize("live", [
    {**LIVE, "extra": 1},
    {k: v for k, v in LIVE.items() if k != "first_game_date"},
    {**LIVE, "active_season": "2026-28"},
    {**LIVE, "active_season": "26-27"},
    {**LIVE, "first_game_date": "2027-10-20"},
    {**LIVE, "first_game_date": "Oct 20"},
    {**LIVE, "file_patterns": {"player": "(", "team": LIVE["file_patterns"]["team"]}},
    {**LIVE, "file_patterns": {"player": "^x$", "team": LIVE["file_patterns"]["team"]}},
])
def test_invalid_live_config(live):
    with pytest.raises(ConfigError):
        parse_live_config(b(live))


def test_malformed_json():
    for parse in (lambda r: parse_live_config(r), lambda r: parse_exceptions(r, TEAMS),
                  lambda r: parse_game_id_changes(r, TEAMS)):
        with pytest.raises(ConfigError):
            parse(b"{not json")


@pytest.mark.parametrize("entry", [
    {**EXC, "note": "x"},
    {**EXC, "type": "missing_player"},
    {**EXC, "teams": ["Boston"]},
    {**EXC, "teams": ["Boston", "Boston"]},
    {**EXC, "teams": ["Boston", "Gotham"]},
    {**EXC, "season": "2026-2027"},
    {**EXC, "date": "11/03/2026"},
    {**EXC, "reason": " "},
])
def test_invalid_exceptions(entry):
    with pytest.raises(ConfigError):
        parse_exceptions(b([entry]), TEAMS)


def test_exceptions_must_be_a_list():
    with pytest.raises(ConfigError):
        parse_exceptions(b(EXC), TEAMS)


@pytest.mark.parametrize("entries", [
    [{**GID, "extra": True}],
    [{**GID, "new_game_id": GID["old_game_id"]}],
    [GID, {**GID, "new_game_id": "22600100"}],          # duplicate old_game_id
    [{**GID, "old_game_id": "22500010"}],                # not in the season
    [{**GID, "new_game_id": 22600099}],                  # not a string
    [{**GID, "season": "2025-26"}],                      # ids not in that season
    [{**GID, "teams": ["Boston", "Nowhere"]}],
])
def test_invalid_game_id_changes(entries):
    with pytest.raises(ConfigError):
        parse_game_id_changes(b(entries), TEAMS)

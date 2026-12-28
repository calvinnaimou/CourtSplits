"""The three hand-edited files under config/ (design doc §4.4).

  live_seasons.json        -- the active season, its official first game date
                              and the Drive file-name patterns
  schedule_exceptions.json -- waivers for single games where ESPN (the schedule
                              source) is independently confirmed wrong
  game_id_changes.json     -- audited renumberings of a game by BigDataBall

Anything malformed -- unknown fields, wrong types, unknown team names, an
entry that contradicts itself -- raises ConfigError. The orchestrator
records that as outcome "error" and loads nothing: a typo in an override
file must never quietly change what gets validated.
"""

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from engine.seasons import season_of

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
SEASON_RE = re.compile(r"^\d{4}-\d{2}$")
EXCEPTION_TYPES = {"missing_game", "unexpected_game", "unresolved_game"}
FILE_KINDS = ("player", "team")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class LiveConfig:
    active_season: str
    first_game_date: date
    file_patterns: dict  # kind -> compiled regex with groups (MM, DD, YYYY)


@dataclass(frozen=True)
class ScheduleException:
    season: str
    date: date
    teams: frozenset
    type: str
    reason: str
    added: date


@dataclass(frozen=True)
class GameIdChange:
    season: str
    old_game_id: int
    new_game_id: int
    date: date
    teams: frozenset
    reason: str
    added: date


@dataclass(frozen=True)
class Config:
    live: LiveConfig
    exceptions: tuple
    game_id_changes: tuple
    # Raw file bytes, for the run fingerprint (design doc §2.5.2).
    live_bytes: bytes
    exceptions_bytes: bytes
    game_id_changes_bytes: bytes


def _parse_json(raw: bytes, name: str):
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{name}: not valid JSON ({exc})") from None


def _exact_keys(obj, keys: set, where: str) -> None:
    if not isinstance(obj, dict):
        raise ConfigError(f"{where}: expected an object")
    if set(obj) != keys:
        missing, extra = keys - set(obj), set(obj) - keys
        raise ConfigError(f"{where}: missing fields {sorted(missing)}, unknown fields {sorted(extra)}")


def _date(value, where: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: {value!r} is not a YYYY-MM-DD date") from None


def _season(value, where: str) -> str:
    if not isinstance(value, str) or not SEASON_RE.match(value):
        raise ConfigError(f"{where}: season {value!r} is not like '2026-27'")
    start = int(value[:4])
    if value[5:] != f"{(start + 1) % 100:02d}":
        raise ConfigError(f"{where}: season {value!r} isn't two consecutive years")
    return value


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: must be a non-empty string")
    return value


def _teams(value, known_teams: set, where: str) -> frozenset:
    if not isinstance(value, list) or len(value) != 2 or len(set(value)) != 2:
        raise ConfigError(f"{where}: teams must be a list of two different team names")
    unknown = [t for t in value if t not in known_teams]
    if unknown:
        raise ConfigError(f"{where}: unknown team name(s) {unknown}; use the TEAMS-sheet short names")
    return frozenset(value)


def _game_id(value, season: str, where: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"\d{8}", value):
        raise ConfigError(f"{where}: game id {value!r} must be an 8-digit string")
    if season_of(value) != season:
        raise ConfigError(f"{where}: game id {value} isn't in season {season}")
    return int(value)


def parse_live_config(raw: bytes) -> LiveConfig:
    obj = _parse_json(raw, "live_seasons.json")
    _exact_keys(obj, {"active_season", "first_game_date", "file_patterns"}, "live_seasons.json")
    season = _season(obj["active_season"], "live_seasons.json")
    first = _date(obj["first_game_date"], "live_seasons.json first_game_date")
    if first.year != int(season[:4]):
        raise ConfigError(f"live_seasons.json: first_game_date {first} isn't in {season}'s starting year")
    patterns_obj = obj["file_patterns"]
    _exact_keys(patterns_obj, set(FILE_KINDS), "live_seasons.json file_patterns")
    patterns = {}
    for kind in FILE_KINDS:
        try:
            pattern = re.compile(_text(patterns_obj[kind], f"file_patterns.{kind}"))
        except re.error as exc:
            raise ConfigError(f"live_seasons.json file_patterns.{kind}: invalid regex ({exc})") from None
        if pattern.groups != 3:
            raise ConfigError(f"live_seasons.json file_patterns.{kind}: needs exactly 3 groups (MM, DD, YYYY)")
        patterns[kind] = pattern
    return LiveConfig(active_season=season, first_game_date=first, file_patterns=patterns)


def parse_exceptions(raw: bytes, known_teams: set) -> tuple:
    obj = _parse_json(raw, "schedule_exceptions.json")
    if not isinstance(obj, list):
        raise ConfigError("schedule_exceptions.json: expected a list")
    entries = []
    for i, e in enumerate(obj):
        where = f"schedule_exceptions.json entry {i}"
        _exact_keys(e, {"season", "date", "teams", "type", "reason", "added"}, where)
        if e["type"] not in EXCEPTION_TYPES:
            raise ConfigError(f"{where}: type {e['type']!r} must be one of {sorted(EXCEPTION_TYPES)}")
        entries.append(ScheduleException(
            season=_season(e["season"], where), date=_date(e["date"], where),
            teams=_teams(e["teams"], known_teams, where), type=e["type"],
            reason=_text(e["reason"], where + " reason"), added=_date(e["added"], where + " added"),
        ))
    return tuple(entries)


def parse_game_id_changes(raw: bytes, known_teams: set) -> tuple:
    obj = _parse_json(raw, "game_id_changes.json")
    if not isinstance(obj, list):
        raise ConfigError("game_id_changes.json: expected a list")
    entries, seen_old = [], set()
    for i, e in enumerate(obj):
        where = f"game_id_changes.json entry {i}"
        _exact_keys(e, {"season", "old_game_id", "new_game_id", "date", "teams", "reason", "added"}, where)
        season = _season(e["season"], where)
        old = _game_id(e["old_game_id"], season, where + " old_game_id")
        new = _game_id(e["new_game_id"], season, where + " new_game_id")
        if old == new:
            raise ConfigError(f"{where}: old and new game id are the same")
        if old in seen_old:
            raise ConfigError(f"{where}: old_game_id {old} appears in more than one entry")
        seen_old.add(old)
        entries.append(GameIdChange(
            season=season, old_game_id=old, new_game_id=new, date=_date(e["date"], where),
            teams=_teams(e["teams"], known_teams, where), reason=_text(e["reason"], where + " reason"),
            added=_date(e["added"], where + " added"),
        ))
    return tuple(entries)


def known_team_names() -> set:
    from engine.data import teams

    return set(teams()["short_name"])


def load_config(config_dir: Path = CONFIG_DIR, known_teams: set | None = None) -> Config:
    known = known_teams if known_teams is not None else known_team_names()
    try:
        live_bytes = (config_dir / "live_seasons.json").read_bytes()
        exc_bytes = (config_dir / "schedule_exceptions.json").read_bytes()
        gid_bytes = (config_dir / "game_id_changes.json").read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read config file: {exc}") from None
    return Config(
        live=parse_live_config(live_bytes),
        exceptions=parse_exceptions(exc_bytes, known),
        game_id_changes=parse_game_id_changes(gid_bytes, known),
        live_bytes=live_bytes, exceptions_bytes=exc_bytes, game_id_changes_bytes=gid_bytes,
    )


def feed_date(name: str, pattern) -> date | None:
    """The date in a BigDataBall file name (MM-DD-YYYY), or None if the name
    doesn't match the pattern (or isn't a real date)."""
    m = pattern.match(name)
    if not m:
        return None
    month, day, year = (int(g) for g in m.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None

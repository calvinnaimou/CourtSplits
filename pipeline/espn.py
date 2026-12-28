"""ESPN's public scoreboard: the independent record of which games were
played (design doc §2.5.4, counting rule in §4.13).

One request per date. Each date is classified as:
  unavailable          -- HTTP error, timeout, or JSON not in the expected shape
  resolved_with_games  -- every counted event is final (or postponed/canceled),
                          and at least one is final
  resolved_empty       -- no counted events, or only postponed/canceled ones
  unresolved           -- a counted event in any other state, an event type
                          never seen before, or a team we can't map

Fail closed: only allowlisted values count as final/not-expected, and only
observed (season type, competition type) pairs count as real games.
status.type.state is never used -- a postponed game also has state "post".
Games belong to the date they were requested under, never a date worked
out from their start time.
"""

import gzip
import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date

from pipeline.espn_teams import ESPN_TEAM_IDS

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}"
USER_AGENT = "courtsplits-pipeline/1.0"  # generic client name, never personal details
TIMEOUT_SECONDS = 10
MAX_ATTEMPTS = 3
MIN_INTERVAL_SECONDS = 0.3

# Counting rule (design doc §4.13, approved 2026-12-28).
COUNTED_TYPES = {("2", "STD"), ("2", "CC"), ("3", "RD16"), ("3", "QTR"), ("3", "SEMI"), ("3", "FINAL"), ("5", "STD")}
FINAL_STATUS = "STATUS_FINAL"
NOT_EXPECTED_STATUSES = {"STATUS_POSTPONED", "STATUS_CANCELED"}

UNAVAILABLE = "unavailable"
RESOLVED_WITH_GAMES = "resolved_with_games"
RESOLVED_EMPTY = "resolved_empty"
UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class OpenEvent:
    """A counted event that isn't settled, or can't be classified."""

    teams: frozenset  # BigDataBall short names; may be empty if unmappable
    detail: str


@dataclass(frozen=True)
class DayResult:
    day: date
    kind: str
    finals: frozenset = frozenset()  # frozensets of two BigDataBall team names
    open_events: tuple = ()
    detail: str = ""
    extra: dict = field(default_factory=dict)


def _event_kind(event: dict) -> str:
    """"excluded", "counted" or "unknown" from (season.type, competition type)."""
    season_type = str((event.get("season") or {}).get("type"))
    comp_type = ((event.get("competitions") or [{}])[0].get("type") or {}).get("abbreviation")
    if season_type == "1" or comp_type == "ALLSTAR":
        return "excluded"
    return "counted" if (season_type, comp_type) in COUNTED_TYPES else "unknown"


def _label(event: dict) -> str:
    return str(event.get("shortName") or event.get("name") or event.get("id") or "?")


def classify_day(day: date, payload) -> DayResult:
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        return DayResult(day, UNAVAILABLE, detail="response missing or not in the expected shape")
    finals, open_events = set(), []
    for event in payload["events"]:
        if not isinstance(event, dict):
            return DayResult(day, UNAVAILABLE, detail="event not in the expected shape")
        kind = _event_kind(event)
        if kind == "excluded":
            continue
        try:
            competitors = event["competitions"][0]["competitors"]
            status = event["status"]["type"]
            ids = [str(c["team"]["id"]) for c in competitors]
        except (KeyError, IndexError, TypeError):
            open_events.append(OpenEvent(frozenset(), f"{_label(event)}: malformed event"))
            continue
        names = [ESPN_TEAM_IDS.get(i) for i in ids]
        teams = frozenset(n for n in names if n)
        if kind == "unknown":
            season_type = (event.get("season") or {}).get("type")
            comp = (event["competitions"][0].get("type") or {}).get("abbreviation")
            open_events.append(OpenEvent(teams, f"{_label(event)}: unknown event type ({season_type}, {comp})"))
            continue
        if len(ids) != 2 or None in names or len(teams) != 2:
            open_events.append(OpenEvent(teams, f"{_label(event)}: team id(s) {ids} not in the 30-team map"))
            continue
        name = status.get("name")
        if name == FINAL_STATUS and status.get("completed") is True:
            finals.add(teams)
        elif name in NOT_EXPECTED_STATUSES:
            continue
        else:
            open_events.append(OpenEvent(teams, f"{_label(event)}: status {name}"))
    if open_events:
        return DayResult(day, UNRESOLVED, frozenset(finals), tuple(open_events))
    return DayResult(day, RESOLVED_WITH_GAMES if finals else RESOLVED_EMPTY, frozenset(finals))


def fetch_day(day: date, opener=urllib.request.urlopen, sleep=time.sleep) -> dict | None:
    """The scoreboard JSON for one date, or None after MAX_ATTEMPTS failures."""
    request = urllib.request.Request(
        SCOREBOARD_URL.format(day.strftime("%Y%m%d")),
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", "Accept": "application/json"},
    )
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with opener(request, timeout=TIMEOUT_SECONDS) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body)
        # HTTPException: a truncated body (IncompleteRead), a bad status line...
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
            if attempt < MAX_ATTEMPTS:
                sleep(2 ** (attempt - 1))
    return None


class EspnClient:
    """Fetches and classifies dates, at most one request per date per run
    (completeness and the freshness advance ask about the same dates), at
    least MIN_INTERVAL_SECONDS apart."""

    def __init__(self, fetch=fetch_day, sleep=time.sleep, monotonic=time.monotonic):
        self._fetch, self._sleep, self._monotonic = fetch, sleep, monotonic
        self._cache: dict = {}
        self._last = None
        self.requests = 0

    def day(self, day: date) -> DayResult:
        if day not in self._cache:
            if self._last is not None:
                wait = MIN_INTERVAL_SECONDS - (self._monotonic() - self._last)
                if wait > 0:
                    self._sleep(wait)
            self._last = self._monotonic()
            self.requests += 1
            self._cache[day] = classify_day(day, self._fetch(day))
        return self._cache[day]

    __call__ = day

import json
import urllib.error
from datetime import date

from pipeline import espn

DAY = date(2026, 11, 3)


def event(home="2", away="14", status="STATUS_FINAL", completed=True, season_type=2, comp="STD", name="MIA @ BOS"):
    return {
        "id": "1", "shortName": name, "season": {"type": season_type},
        "status": {"type": {"name": status, "completed": completed, "state": "post"}},
        "competitions": [{"type": {"abbreviation": comp},
                          "competitors": [{"team": {"id": home}}, {"team": {"id": away}}]}],
    }


def classify(*events):
    return espn.classify_day(DAY, {"events": list(events)})


def test_all_final_is_resolved_with_games():
    r = classify(event(), event("7", "26", name="UTA @ DEN"))
    assert r.kind == espn.RESOLVED_WITH_GAMES
    assert r.finals == {frozenset({"Boston", "Miami"}), frozenset({"Denver", "Utah"})}


def test_empty_day():
    assert classify().kind == espn.RESOLVED_EMPTY


def test_only_postponed_or_canceled_is_empty():
    r = classify(event(status="STATUS_POSTPONED", completed=False), event("7", "26", status="STATUS_CANCELED"))
    assert r.kind == espn.RESOLVED_EMPTY and not r.finals


def test_postponed_state_post_is_not_final():
    # A postponed game also has state "post"; only status.type.name counts.
    r = classify(event(status="STATUS_POSTPONED", completed=False))
    assert not r.finals


def test_final_without_completed_true_is_unresolved():
    assert classify(event(completed=False)).kind == espn.UNRESOLVED


def test_suspended_or_unknown_status_is_unresolved():
    for status in ("STATUS_SUSPENDED", "STATUS_SCHEDULED", "STATUS_IN_PROGRESS", "STATUS_SOMETHING_NEW"):
        r = classify(event(), event("7", "26", status=status, completed=False))
        assert r.kind == espn.UNRESOLVED, status
        assert r.finals == {frozenset({"Boston", "Miami"})}
        assert r.open_events[0].teams == frozenset({"Denver", "Utah"})


def test_malformed_payloads_are_unavailable():
    for payload in (None, [], {"no_events": 1}, {"events": "x"}, {"events": [1]}):
        assert espn.classify_day(DAY, payload).kind == espn.UNAVAILABLE


def test_malformed_counted_event_is_unresolved():
    broken = event()
    del broken["competitions"][0]["competitors"]
    assert classify(broken).kind == espn.UNRESOLVED


def test_all_star_and_preseason_are_excluded():
    all_star = event("31", "32", season_type=2, comp="ALLSTAR", name="Stars")
    preseason = event("2", "14", season_type=1, comp="STD")
    assert classify(all_star, preseason).kind == espn.RESOLVED_EMPTY


def test_counted_pairs():
    for season_type, comp in espn.COUNTED_TYPES:
        assert classify(event(season_type=season_type, comp=comp)).kind == espn.RESOLVED_WITH_GAMES


def test_unknown_event_type_is_unresolved():
    assert classify(event(season_type=4, comp="STD")).kind == espn.UNRESOLVED
    assert classify(event(season_type=2, comp="NEWTYPE")).kind == espn.UNRESOLVED


def test_unmapped_team_in_counted_event_is_unresolved_but_ignored_in_excluded():
    assert classify(event(home="999")).kind == espn.UNRESOLVED
    assert classify(event(home="999", season_type=1)).kind == espn.RESOLVED_EMPTY


class _Response:
    def __init__(self, body, headers=None):
        self._body, self.headers = body, headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_day_http_failure_returns_none_after_retries():
    calls, sleeps = [], []

    def opener(req, timeout):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, None)

    assert espn.fetch_day(DAY, opener=opener, sleep=sleeps.append) is None
    assert len(calls) == espn.MAX_ATTEMPTS and sleeps == [1, 2]
    assert calls[0].endswith("dates=20261103")
    assert espn.classify_day(DAY, None).kind == espn.UNAVAILABLE


def test_fetch_day_gzip_and_user_agent():
    import gzip

    seen = {}

    def opener(req, timeout):
        seen["ua"] = req.get_header("User-agent")
        return _Response(gzip.compress(json.dumps({"events": []}).encode()), {"Content-Encoding": "gzip"})

    assert espn.fetch_day(DAY, opener=opener) == {"events": []}
    assert seen["ua"] == espn.USER_AGENT


def test_client_caches_and_paces():
    fetched, sleeps, clock = [], [], iter([0.0, 0.1, 0.1])
    client = espn.EspnClient(fetch=lambda d: fetched.append(d) or {"events": []},
                             sleep=sleeps.append, monotonic=lambda: next(clock))
    client(DAY)
    client(DAY)
    client(date(2026, 11, 4))
    assert fetched == [DAY, date(2026, 11, 4)] and client.requests == 2
    assert len(sleeps) == 1 and abs(sleeps[0] - 0.2) < 1e-9


# --- Truncated responses (independent review, finding 4) ---------------------

class _Truncated:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    headers = {}

    def read(self):
        import http.client
        raise http.client.IncompleteRead(b"partial")


def test_truncated_body_is_retried_then_succeeds():
    attempts, sleeps = [], []

    def opener(req, timeout):
        attempts.append(1)
        return _Truncated() if len(attempts) < 3 else _Response(json.dumps({"events": []}).encode(), {})

    assert espn.fetch_day(DAY, opener=opener, sleep=sleeps.append) == {"events": []}
    assert len(attempts) == 3 and sleeps == [1, 2]


def test_truncated_body_every_time_is_unavailable_not_an_exception():
    import http.client

    def bad_status(req, timeout):
        raise http.client.BadStatusLine("garbage")

    for opener in (lambda req, timeout: _Truncated(), bad_status):
        attempts = []
        wrapped = lambda req, timeout, o=opener: attempts.append(1) or o(req, timeout)  # noqa: E731
        client = espn.EspnClient(fetch=lambda d: espn.fetch_day(d, opener=wrapped, sleep=lambda s: None),
                                 sleep=lambda s: None)
        assert client(DAY).kind == espn.UNAVAILABLE
        assert len(attempts) == espn.MAX_ATTEMPTS


def test_truncated_espn_response_makes_the_run_pending_not_error():
    from pipeline import orchestrator
    from test_orchestrator import fp_for, make
    from fakes import FakeStore

    client = espn.EspnClient(fetch=lambda d: espn.fetch_day(d, opener=lambda req, timeout: _Truncated(),
                                                            sleep=lambda s: None), sleep=lambda s: None)
    deps, store, pings, _ = make(FakeStore(loaded_fingerprint=fp_for()), espn_day=client)
    rec = orchestrator.run(deps)
    assert rec.path == "A" and rec.outcome == "pending" and "unavailable" in rec.message and pings == []

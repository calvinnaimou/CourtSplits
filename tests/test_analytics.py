from engine.analytics import _visitor_hash, log_query


def test_visitor_hash_is_deterministic():
    assert _visitor_hash("1.2.3.4") == _visitor_hash("1.2.3.4")


def test_visitor_hash_differs_by_ip():
    assert _visitor_hash("1.2.3.4") != _visitor_hash("5.6.7.8")


def test_visitor_hash_differs_by_salt(monkeypatch):
    monkeypatch.delenv("VISITOR_HASH_SALT", raising=False)
    unsalted = _visitor_hash("1.2.3.4")
    monkeypatch.setenv("VISITOR_HASH_SALT", "some-secret")
    salted = _visitor_hash("1.2.3.4")
    assert unsalted != salted


def test_log_query_is_a_noop_without_database_url(monkeypatch, api_client):
    # The session-wide _no_live_db fixture already unsets DATABASE_URL, so
    # this just confirms hitting a logged endpoint doesn't error without it.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    res = api_client.post(
        "/players/query",
        json={"conditions": [{"metric": "pts", "threshold": 10, "direction": "over"}]},
    )
    assert res.status_code == 200


def test_log_query_swallows_connection_failures(monkeypatch, api_client):
    # Points at a real-looking but unreachable database -- log_query should
    # catch the failure itself, never bubble up into the API response.
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:1/does_not_exist")
    res = api_client.post(
        "/players/query",
        json={"conditions": [{"metric": "pts", "threshold": 10, "direction": "over"}]},
    )
    assert res.status_code == 200


# --- the ANALYTICS_ENABLED gate (design doc §1.6.9, §4.3.5) ---------------------

class _RecordingConnect:
    """Stands in for psycopg.connect and records whether it was called."""

    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        outer = self

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                outer.calls.append(sql)

        return _Conn()


def _request():
    from starlette.requests import Request

    return Request({"type": "http", "headers": [], "client": ("1.2.3.4", 1)})


def test_log_query_noop_with_database_url_but_analytics_not_enabled(monkeypatch):
    import psycopg

    fake = _RecordingConnect()
    monkeypatch.setattr(psycopg, "connect", fake)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/db")
    monkeypatch.delenv("ANALYTICS_ENABLED", raising=False)
    log_query(_request(), "players/query")
    for not_quite in ("1", "True", "yes", "TRUE"):
        monkeypatch.setenv("ANALYTICS_ENABLED", not_quite)
        log_query(_request(), "players/query")
    assert fake.calls == []


def test_log_query_noop_with_analytics_enabled_but_no_database(monkeypatch):
    import psycopg

    fake = _RecordingConnect()
    monkeypatch.setattr(psycopg, "connect", fake)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ANALYTICS_ENABLED", "true")
    log_query(_request(), "players/query")
    assert fake.calls == []


def test_log_query_writes_only_when_both_are_set(monkeypatch):
    import psycopg

    fake = _RecordingConnect()
    monkeypatch.setattr(psycopg, "connect", fake)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/db")
    monkeypatch.setenv("ANALYTICS_ENABLED", "true")
    log_query(_request(), "players/query")
    assert any("INSERT INTO request_log" in str(c) for c in fake.calls)


def test_log_query_swallows_failures_when_enabled(monkeypatch):
    import psycopg

    def boom(*args, **kwargs):
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(psycopg, "connect", boom)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/db")
    monkeypatch.setenv("ANALYTICS_ENABLED", "true")
    log_query(_request(), "players/query")  # must not raise

"""An in-memory stand-in for pipeline.state.PgStore with the same
compare-and-set and forward-only semantics, for orchestrator and manual-load
tests. tests/test_live_db.py checks the real store against Postgres."""

from datetime import date

from pipeline.loader import LoadResult
from pipeline.state import RunStart, StateError


class FakeStore:
    def __init__(self, **start):
        self.version = start.pop("version", 3)
        self.state = {"loaded_fingerprint": None, "loaded_content_hash": None, "loaded_through": None,
                      "verified_through": date(2026, 12, 26), "player_file": None, "last_outcome": None,
                      "last_outcome_fingerprint": None, "last_message": "old message",
                      "last_outcome_started_at": None, **start}
        self.runs, self.calls, self.fail = [], [], set()
        self.load_result = None
        self.before_write = None  # hook: simulate another writer

    def _call(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise StateError("down")

    def ensure_season(self, season, initial):
        self._call("ensure_season")

    def read_run_start(self, season):
        self._call("read_run_start")
        s = self.state
        return RunStart(self.version, s["loaded_fingerprint"], s["loaded_content_hash"], s["loaded_through"],
                        s["verified_through"], s["player_file"], s["last_outcome"], s["last_outcome_fingerprint"],
                        frozenset())

    def read_freshness(self, season):
        self._call("read_freshness")
        return self.state["verified_through"], self.version

    def record_fingerprint_no_load(self, season, run_start_version, fp, pf, tf):
        self._call("record_fingerprint_no_load")
        if self.before_write:
            self.before_write()
        if run_start_version != self.version:
            return False
        self.state.update(loaded_fingerprint=fp, player_file=pf)
        return True

    def load(self, **kw):
        self._call("load")
        if self.before_write:
            self.before_write()
        if self.load_result:
            return self.load_result
        if kw["run_start_version"] != self.version:
            return LoadResult("superseded", reason="dataset_version changed")
        self.version += 1
        self.state.update(loaded_fingerprint=kw["fingerprint"], loaded_content_hash=kw["content_hash"],
                          player_file=kw["player_file"],
                          verified_through=max(self.state["verified_through"], kw["verified_through"]))
        self.loaded = kw
        return LoadResult("loaded", self.version)

    def advance_freshness(self, season, new, version):
        self._call("advance_freshness")
        if version != self.version:
            return False
        self.state["verified_through"] = max(self.state["verified_through"], new)
        return True

    def record_outcome(self, season, started, outcome, message, fp, keep_message=False):
        self._call("record_outcome")
        stored = self.state["last_outcome_started_at"]
        if stored is not None and stored > started:
            return False
        self.state.update(last_outcome=outcome, last_outcome_fingerprint=fp, last_outcome_started_at=started,
                          **({} if keep_message else {"last_message": message}))
        return True

    def append_run(self, row):
        self._call("append_run")
        self.runs.append(row)

    @property
    def data_writes(self):
        return [c for c in self.calls if c in ("load", "record_fingerprint_no_load", "advance_freshness",
                                                 "ensure_season")]

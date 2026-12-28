"""orchestrator.run(): every path of the §2.5.2 flowchart with fakes for
Drive, ESPN, GitHub, the state store and Healthchecks.io."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from pipeline import checks, drive, espn, orchestrator
from pipeline.config import Config, ConfigError, parse_live_config
from pipeline.fingerprint import fingerprint
from pipeline.loader import LoadResult
from pipeline.revision import RevisionError
from fakes import FakeStore

SHA = "a" * 40
NOW = datetime(2026, 12, 28, 15, 30, tzinfo=timezone.utc)  # 10:30 ET
YESTERDAY = date(2026, 12, 27)
LIVE_BYTES = (b'{"active_season": "2026-27", "first_game_date": "2026-10-20", "file_patterns": {'
              b'"player": "^(\\\\d{2})-(\\\\d{2})-(\\\\d{4})-nba-season-player-feed\\\\.xlsx$",'
              b'"team": "^(\\\\d{2})-(\\\\d{2})-(\\\\d{4})-nba-season-team-feed\\\\.xlsx$"}}')


def config(first_game=None):
    raw = LIVE_BYTES if first_game is None else LIVE_BYTES.replace(b"2026-10-20", first_game.encode())
    return Config(parse_live_config(raw), (), (), raw, b"[]", b"[]")


def dfile(kind, day="12-27", md5="1" * 32):
    return drive.DriveFile(f"id-{kind}", f"{day}-2026-nba-season-{kind}-feed.xlsx", None, md5,
                           datetime(2026, 12, 28, 10, tzinfo=timezone.utc), 10)


class FakeDrive:
    def __init__(self, listings=None, fail=None):
        self.listings = listings if listings is not None else {"player": [dfile("player")], "team": [dfile("team")]}
        self.fail = fail
        self.downloads = []

    def list(self, kind):
        if self.fail == "list":
            raise drive.DriveError("unreachable")
        return self.listings[kind]

    def download(self, f, dest):
        if self.fail == "download":
            raise drive.DriveError("MD5 mismatch")
        self.downloads.append(f.name)
        return Path(dest) / f.name


def report(status=checks.PASS, content="hash-new"):
    r = checks.Report(status=status)
    if status == checks.PASS:
        r.frames, r.content_hash, r.latest_game_date = {"team_boxscore": None}, content, YESTERDAY
    elif status == checks.BLOCKED:
        r.blocks = [{"check": "team_points_vs_players", "game_id": 22600001, "team": "Boston", "values": {"x": 1}}]
    else:
        r.discrepancies = [{"type": "missing_game", "date": "2026-12-27", "teams": ["Boston", "Miami"]}]
    return r


def empty_espn(d):
    return espn.DayResult(d, espn.RESOLVED_EMPTY)


def make(store=None, drv=None, head=SHA, checks_report=None, cfg=None, espn_day=empty_espn, now=NOW):
    store = store or FakeStore()
    pings, check_calls = [], []
    heads = iter(head) if isinstance(head, list) else None

    def head_of_main():
        value = next(heads) if heads else head
        if isinstance(value, Exception):
            raise value
        return value

    def run_checks(*args, **kw):
        check_calls.append(kw)
        if isinstance(checks_report, Exception):
            raise checks_report
        return checks_report or report()

    def load_config():
        if isinstance(cfg, Exception):
            raise cfg
        return cfg or config()

    deps = orchestrator.Deps(
        git_sha=SHA, run_id="1", head_of_main=head_of_main, store=store, drive=drv or FakeDrive(),
        espn_day=espn_day, ping=lambda: pings.append(1) or True, load_config=load_config,
        run_checks=run_checks, clock=lambda: now,
    )
    return deps, store, pings, check_calls


def fp_for(cfg=None, md5="1" * 32):
    cfg = cfg or config()
    return fingerprint(md5, md5, cfg.exceptions_bytes, cfg.game_id_changes_bytes, cfg.live_bytes, SHA)


# --- Paths -------------------------------------------------------------------

def test_path_a_no_input_change():
    deps, store, pings, check_calls = make(FakeStore(loaded_fingerprint=fp_for()))
    rec = orchestrator.run(deps)
    assert rec.path == "A" and rec.outcome == "current"
    assert check_calls == [] and "load" not in store.calls
    assert store.state["verified_through"] == YESTERDAY  # advanced over the empty 12-27
    assert pings == [1] and store.runs[-1]["outcome"] == "current"


def test_path_b_known_bad_input_keeps_message_and_doesnt_ping():
    store = FakeStore(last_outcome="blocked_data", last_outcome_fingerprint=fp_for(), last_message="blocked: x")
    deps, store, pings, check_calls = make(store)
    rec = orchestrator.run(deps)
    assert rec.path == "B" and rec.outcome == "blocked_data" and rec.outcome_written
    assert check_calls == [] and store.state["last_message"] == "blocked: x"
    assert pings == [] and store.calls[-1] == "append_run"


def test_path_c_blocked_records_blocked_data_without_load():
    deps, store, pings, _ = make(checks_report=report(checks.BLOCKED))
    rec = orchestrator.run(deps)
    assert rec.outcome == "blocked_data" and "load" not in store.calls and pings == []
    assert store.state["last_outcome"] == "blocked_data"
    assert "22600001" in store.state["last_message"]
    # Identifiers only in refresh_runs: the measured values are stripped.
    assert store.runs[-1]["discrepancies"]["core"] == [{"check": "team_points_vs_players", "game_id": 22600001,
                                                        "team": "Boston"}]


def test_path_c_schedule_problem_is_pending():
    deps, store, pings, _ = make(checks_report=report(checks.PENDING))
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "load" not in store.calls and pings == []
    assert store.runs[-1]["discrepancies"]["schedule"][0]["type"] == "missing_game"


def test_path_d0_same_content_no_load():
    deps, store, pings, _ = make(FakeStore(loaded_content_hash="hash-same"), checks_report=report(content="hash-same"))
    rec = orchestrator.run(deps)
    assert rec.path == "D0" and "load" not in store.calls
    assert store.state["loaded_fingerprint"] == fp_for() and store.version == 3
    assert rec.outcome == "current" and pings == [1]


def test_path_d_loads_and_advances():
    deps, store, pings, check_calls = make(FakeStore(loaded_content_hash="hash-old"))
    rec = orchestrator.run(deps)
    assert rec.path == "D" and rec.load_version == 4 and store.version == 4
    assert store.loaded["verified_through"] == YESTERDAY and store.loaded["file_date"] == YESTERDAY
    assert store.loaded["player_file"]["file_date"] == "2026-12-27"
    assert rec.outcome == "current" and pings == [1]
    assert check_calls[0]["file_date"] == YESTERDAY


def test_awaiting_data_is_pending():
    # Loaded through 12-26; ESPN shows games on 12-27 that aren't loaded yet (old file still newest).
    store = FakeStore(loaded_fingerprint=fp_for(), verified_through=date(2026, 12, 26))
    games = lambda d: espn.DayResult(d, espn.RESOLVED_WITH_GAMES, frozenset({frozenset({"Boston", "Miami"})}))
    deps, store, pings, _ = make(store, espn_day=games)
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "awaiting data" in rec.message and pings == []


# --- Ping only after writing current -----------------------------------------

def test_no_ping_when_outcome_write_is_skipped_by_a_newer_run():
    store = FakeStore(loaded_fingerprint=fp_for(), last_outcome_started_at=NOW + timedelta(minutes=5))
    deps, store, pings, _ = make(store)
    rec = orchestrator.run(deps)
    assert rec.outcome == "current" and not rec.outcome_written and pings == []


def test_no_ping_when_outcome_write_fails():
    store = FakeStore(loaded_fingerprint=fp_for())
    store.fail.add("record_outcome")
    deps, store, pings, _ = make(store)
    rec = orchestrator.run(deps)
    assert pings == [] and store.runs  # refresh_runs row still appended


# --- Errors ------------------------------------------------------------------

def test_unexpected_exception_becomes_error_and_still_records():
    deps, store, pings, _ = make(checks_report=ZeroDivisionError("value 37 leaked?"))
    rec = orchestrator.run(deps)
    assert rec.outcome == "error" and store.state["last_outcome"] == "error"
    assert "37" not in rec.message and rec.notes  # location only, never the exception text
    assert pings == [] and store.runs[-1]["outcome"] == "error"


def test_invalid_config_is_error_with_no_load():
    deps, store, pings, _ = make(cfg=ConfigError("bad"))
    rec = orchestrator.run(deps)
    assert rec.outcome == "error" and store.data_writes == [] and store.runs


def test_main_exits_zero(monkeypatch):
    monkeypatch.setattr(orchestrator, "run", lambda deps: orchestrator.RunRecord("1", NOW, SHA, outcome="error"))
    for key in ("GITHUB_STEP_SUMMARY", "HEALTHCHECKS_PING_URL"):
        monkeypatch.delenv(key, raising=False)
    assert orchestrator.main() == 0


# --- H2: head of main --------------------------------------------------------

def test_h2_stale_commit_at_start_writes_nothing_but_the_run_row():
    deps, store, pings, _ = make(head="b" * 40)
    rec = orchestrator.run(deps)
    assert rec.outcome == "stale_revision"
    assert store.calls == ["append_run"] and pings == []


def test_h2_head_moves_before_load():
    deps, store, pings, check_calls = make(FakeStore(loaded_content_hash="old"), head=[SHA, "b" * 40])
    rec = orchestrator.run(deps)
    assert rec.outcome == "stale_revision" and check_calls
    assert "load" not in store.calls and "record_outcome" not in store.calls and pings == []


def test_h2_github_unreachable_is_pending_with_no_data_writes():
    deps, store, pings, _ = make(head=RevisionError("down"))
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and store.data_writes == [] and pings == []


def test_h2_github_unreachable_before_load_is_pending():
    deps, store, pings, _ = make(FakeStore(loaded_content_hash="old"), head=[SHA, RevisionError("down")])
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "load" not in store.calls


# --- L1: before the first game date ------------------------------------------

@pytest.mark.parametrize("listings", [{"player": None, "team": None}, {"player": [], "team": []}])
def test_l1_before_first_game_nothing_expected(listings):
    deps, store, pings, _ = make(drv=FakeDrive(listings), now=datetime(2026, 10, 19, 15, tzinfo=timezone.utc))
    rec = orchestrator.run(deps)
    assert rec.outcome == "current" and rec.message == "nothing expected yet" and pings == [1]


@pytest.mark.parametrize("first_game", ["2026-12-28", "2026-12-01"])
def test_l1_on_or_after_first_game_missing_files_is_pending(first_game):
    deps, store, pings, _ = make(drv=FakeDrive({"player": [], "team": []}), cfg=config(first_game=first_game))
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and pings == []


# --- Infrastructure pending --------------------------------------------------

def test_strict_selection_refusal_is_pending():
    drv = FakeDrive({"player": [dfile("player", "12-27")], "team": [dfile("team", "12-26")]})
    deps, store, pings, check_calls = make(drv=drv)
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "dates_differ" in rec.message and check_calls == []


@pytest.mark.parametrize("fail", ["list", "download"])
def test_drive_failures_are_pending(fail):
    deps, store, pings, _ = make(drv=FakeDrive(fail=fail))
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "load" not in store.calls


def test_database_unreachable_is_pending():
    store = FakeStore()
    store.fail.update({"ensure_season", "record_outcome", "append_run"})
    deps, store, pings, _ = make(store)
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and pings == []


# --- M3 with a fake state store ----------------------------------------------

def test_m3_loader_superseded_writes_only_the_run_row():
    store = FakeStore(loaded_content_hash="old")
    store.load_result = LoadResult("superseded", reason="dataset_version changed")
    deps, store, pings, _ = make(store)
    rec = orchestrator.run(deps)
    assert rec.outcome == "superseded" and pings == []
    assert "record_outcome" not in store.calls and "advance_freshness" not in store.calls
    assert store.runs[-1]["outcome"] == "superseded"


def test_m3_d0_superseded_when_version_changes():
    store = FakeStore(loaded_content_hash="same")

    def other_writer():
        store.version += 1
    store.before_write = other_writer
    deps, store, pings, _ = make(store, checks_report=report(content="same"))
    rec = orchestrator.run(deps)
    assert rec.outcome == "superseded" and "record_outcome" not in store.calls and pings == []


def test_summary_first_line_is_the_outcome():
    deps, store, pings, _ = make(checks_report=report(checks.BLOCKED))
    text = orchestrator.summary_text(orchestrator.run(deps))
    assert text.splitlines()[0] == "Outcome: blocked_data"
    assert "values" not in text and "'x': 1" not in text


# --- ESPN-dependent blocks are re-checked (independent review, finding 5) -----

def guard_report():
    r = checks.Report(status=checks.BLOCKED)
    r.blocks = [{"check": "first_game_date_too_late", "date": "2026-10-19", "teams": [["Boston", "Miami"]]}]
    return r


def test_espn_guard_block_is_recorded_without_fingerprint_so_path_b_never_skips_it():
    deps, store, pings, check_calls = make(checks_report=guard_report())
    rec = orchestrator.run(deps)
    assert rec.outcome == "blocked_data" and store.state["last_outcome"] == "blocked_data"
    assert store.state["last_outcome_fingerprint"] is None      # not remembered as known-bad
    assert store.runs[-1]["fingerprint"] == fp_for()             # the audit row still has it
    deps2, _, _, check_calls2 = make(store, checks_report=guard_report())
    assert orchestrator.run(deps2).path == "C" and len(check_calls2) == 1  # re-validated, same files


def test_data_blocks_are_still_remembered_for_path_b():
    deps, store, _, _ = make(checks_report=report(checks.BLOCKED))
    orchestrator.run(deps)
    assert store.state["last_outcome_fingerprint"] == fp_for()
    deps2, _, _, check_calls2 = make(store)
    assert orchestrator.run(deps2).path == "B" and check_calls2 == []


def test_guard_block_clears_on_the_next_run_with_unchanged_files_end_to_end(tmp_path):
    """Real validation and completeness on a made-up feed: ESPN wrongly shows
    a final in the 7-day window on the first run, and is fixed by the next."""
    from synthetic_feed import last_day, raw_feed, write_feed
    from pipeline.manual_load import LocalFiles
    from test_manual_load import clock_after, espn_from

    raw = raw_feed()
    player, team = write_feed(raw, tmp_path, last_day(raw))
    honest = espn_from(raw)
    espn_wrong = {"on": True}

    def espn_day(d):
        if espn_wrong["on"] and d == date(2026, 10, 18):
            return espn.DayResult(d, espn.RESOLVED_WITH_GAMES, frozenset({frozenset({"Boston", "Miami"})}))
        return honest(d)

    store = FakeStore(verified_through=date(2026, 10, 19))
    files = LocalFiles(player, team)

    def deps():
        return orchestrator.Deps(git_sha=SHA, run_id="1", head_of_main=lambda: SHA, store=store, drive=files,
                                 espn_day=espn_day, ping=lambda: True, load_config=config,
                                 clock=clock_after(last_day(raw)))

    first = orchestrator.run(deps())
    assert first.outcome == "blocked_data" and "first_game_date_too_late" in first.message
    espn_wrong["on"] = False
    second = orchestrator.run(deps())
    assert second.path == "D" and second.outcome == "current"


def test_guard_block_message_and_summary_describe_team_pairs():
    """Regression: a real guard block lists *pairs* of teams; describing it
    used to raise TypeError, turning the block into outcome 'error'."""
    rec = orchestrator.run(make(checks_report=guard_report())[0])
    assert rec.outcome == "blocked_data"
    assert "first_game_date_too_late 2026-10-19 Boston vs Miami" in rec.message
    assert "Boston vs Miami" in orchestrator.summary_text(rec)


# --- Season rollover (independent review, finding 7) -------------------------

BEFORE_OPENING = datetime(2026, 10, 19, 15, tzinfo=timezone.utc)   # 11:00 ET the day before
OPENING_NIGHT = datetime(2026, 10, 20, 15, tzinfo=timezone.utc)


def old_file(kind, day):
    return drive.DriveFile(f"old-{kind}-{day}", f"{day}-2026-nba-season-{kind}-feed.xlsx", None, "2" * 32,
                           datetime(2026, 6, 21, 5, tzinfo=timezone.utc), 10)


@pytest.mark.parametrize("listings", [
    {"player": [old_file("player", "06-20")], "team": [old_file("team", "06-20")]},
    # last season's folders in a state strict selection would refuse
    {"player": [old_file("player", "06-20")], "team": [old_file("team", "06-17")]},
    {"player": [old_file("player", "06-20"), old_file("player", "06-20")], "team": []},
])
def test_previous_season_folders_before_opening_night_are_nothing_expected(listings):
    drv = FakeDrive(listings)
    deps, store, pings, check_calls = make(drv=drv, now=BEFORE_OPENING)
    rec = orchestrator.run(deps)
    assert rec.outcome == "current" and rec.message == "nothing expected yet" and pings == [1]
    assert drv.downloads == [] and check_calls == [] and "load" not in store.calls


def test_a_this_season_file_before_opening_night_still_gets_strict_selection():
    drv = FakeDrive({"player": [old_file("player", "06-20"), dfile("player", "10-20")],
                     "team": [old_file("team", "06-20")]})
    deps, store, pings, _ = make(drv=drv, now=BEFORE_OPENING)
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "dates_differ" in rec.message and pings == []


def test_previous_season_file_is_rejected_as_wrong_season_from_opening_night(tmp_path):
    """Real checks on a made-up feed whose sheets say 2025-26."""
    from synthetic_feed import raw_feed, write_feed
    from pipeline.manual_load import LocalFiles

    player, team = write_feed(raw_feed(), tmp_path, date(2026, 6, 20), season="2025-26")
    outcomes = {}
    for label, now in (("before", BEFORE_OPENING), ("opening", OPENING_NIGHT)):
        store, pings = FakeStore(verified_through=date(2026, 10, 19)), []
        deps = orchestrator.Deps(git_sha=SHA, run_id="1", head_of_main=lambda: SHA, store=store,
                                 drive=LocalFiles(player, team), espn_day=empty_espn,
                                 ping=lambda: pings.append(1) or True, load_config=config, clock=lambda now=now: now)
        rec = orchestrator.run(deps)
        outcomes[label] = (rec.outcome, rec.path, bool(pings), rec.report and [b["check"] for b in rec.report.blocks])
    assert outcomes["before"] == ("current", "before_first_game", True, None)
    assert outcomes["opening"][:3] == ("blocked_data", "C", False) and "wrong_season" in outcomes["opening"][3]

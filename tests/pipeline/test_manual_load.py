"""pipeline.manual_load: the orchestrator's own flow, on local files, from a
clean head-of-main checkout, never pinging."""

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from fakes import FakeStore
from pipeline import drive, espn, manual_load, orchestrator
from pipeline.revision import RevisionError
from synthetic_feed import last_day, raw_feed, write_feed

SHA = "e" * 40


def espn_from(raw):
    team = raw["team"]
    games = {}
    for _, rows in team.groupby("GAME-ID"):
        d = pd.to_datetime(rows["DATE"].iloc[0], format="%m/%d/%Y").date()
        games.setdefault(d, set()).add(frozenset(rows["TEAM"]))

    def day(d):
        if d in games:
            return espn.DayResult(d, espn.RESOLVED_WITH_GAMES, frozenset(games[d]))
        return espn.DayResult(d, espn.RESOLVED_EMPTY)
    return day


def clock_after(day):
    return lambda: datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc) + timedelta(hours=15)


@pytest.fixture
def feed(tmp_path):
    raw = raw_feed()
    return raw, write_feed(raw, tmp_path / "in", last_day(raw))


def deps_for(feed, store, git_check=lambda repo: SHA):
    raw, (player, team) = feed
    return manual_load.build_deps(player, team, store, git_check=git_check, espn_day=espn_from(raw),
                                  clock=clock_after(last_day(raw)))


def test_valid_files_load_with_null_drive_metadata_and_no_ping(feed):
    store = FakeStore(verified_through=date(2026, 10, 19))
    deps = deps_for(feed, store)
    assert deps.ping is None and deps.run_id.startswith("manual-")
    rec = orchestrator.run(deps)
    assert rec.path == "D" and rec.outcome == "current" and not rec.pinged
    assert store.loaded["player_file"]["drive_id"] is None and store.loaded["player_file"]["modified_time"] is None
    assert len(store.loaded["frames"]["team_boxscore"]) == 12
    assert store.runs[-1]["run_id"].startswith("manual-")


def test_blocked_file_is_not_loaded(tmp_path):
    raw = raw_feed()
    raw["team"].loc[0, "F"] += 1
    raw["team"].loc[0, "1Q"] += 1
    feed = (raw, write_feed(raw, tmp_path, last_day(raw)))
    store = FakeStore(verified_through=date(2026, 10, 19))
    rec = orchestrator.run(deps_for(feed, store))
    assert rec.outcome == "blocked_data" and "load" not in store.calls


def test_refuses_on_dirty_tree_or_non_head_commit(feed):
    def refuse(repo):
        raise RevisionError("the working tree has uncommitted changes")
    store = FakeStore()
    with pytest.raises(RevisionError):
        deps_for(feed, store, git_check=refuse)
    assert store.calls == []


def test_local_md5_fingerprint_equals_drive_fingerprint_so_next_run_is_path_a(feed):
    raw, _ = feed
    store = FakeStore(verified_through=date(2026, 10, 19))
    deps = deps_for(feed, store)
    assert orchestrator.run(deps).path == "D"
    local = deps.drive.files
    # A scheduled run on the same bytes: Drive reports the same MD5s, with IDs and times.
    drive_files = {k: drive.DriveFile(f"drive-{k}", f.name, "application/octet-stream", f.md5,
                                      datetime(2026, 10, 23, 10, tzinfo=timezone.utc), f.size)
                   for k, f in local.items()}

    class Drive:
        def list(self, kind):
            return [drive_files[kind]]

    pings = []
    scheduled = orchestrator.Deps(git_sha=SHA, run_id="99", head_of_main=lambda: SHA, store=store, drive=Drive(),
                                  espn_day=espn_from(raw), ping=lambda: pings.append(1) or True,
                                  clock=clock_after(last_day(raw)))
    rec = orchestrator.run(scheduled)
    assert rec.path == "A" and rec.outcome == "current" and pings == [1]


# --- Real git failure paths (independent review, finding 3) -------------------
# A real repository with a real origin, checked by the real
# check_local_checkout(): no stubbed return values.

import subprocess  # noqa: E402

from pipeline.revision import GitUnavailable, StaleCheckout, check_local_checkout  # noqa: E402

PREVIOUS = "previous scheduled run's message"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    work, origin = tmp_path / "work", tmp_path / "origin.git"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "README").write_text("x\n")
    git(work, "add", "README")
    git(work, "commit", "-q", "-m", "one")
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], check=True)
    git(work, "remote", "add", "origin", str(origin))
    git(work, "fetch", "-q", "origin")
    return work, origin


def push_new_commit_to_origin(tmp_path, origin):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)
    (other / "README").write_text("y\n")
    git(other, "commit", "-q", "-am", "two")
    git(other, "push", "-q", "origin", "main")


def real_deps(feed, store, work, during_checks):
    raw, (player, team) = feed
    deps = manual_load.build_deps(player, team, store, repo_dir=work, git_check=check_local_checkout,
                                  espn_day=espn_from(raw), clock=clock_after(last_day(raw)))
    plain_checks = deps.run_checks

    def run_checks(*args, **kw):  # something happens while validation runs
        report = plain_checks(*args, **kw)
        during_checks()
        return report
    deps.run_checks = run_checks
    return deps


def current_status_store():
    return FakeStore(verified_through=date(2026, 10, 19), last_outcome="current", last_message=PREVIOUS)


def assert_status_untouched(store, rec):
    assert "load" not in store.calls and "record_outcome" not in store.calls
    assert store.state["last_outcome"] == "current" and store.state["last_message"] == PREVIOUS
    assert store.runs[-1]["outcome"] == rec.outcome and not rec.outcome_written and not rec.pinged
    assert manual_load.exit_code(rec) == 1


def test_clean_head_of_main_loads(feed, repo):
    work, _ = repo
    store = current_status_store()
    rec = orchestrator.run(real_deps(feed, store, work, lambda: None))
    assert rec.path == "D" and rec.outcome == "current" and manual_load.exit_code(rec) == 0
    assert rec.git_sha == git(work, "rev-parse", "HEAD")


def test_origin_moving_mid_run_is_stale_revision_and_writes_no_outcome(feed, repo, tmp_path):
    work, origin = repo
    store = current_status_store()
    rec = orchestrator.run(real_deps(feed, store, work, lambda: push_new_commit_to_origin(tmp_path, origin)))
    assert rec.outcome == "stale_revision" and not rec.head_unverified
    assert_status_untouched(store, rec)


def test_dirty_tree_mid_run_is_stale_revision(feed, repo):
    work, _ = repo
    store = current_status_store()
    rec = orchestrator.run(real_deps(feed, store, work, lambda: (work / "README").write_text("edited\n")))
    assert rec.outcome == "stale_revision"
    assert_status_untouched(store, rec)


def test_fetch_failing_mid_run_is_pending_but_writes_no_outcome(feed, repo, tmp_path):
    work, _ = repo
    store = current_status_store()
    cut_off = lambda: git(work, "remote", "set-url", "origin", str(tmp_path / "gone.git"))  # noqa: E731
    rec = orchestrator.run(real_deps(feed, store, work, cut_off))
    assert rec.outcome == "pending" and rec.head_unverified and rec.message.startswith("git check failed")
    assert_status_untouched(store, rec)


def test_real_git_check_tells_stale_from_unavailable(repo, tmp_path):
    work, origin = repo
    assert check_local_checkout(work) == git(work, "rev-parse", "HEAD")
    push_new_commit_to_origin(tmp_path, origin)
    with pytest.raises(StaleCheckout):
        check_local_checkout(work)
    git(work, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    with pytest.raises(GitUnavailable):
        check_local_checkout(work)


def test_fetch_failing_at_start_refuses_before_any_write(feed, repo, tmp_path):
    work, _ = repo
    git(work, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    store = current_status_store()
    with pytest.raises(GitUnavailable):
        real_deps(feed, store, work, lambda: None)
    assert store.calls == [] and store.runs == []


def test_workflow_still_records_pending_when_github_is_unreachable():
    """Unchanged for scheduled runs (§2.5.2): pending is recorded (forward-only)."""
    from test_orchestrator import make
    deps, store, pings, _ = make(head=RevisionError("timed out"))
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and rec.outcome_written and store.state["last_outcome"] == "pending"

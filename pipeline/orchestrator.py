"""The daily refresh run: `python -m pipeline.orchestrator` (design doc
§2.5.2 flowchart, steps in §4.6.1).

Every handled outcome exits 0 -- notification is the Healthchecks.io ping
(sent only after actually writing "current"), not GitHub's run status. The
run summary's first line is "Outcome: <outcome>", so a green run can still
say "blocked".

run() takes all of the outside world as a Deps object, so tests drive every
path with fakes; main() wires up the real Drive, ESPN, GitHub, Postgres and
Healthchecks.io from environment variables.
"""

import logging
import os
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from pipeline import checks, completeness, drive
from pipeline.config import ConfigError, FILE_KINDS, load_config
from pipeline.fingerprint import fingerprint
from pipeline.revision import GitUnavailable, RevisionError, StaleCheckout, is_current
from pipeline.state import StateError, file_metadata
from pipeline.timeutil import today_eastern, utc_now
from pipeline.validate import redact

logger = logging.getLogger(__name__)

CURRENT, PENDING, BLOCKED_DATA, ERROR = "current", "pending", "blocked_data", "error"
SUPERSEDED, STALE_REVISION = "superseded", "stale_revision"


@dataclass
class Deps:
    git_sha: str
    run_id: str
    head_of_main: Callable[[], str]          # raises RevisionError if it can't tell
    store: object                            # state.PgStore or a fake with the same methods
    drive: object                            # .list(kind) -> [DriveFile] | None; .download(file, dir) -> Path
    espn_day: Callable                       # date -> espn.DayResult (an EspnClient)
    ping: Callable[[], bool] | None = None   # None: never ping (manual load)
    # False for the manual load: when its git check can't tell whether the
    # checkout is current, it records only its refresh_runs row, never an
    # outcome that could replace the automation's status.
    record_unverified_head: bool = True
    load_config: Callable = load_config
    run_checks: Callable = checks.run_checks
    clock: Callable[[], datetime] = utc_now
    tmp_dir: Path | None = None


@dataclass
class RunRecord:
    run_id: str
    started_at: datetime
    git_sha: str
    season: str | None = None
    outcome: str | None = None
    path: str | None = None
    message: str | None = None
    fingerprint: str | None = None
    report: checks.Report | None = None
    outcome_written: bool = False
    pinged: bool = False
    load_version: int | None = None
    head_unverified: bool = False            # the head-of-main check couldn't answer
    # False for a block that rests on ESPN: recorded without its fingerprint,
    # so Path B (skip known-bad input) never applies and it's re-checked.
    remember_block: bool = True
    verified_through: date | None = None
    notes: list = field(default_factory=list)

    def runs_row(self, finished_at: datetime) -> dict:
        r = self.report or checks.Report()
        discrepancies = None
        if r.blocks or r.discrepancies or r.waived:
            discrepancies = {"core": redact(r.blocks), "schedule": r.discrepancies, "waived": r.waived}
        return {
            "run_id": self.run_id, "started_at": self.started_at, "finished_at": finished_at,
            "season": self.season, "git_sha": self.git_sha, "outcome": self.outcome,
            "fingerprint": self.fingerprint, "fixes": r.fixes or None, "omissions": r.omissions or None,
            "warnings": redact(r.warnings) or None, "discrepancies": discrepancies,
            "game_id_changes_applied": r.game_id_changes_applied or None,
        }


def _describe(items: list, limit: int = 5) -> str:
    """'check in game 22600121 (Chicago); ...' -- identifiers only."""
    parts = []
    for i in items[:limit]:
        where = " ".join(str(i[k]) for k in ("game_id", "team", "player", "date") if i.get(k) is not None)
        if i.get("teams"):
            # One pair (["Boston", "Miami"]) or, for the 7-day guard, a list of pairs.
            pairs = i["teams"] if isinstance(i["teams"][0], list) else [i["teams"]]
            where = f"{i.get('date', '')} {', '.join(' vs '.join(p) for p in pairs)}".strip()
        parts.append(f"{i.get('check') or i.get('type')}{' ' + where if where else ''}")
    more = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return "; ".join(parts) + more


def run(deps: Deps) -> RunRecord:
    rec = RunRecord(run_id=deps.run_id, started_at=deps.clock(), git_sha=deps.git_sha)
    keep_message = False
    finish_without_outcome = False  # stale_revision / superseded: refresh_runs row only
    try:
        # 0. Is this run the head of main?
        head_known, head_error = _check_head(deps)
        if head_known is False:
            rec.outcome, rec.message, finish_without_outcome = STALE_REVISION, "commit is not the head of main", True
            return rec

        # 1. Config and today's dates.
        try:
            cfg = deps.load_config()
        except ConfigError as exc:
            rec.outcome, rec.message = ERROR, f"invalid config: {exc}"
            return rec
        live = cfg.live
        rec.season = live.active_season
        today = today_eastern(deps.clock)
        yesterday = date.fromordinal(today.toordinal() - 1)
        if head_error is not None:
            finish_without_outcome = _head_unknown(deps, rec, head_error)
            return rec

        # 2. Run-start snapshot.
        try:
            deps.store.ensure_season(live.active_season, completeness.initial_verified_through(live.first_game_date))
            start = deps.store.read_run_start(live.active_season)
        except StateError as exc:
            rec.outcome, rec.message = PENDING, f"database unreachable ({exc})"
            return rec

        # 3. Drive: list and select strictly.
        try:
            listings = {kind: deps.drive.list(kind) for kind in FILE_KINDS}
            if today < live.first_game_date and drive.nothing_for_season(listings, live.file_patterns,
                                                                        live.first_game_date):
                rec.outcome, rec.message, rec.path = CURRENT, "nothing expected yet", "before_first_game"
                return rec
            selection = drive.select_pair(listings, live.file_patterns, start.stored_file_date)
        except drive.SelectionRefused as exc:
            if exc.reason in drive.NOT_PUBLISHED_YET and today < live.first_game_date:
                rec.outcome, rec.message, rec.path = CURRENT, "nothing expected yet", "before_first_game"
            else:
                rec.outcome, rec.message = PENDING, f"Drive: {exc}"
            return rec
        except drive.DriveError as exc:
            rec.outcome, rec.message = PENDING, f"Drive: {exc}"
            return rec

        # 4./5. Fingerprint and path.
        fp = fingerprint(selection.player.md5, selection.team.md5, cfg.exceptions_bytes,
                         cfg.game_id_changes_bytes, cfg.live_bytes, deps.git_sha)
        rec.fingerprint = fp
        player_meta = file_metadata(selection.player, selection.file_date)
        team_meta = file_metadata(selection.team, selection.file_date)

        if fp == start.loaded_fingerprint:
            rec.path = "A"
        elif fp == start.last_outcome_fingerprint and start.last_outcome == BLOCKED_DATA:
            rec.path, rec.outcome, keep_message = "B", BLOCKED_DATA, True
            return rec
        else:
            # 6. Path C.
            with tempfile.TemporaryDirectory(dir=deps.tmp_dir) as tmp:
                try:
                    player_path = deps.drive.download(selection.player, Path(tmp))
                    team_path = deps.drive.download(selection.team, Path(tmp))
                except drive.DriveError as exc:
                    rec.outcome, rec.message = PENDING, f"Drive: {exc}"
                    return rec
                report = deps.run_checks(
                    player_path, team_path, season=live.active_season, file_date=selection.file_date,
                    first_game_date=live.first_game_date, stored_game_ids=start.stored_game_ids,
                    stored_loaded_through=start.loaded_through, game_id_changes=cfg.game_id_changes,
                    exceptions=cfg.exceptions, espn_day=deps.espn_day,
                )
            rec.report = report
            if report.status == checks.BLOCKED:
                rec.path, rec.outcome = "C", BLOCKED_DATA
                rec.remember_block = not report.espn_dependent
                rec.message = f"blocked: {len(report.blocks)} core-data problem(s): {_describe(report.blocks)}"
                return rec
            if report.status == checks.PENDING:
                rec.path, rec.outcome = "C", PENDING
                rec.message = f"schedule: {_describe(report.discrepancies)}"
                return rec
            if report.content_hash == start.loaded_content_hash:
                rec.path = "D0"
                if not deps.store.record_fingerprint_no_load(live.active_season, start.dataset_version, fp,
                                                             player_meta, team_meta):
                    rec.outcome, finish_without_outcome = SUPERSEDED, True
                    rec.message = "dataset_version changed since run start"
                    return rec
            else:
                # 7. Path D: re-check the head right before writing.
                rec.path = "D"
                still_current, head_error = _check_head(deps)
                if head_error is not None:
                    finish_without_outcome = _head_unknown(deps, rec, head_error)
                    return rec
                if not still_current:
                    rec.outcome, finish_without_outcome = STALE_REVISION, True
                    rec.message = "head of main moved during the run"
                    return rec
                result = deps.store.load(
                    season=live.active_season, frames=report.frames, run_start_version=start.dataset_version,
                    file_date=selection.file_date, fingerprint=fp, content_hash=report.content_hash,
                    player_file=player_meta, team_file=team_meta,
                    loaded_through=report.latest_game_date or start.loaded_through,
                    verified_through=selection.file_date,
                )
                if result.status != "loaded":
                    rec.outcome, finish_without_outcome, rec.message = SUPERSEDED, True, result.reason
                    return rec
                rec.load_version = result.dataset_version

        # 8. Freshness advance (Paths A, D0, D).
        verified, version = deps.store.read_freshness(live.active_season)
        new_verified, stop = completeness.advance(deps.espn_day, verified, yesterday,
                                                  season=live.active_season, exceptions=cfg.exceptions)
        if new_verified > verified and deps.store.advance_freshness(live.active_season, new_verified, version):
            verified = new_verified
        elif new_verified > verified:
            verified, _ = deps.store.read_freshness(live.active_season)
        rec.verified_through = verified

        # 9. Outcome.
        if verified >= yesterday:
            rec.outcome, rec.message = CURRENT, f"verified through {verified.isoformat()}"
        else:
            rec.outcome = PENDING
            why = "no ESPN result" if stop is None else stop.kind.replace("_", " ")
            rec.message = (f"awaiting data: verified through {verified.isoformat()};"
                           f" next date {date.fromordinal(verified.toordinal() + 1).isoformat()}: {why}")
        return rec
    except Exception as exc:  # a bug: record it, never crash the workflow
        rec.outcome = ERROR
        rec.message = f"unexpected {type(exc).__name__}"
        # Where it happened, without the exception's message (which could
        # quote data values).
        rec.notes = [f"{f.filename}:{f.lineno} in {f.name}" for f in traceback.extract_tb(exc.__traceback__)]
        return rec
    finally:
        _finish(deps, rec, keep_message, finish_without_outcome)


def _check_head(deps: Deps) -> tuple:
    """(is current: bool | None, error or None). A StaleCheckout (manual
    load: HEAD isn't origin/main, or the tree is dirty) is a definite "not
    current", handled like a stale workflow commit; any other RevisionError
    means the answer is unknown."""
    try:
        return is_current(deps.git_sha, deps.head_of_main()), None
    except StaleCheckout:
        return False, None
    except RevisionError as exc:
        return None, exc


def _head_unknown(deps: Deps, rec: RunRecord, exc: RevisionError) -> bool:
    """Pending (infrastructure). Returns True when only the refresh_runs row
    may be written (the manual load: never overwrite the status)."""
    rec.outcome, rec.head_unverified = PENDING, True
    if isinstance(exc, GitUnavailable):
        rec.message = f"git check failed ({exc})"
    else:
        rec.message = f"GitHub API unreachable ({exc})"
    return not deps.record_unverified_head


def _finish(deps: Deps, rec: RunRecord, keep_message: bool, row_only: bool) -> None:
    # 10. Outcome (own transaction, forward-only) and the refresh_runs row.
    if not row_only and rec.season is not None and rec.outcome in (CURRENT, PENDING, BLOCKED_DATA, ERROR):
        try:
            outcome_fingerprint = rec.fingerprint if rec.remember_block else None
            rec.outcome_written = deps.store.record_outcome(
                rec.season, rec.started_at, rec.outcome, rec.message, outcome_fingerprint, keep_message=keep_message,
            )
        except Exception as exc:
            logger.error("outcome write failed (%s)", type(exc).__name__)
    try:
        deps.store.append_run(rec.runs_row(deps.clock()))
    except Exception as exc:
        logger.error("refresh_runs write failed (%s)", type(exc).__name__)
    # 11. Ping only after actually writing "current".
    if rec.outcome == CURRENT and rec.outcome_written and deps.ping is not None:
        rec.pinged = bool(deps.ping())


def summary_text(rec: RunRecord) -> str:
    """Run summary: first line "Outcome: ...", then identifiers and counts
    only (never stat values)."""
    lines = [f"Outcome: {rec.outcome}", ""]
    lines.append(f"- Season: {rec.season or 'unknown'}; path: {rec.path or 'none'}; run: {rec.run_id}")
    if rec.message:
        lines.append(f"- Message: {rec.message}")
    lines.append(f"- Outcome recorded: {'yes' if rec.outcome_written else 'no'}; pinged: {'yes' if rec.pinged else 'no'}")
    if rec.load_version is not None:
        lines.append(f"- Loaded as dataset_version {rec.load_version}")
    if rec.verified_through:
        lines.append(f"- Verified through: {rec.verified_through.isoformat()}")
    r = rec.report
    if r is not None:
        if r.frames:
            lines.append("- Rows: " + ", ".join(f"{t} {n}" for t, n in r.counts().items()))
        if r.espn_checked:
            lines.append(f"- ESPN games matched: {r.games_matched}")
        for title, items in (("Core-data blocks", redact(r.blocks)), ("Schedule discrepancies", r.discrepancies),
                             ("Waived by exceptions", r.waived), ("Warnings", redact(r.warnings)),
                             ("Fixes", r.fixes), ("Omissions", r.omissions),
                             ("Game-ID changes applied", r.game_id_changes_applied),
                             ("Game-ID changes unmatched", r.game_id_changes_unmatched)):
            if items:
                lines.append(f"- {title}: {len(items)}")
                lines += [f"  - {_line(i)}" for i in items[:50]]
                if len(items) > 50:
                    lines.append(f"  - (+{len(items) - 50} more)")
    if rec.notes:
        lines.append("- Error location:")
        lines += [f"  - {n}" for n in rec.notes]
    return "\n".join(lines) + "\n"


def _line(i: dict) -> str:
    if "rule" in i:  # a repair fix or omission
        return " ".join(str(v) for v in (i["rule"], i["game_id"], i.get("team"), i.get("player_name")) if v)
    if "check" in i or "type" in i:
        return _describe([i], 1)
    return ", ".join(f"{k} {v}" for k, v in i.items())


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    from pipeline import espn, notify, revision
    from pipeline.state import PgStore

    env = os.environ
    git_sha = env.get("GITHUB_SHA", "")
    repository = env.get("GITHUB_REPOSITORY", "")
    token = env.get("GITHUB_TOKEN", "")

    class _Drive:
        def __init__(self):
            self._service = None
            self._folders = {"player": env.get("GDRIVE_PLAYER_FOLDER_ID"), "team": env.get("GDRIVE_TEAM_FOLDER_ID")}

        def _svc(self):
            if self._service is None:
                try:
                    self._service = drive.build_service(env["GDRIVE_SERVICE_ACCOUNT_JSON"])
                except Exception as exc:
                    raise drive.DriveError(f"cannot authenticate to Drive ({type(exc).__name__})") from None
            return self._service

        def list(self, kind):
            if not self._folders[kind]:
                raise drive.DriveError(f"{kind} folder ID not configured")
            return drive.list_folder(self._svc(), self._folders[kind])

        def download(self, f, dest):
            return drive.download(self._svc(), f, dest)

    ping_url = env.get("HEALTHCHECKS_PING_URL")
    deps = Deps(
        git_sha=git_sha,
        run_id=env.get("GITHUB_RUN_ID", "local"),
        head_of_main=lambda: revision.head_of_main(repository, token),
        store=PgStore(env.get("PIPELINE_DATABASE_URL", "")),
        drive=_Drive(),
        espn_day=espn.EspnClient(),
        ping=(lambda: notify.ping_current(ping_url)) if ping_url else None,
        tmp_dir=Path(env["RUNNER_TEMP"]) if env.get("RUNNER_TEMP") else None,
    )
    rec = run(deps)
    text = summary_text(rec)
    print(text)
    summary_path = env.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a") as fh:
                fh.write(text)
        except OSError:
            logger.error("could not write the run summary")
    return 0


if __name__ == "__main__":
    sys.exit(main())

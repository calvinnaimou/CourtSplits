"""Initial load and recovery tool, run from the owner's machine (design doc
§2.5.6):

    PIPELINE_DATABASE_URL=... .venv/bin/python3 -m pipeline.manual_load \\
        ~/Downloads/<MM-DD-YYYY>-nba-season-player-feed.xlsx \\
        ~/Downloads/<MM-DD-YYYY>-nba-season-team-feed.xlsx

Runs the orchestrator's own run() -- same strict file selection, same
validation, repair, completeness, compare-and-set loader and freshness
advance -- with the two local files standing in for Drive. Differences:
  - refuses (exit 1, nothing written) unless the working tree is clean and
    HEAD == origin/main after a git fetch. The check is repeated inside the
    run (at start and right before the load): a checkout that has gone stale
    by then ends as stale_revision, and a git failure (e.g. the fetch can't
    reach origin) as pending; either way the run writes only its
    refresh_runs row, never an outcome, so it can't replace the status the
    scheduled runs maintain;
  - file MD5s are computed locally (they equal Drive's md5Checksum for the
    same bytes, so a later scheduled run on the same files and commit
    computes the same fingerprint); Drive ID and modified time are null;
  - never pings Healthchecks.io; run ID manual-<UTC timestamp>.
There is no flag to skip validation or the head-of-main check.
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

from pipeline import drive, espn
from pipeline.fingerprint import file_md5
from pipeline.orchestrator import Deps, run, summary_text
from pipeline.revision import RevisionError, check_local_checkout
from pipeline.timeutil import utc_now

REPO_DIR = Path(__file__).resolve().parent.parent


class LocalFiles:
    """Two local workbooks presented as one-file Drive folders."""

    def __init__(self, player_path: Path, team_path: Path):
        self._paths = {"player": Path(player_path), "team": Path(team_path)}
        self.files = {
            kind: drive.DriveFile(id=None, name=p.name, mime_type=None, md5=file_md5(p),
                                  modified_time=None, size=p.stat().st_size)
            for kind, p in self._paths.items()
        }

    def list(self, kind):
        return [self.files[kind]]

    def download(self, f, dest):
        kind = next(k for k, v in self.files.items() if v is f)
        target = Path(dest) / f.name
        shutil.copyfile(self._paths[kind], target)
        drive.verify_md5(target, f.md5)  # the file didn't change since we hashed it
        return target


def build_deps(player_path, team_path, store, repo_dir=REPO_DIR, git_check=check_local_checkout,
               espn_day=None, clock=utc_now) -> Deps:
    sha = git_check(repo_dir)  # raises RevisionError: refuse before writing anything
    return Deps(
        git_sha=sha,
        run_id=f"manual-{clock().strftime('%Y%m%dT%H%M%SZ')}",
        head_of_main=lambda: git_check(repo_dir),
        store=store,
        drive=LocalFiles(player_path, team_path),
        espn_day=espn_day or espn.EspnClient(),
        ping=None,
        record_unverified_head=False,
        clock=clock,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("player_file", type=Path)
    parser.add_argument("team_file", type=Path)
    args = parser.parse_args(argv)
    url = os.environ.get("PIPELINE_DATABASE_URL")
    if not url:
        print("PIPELINE_DATABASE_URL is not set (the read-write role's URL).", file=sys.stderr)
        return 1
    from pipeline.state import PgStore

    try:
        deps = build_deps(args.player_file, args.team_file, PgStore(url))
    except RevisionError as exc:
        print(f"Refusing to load: {exc}", file=sys.stderr)
        return 1
    rec = run(deps)
    print(summary_text(rec))
    return exit_code(rec)


def exit_code(rec) -> int:
    """0 after a load or a verified no-change run; 1 otherwise (blocked,
    stale checkout, git failure, error, superseded)."""
    ok = rec.outcome in ("current", "pending") and rec.path in ("A", "D0", "D") and not rec.head_unverified
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

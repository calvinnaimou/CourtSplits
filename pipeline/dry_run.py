"""Local dry run on downloaded files (design doc §4.6.4). Prints a report;
never connects to a database and never writes files. Don't redirect its
output into the repository -- it includes measured values from the
purchased data.

    .venv/bin/python3 -m pipeline.dry_run <player.xlsx> <team.xlsx> [--with-espn]
    .venv/bin/python3 -m pipeline.dry_run --pairs <p1> <t1> <p2> <t2> ... [--with-espn]

With several pairs (oldest first), each later pair is checked against the
previous passing pair as if it had been loaded ("nothing goes backwards"),
and the differences between consecutive pairs are listed (M4).
"""

import argparse
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

from pipeline import checks, espn
from pipeline.config import load_config, feed_date
from pipeline.fingerprint import PRIMARY_KEYS


def _print_items(title, items):
    print(f"  {title}: {len(items)}")
    for i in items:
        print(f"    - {i}")


def _differences(old: dict, new: dict) -> None:
    for table in old:
        a, b = old[table], new[table]
        key = PRIMARY_KEYS[table]
        merged = a.merge(b, on=key, how="outer", suffixes=("_old", "_new"), indicator=True)
        removed = (merged["_merge"] == "left_only").sum()
        added = (merged["_merge"] == "right_only").sum()
        both = merged[merged["_merge"] == "both"]
        changed = Counter()
        for col in [c for c in a.columns if c not in key]:
            x, y = both[f"{col}_old"], both[f"{col}_new"]
            diff = ~((x == y) | (x.isna() & y.isna()))
            if diff.any():
                changed[col] = int(diff.sum())
        print(f"  {table}: +{added} rows, -{removed} rows, changed values: {dict(changed) or 'none'}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--pairs", nargs="+", type=Path)
    parser.add_argument("--with-espn", action="store_true")
    args = parser.parse_args(argv)
    files = args.pairs or args.files
    if not files or len(files) % 2:
        parser.error("give a player and a team file (or --pairs p1 t1 p2 t2 ...)")
    cfg = load_config()
    live = cfg.live
    client = espn.EspnClient() if args.with_espn else None
    stored_ids, stored_through, previous = frozenset(), None, None
    exit_code = 0
    for player_path, team_path in zip(files[::2], files[1::2]):
        p_date = feed_date(player_path.name, live.file_patterns["player"])
        t_date = feed_date(team_path.name, live.file_patterns["team"])
        print(f"\n== {player_path.name} + {team_path.name}")
        if p_date is None or t_date is None or p_date != t_date:
            print("  REFUSED: file names don't match the patterns, or their dates differ")
            exit_code = 1
            continue
        report = checks.run_checks(
            player_path, team_path, season=live.active_season, file_date=p_date,
            first_game_date=live.first_game_date, stored_game_ids=stored_ids,
            stored_loaded_through=stored_through, game_id_changes=cfg.game_id_changes,
            exceptions=cfg.exceptions, espn_day=client,
        )
        print(f"  Result: {report.status}")
        print(f"  Latest game date: {report.latest_game_date}; trailing dates: {[str(d) for d in report.trailing_dates]}")
        if report.frames:
            print(f"  Rows: {report.counts()}; games: {report.frames['team_boxscore']['game_id'].nunique()}")
            print(f"  Content hash: {report.content_hash}")
        if report.espn_checked:
            print(f"  ESPN games matched: {report.games_matched}")
        _print_items("Blocks", report.blocks)
        _print_items("Schedule discrepancies", report.discrepancies)
        _print_items("Waived", report.waived)
        _print_items("Fixes", report.fixes)
        _print_items("Omissions", report.omissions)
        counts = Counter(w["check"] for w in report.warnings)
        print(f"  Warnings by check: {dict(counts)}")
        _print_items("Warnings (except fallback positions)", [w for w in report.warnings if w["check"] != "fallback_position"])
        _print_items("Game-ID changes applied", report.game_id_changes_applied)
        if report.status != checks.PASS:
            exit_code = 1
        if report.frames:
            if previous is not None:
                print("  Differences from the previous passing pair:")
                _differences(previous, report.frames)
            previous = report.frames
            stored_ids = frozenset(report.frames["team_boxscore"]["game_id"])
            stored_through = report.latest_game_date
    if client is not None:
        print(f"\nESPN requests: {client.requests}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

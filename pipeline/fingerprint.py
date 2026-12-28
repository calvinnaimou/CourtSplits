"""Run fingerprint and content hash (design doc §2.5.2).

fingerprint  -- what went INTO a validation: the two workbooks (by MD5), the
                three config files and the pipeline's git commit. Same
                fingerprint as the loaded data -> nothing to do (Path A).
content_hash -- what CAME OUT: the validated, repaired rows of all three
                tables in a canonical order. Same as what's loaded -> no
                reload even though the inputs changed (Path D0).
"""

import hashlib
import json

import pandas as pd

PRIMARY_KEYS = {
    "player_boxscore": ["game_id", "player_id"],
    "player_dnp": ["game_id", "player_id"],
    "team_boxscore": ["game_id", "team"],
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(player_md5: str, team_md5: str, exceptions_bytes: bytes,
                game_id_changes_bytes: bytes, config_bytes: bytes, git_sha: str) -> str:
    """MD5s are hex digests, whether they came from Drive's md5Checksum or
    were computed locally from the same bytes -- so both give the same
    fingerprint (design doc §2.5.6)."""
    parts = {
        "player_md5": player_md5.lower(),
        "team_md5": team_md5.lower(),
        "schedule_exceptions": _sha256(exceptions_bytes),
        "game_id_changes": _sha256(game_id_changes_bytes),
        "live_seasons": _sha256(config_bytes),
        "git_sha": git_sha,
    }
    return _sha256(json.dumps(parts, sort_keys=True).encode())


def file_md5(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def content_hash(frames: dict) -> str:
    """Independent of row order and column order; changes with any value."""
    h = hashlib.sha256()
    for table in sorted(frames):
        df = frames[table]
        df = df.sort_values(PRIMARY_KEYS[table]).reset_index(drop=True)[sorted(df.columns)]
        h.update(table.encode() + b"\n")
        h.update(df.to_csv(index=False, date_format="%Y-%m-%d", float_format="%.10g",
                           na_rep="<NA>").encode())
    return h.hexdigest()

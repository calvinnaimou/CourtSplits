import pandas as pd

from pipeline.fingerprint import content_hash, file_md5, fingerprint

BASE = dict(player_md5="a" * 32, team_md5="b" * 32, exceptions_bytes=b"[]",
            game_id_changes_bytes=b"[]", config_bytes=b"{}", git_sha="c" * 40)


def test_every_input_changes_the_fingerprint():
    base = fingerprint(**BASE)
    changes = dict(player_md5="d" * 32, team_md5="e" * 32, exceptions_bytes=b"[ ]",
                   game_id_changes_bytes=b"[ ]", config_bytes=b"{ }", git_sha="f" * 40)
    for key, value in changes.items():
        assert fingerprint(**{**BASE, key: value}) != base, key
    assert fingerprint(**BASE) == base


def test_md5_case_doesnt_matter():
    assert fingerprint(**{**BASE, "player_md5": "A" * 32}) == fingerprint(**BASE)


def test_local_md5_matches_hex_digest(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"hello")
    assert file_md5(p) == "5d41402abc4b2a76b9719d911017c592"


def _frames(rows):
    return {"team_boxscore": pd.DataFrame(rows, columns=["game_id", "team", "pts", "date"])}


def test_content_hash_ignores_row_and_column_order_and_changes_with_values():
    rows = [(1, "Boston", 100, pd.Timestamp("2026-11-01")), (1, "Miami", 98, pd.Timestamp("2026-11-01"))]
    a = content_hash(_frames(rows))
    b = content_hash(_frames(rows[::-1]))
    reordered = {"team_boxscore": _frames(rows)["team_boxscore"][["pts", "date", "team", "game_id"]]}
    assert a == b == content_hash(reordered)
    changed = [(1, "Boston", 101, pd.Timestamp("2026-11-01")), rows[1]]
    assert content_hash(_frames(changed)) != a

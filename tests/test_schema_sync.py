"""db/schema.sql, engine/live_db.py's _DTYPES and the preprocessing output
(the committed parquet columns) must describe the same columns, in the same
order, plus `season` -- otherwise a load or a snapshot read breaks at run time."""

import re
from pathlib import Path

import pandas as pd
import pytest

from engine.live_db import _DTYPES

SCHEMA = Path("db/schema.sql").read_text()
TABLES = ("player_boxscore", "player_dnp", "team_boxscore")


def schema_columns(table: str) -> list:
    body = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\);", SCHEMA, re.S).group(1)
    cols = []
    for line in body.splitlines():
        line = line.strip()
        if line and not line.startswith(("PRIMARY KEY", "--")):
            cols.append(line.split()[0])
    return cols


@pytest.mark.parametrize("table", TABLES)
def test_schema_equals_parquet_plus_season_equals_dtypes(table):
    parquet = list(pd.read_parquet(f"data/processed/{table}.parquet").columns)
    assert schema_columns(table) == parquet + ["season"]
    assert set(schema_columns(table)) == set(_DTYPES[table]) | {"date"}


@pytest.mark.parametrize("table", TABLES)
def test_season_is_indexed(table):
    assert f"ON {table} (season)" in SCHEMA

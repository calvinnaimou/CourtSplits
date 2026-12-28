"""Shared fixtures for the pipeline tests. All data is made up (see
synthetic_feed.py); nothing here touches the network or a database."""

import pytest

from synthetic_feed import FIRST_GAME, SEASON, last_day, preprocessed, raw_feed, write_feed

# Game 2 goes to one overtime, game 4 to two (game numbers from raw_feed).
OVERTIME = {2: 1, 4: 2}


@pytest.fixture(scope="session")
def base_raw():
    return raw_feed(overtime=OVERTIME)


@pytest.fixture(scope="session")
def base_paths(base_raw, tmp_path_factory):
    return write_feed(base_raw, tmp_path_factory.mktemp("feed"), last_day(base_raw))


@pytest.fixture(scope="session")
def _base_frames(base_paths):
    return preprocessed(*base_paths)


@pytest.fixture
def frames(_base_frames):
    """Fresh copies of the preprocessed (player, dnp, team) frames. Whole
    minutes round-trip through Excel as integers; real files have decimals."""
    player, dnp, team = (df.copy() for df in _base_frames)
    player["min"] = player["min"].astype("float64")
    return player, dnp, team


@pytest.fixture
def season():
    return SEASON


@pytest.fixture
def first_game():
    return FIRST_GAME

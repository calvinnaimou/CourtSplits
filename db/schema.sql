-- Live-season data plus the refresh pipeline's state. Historical seasons
-- stay in the committed parquet files under data/processed/ -- see
-- engine/data.py and docs/design/live-season-refresh.md.
--
-- No migration framework here on purpose (this project has no ORM either).
-- Run once by hand against a fresh database, as the table-owning
-- (read-write) role, then db/roles.sql for the API's read-only role:
--   psql "$PIPELINE_DATABASE_URL" -f db/schema.sql
--
-- The pipeline (pipeline/loader.py) replaces ONE season's rows per load --
-- DELETE ... WHERE season = <active season> + reload, in one transaction --
-- so completed seasons are never touched. It reprocesses the whole season
-- every time rather than upserting rows; see the design doc §3.5 for why.
-- Columns mirror the parquet dtypes in data/processed/*.parquet plus
-- `season`; tests/test_schema_sync.py fails if this file, the parquet
-- columns and engine/live_db.py's _DTYPES drift apart.

CREATE TABLE IF NOT EXISTS player_boxscore (
    dataset TEXT,
    game_id INTEGER NOT NULL,
    date DATE NOT NULL,
    player_id INTEGER NOT NULL,
    player_name TEXT NOT NULL,
    position TEXT,
    team TEXT NOT NULL,
    opponent TEXT NOT NULL,
    venue TEXT,
    starter BOOLEAN,
    min DOUBLE PRECISION,
    fgm INTEGER,
    fga INTEGER,
    fg3m INTEGER,
    fg3a INTEGER,
    ftm INTEGER,
    fta INTEGER,
    oreb INTEGER,
    dreb INTEGER,
    reb INTEGER,
    ast INTEGER,
    pf INTEGER,
    stl INTEGER,
    tov INTEGER,
    blk INTEGER,
    pts INTEGER,
    usage_rate DOUBLE PRECISION,
    days_rest_raw TEXT,
    is_home BOOLEAN,
    days_rest_bucket TEXT,
    pra INTEGER,
    pts_ast INTEGER,
    pts_reb INTEGER,
    reb_ast INTEGER,
    fg2m INTEGER,
    fg2a INTEGER,
    fg2_pct DOUBLE PRECISION,
    season_type TEXT,
    season TEXT NOT NULL,
    PRIMARY KEY (game_id, player_id)
);

CREATE INDEX IF NOT EXISTS player_boxscore_season_idx ON player_boxscore (season);

CREATE TABLE IF NOT EXISTS player_dnp (
    date DATE NOT NULL,
    game_id INTEGER NOT NULL,
    team TEXT,
    opponent TEXT,
    player_id INTEGER NOT NULL,
    player_name TEXT,
    status TEXT,
    reason TEXT,
    season TEXT NOT NULL,
    PRIMARY KEY (game_id, player_id)
);

CREATE INDEX IF NOT EXISTS player_dnp_season_idx ON player_dnp (season);

CREATE TABLE IF NOT EXISTS team_boxscore (
    dataset TEXT,
    game_id INTEGER NOT NULL,
    date DATE NOT NULL,
    team TEXT NOT NULL,
    venue TEXT,
    q1 INTEGER,
    q2 INTEGER,
    q3 INTEGER,
    q4 INTEGER,
    ot1 DOUBLE PRECISION,
    ot2 DOUBLE PRECISION,
    ot3 DOUBLE PRECISION,
    ot4 DOUBLE PRECISION,
    ot5 DOUBLE PRECISION,
    team_points INTEGER,
    team_min INTEGER,
    fgm INTEGER,
    fga INTEGER,
    fg3m INTEGER,
    fg3a INTEGER,
    ftm INTEGER,
    fta INTEGER,
    oreb INTEGER,
    dreb INTEGER,
    reb INTEGER,
    ast INTEGER,
    pf INTEGER,
    stl INTEGER,
    tov INTEGER,
    tov_total INTEGER,
    blk INTEGER,
    poss DOUBLE PRECISION,
    pace DOUBLE PRECISION,
    oeff DOUBLE PRECISION,
    deff DOUBLE PRECISION,
    team_rest_days_raw TEXT,
    starter_1 TEXT,
    starter_2 TEXT,
    starter_3 TEXT,
    starter_4 TEXT,
    starter_5 TEXT,
    crew_chief TEXT,
    referee_umpire TEXT,
    opening_odds TEXT,
    opening_spread DOUBLE PRECISION,
    opening_total DOUBLE PRECISION,
    line_movement_1 TEXT,
    line_movement_2 TEXT,
    line_movement_3 TEXT,
    closing_odds TEXT,
    closing_spread DOUBLE PRECISION,
    closing_total DOUBLE PRECISION,
    moneyline TEXT,
    halftime TEXT,
    box_score_url TEXT,
    full_game_odds_url TEXT,
    is_home BOOLEAN,
    is_back_to_back BOOLEAN,
    in_back_to_back BOOLEAN,
    opponent TEXT NOT NULL,
    opponent_points INTEGER,
    win BOOLEAN,
    margin INTEGER,
    combined_total INTEGER,
    season_type TEXT,
    covered_spread_closing BOOLEAN,
    covered_spread_opening BOOLEAN,
    season TEXT NOT NULL,
    PRIMARY KEY (game_id, team)
);

CREATE INDEX IF NOT EXISTS team_boxscore_season_idx ON team_boxscore (season);

-- Refresh pipeline state (design doc §2.4.3). No purchased data in any of
-- these: versions, dates, checksums, outcome names, identifiers and counts.

-- Exactly one row: the global dataset version, bumped in the same
-- transaction as every load that changes data. The API's cache key.
CREATE TABLE IF NOT EXISTS dataset_meta (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    dataset_version BIGINT NOT NULL DEFAULT 0
);
INSERT INTO dataset_meta (id, dataset_version) VALUES (1, 0) ON CONFLICT DO NOTHING;

-- One row per live season: what's loaded, how far it's verified, and the
-- pipeline's latest outcome.
CREATE TABLE IF NOT EXISTS refresh_state (
    season TEXT PRIMARY KEY,
    loaded_version BIGINT,
    loaded_through DATE,
    verified_through DATE,
    verified_through_version BIGINT,
    loaded_fingerprint TEXT,
    loaded_content_hash TEXT,
    player_file JSONB,
    team_file JSONB,
    loaded_at TIMESTAMPTZ,
    last_checked_at TIMESTAMPTZ,
    last_outcome_started_at TIMESTAMPTZ,
    last_outcome TEXT CHECK (last_outcome IN ('current', 'pending', 'blocked_data', 'error')),
    last_outcome_fingerprint TEXT,
    last_message TEXT
);

-- One row per pipeline run, kept permanently (GitHub expires run logs).
CREATE TABLE IF NOT EXISTS refresh_runs (
    id BIGSERIAL PRIMARY KEY,
    run_id TEXT,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    season TEXT,
    git_sha TEXT,
    outcome TEXT CHECK (outcome IN ('current', 'pending', 'blocked_data', 'error', 'superseded', 'stale_revision')),
    fingerprint TEXT,
    fixes JSONB,
    omissions JSONB,
    warnings JSONB,
    discrepancies JSONB,
    game_id_changes_applied JSONB
);

-- Anonymous query/visitor counts -- see engine/analytics.py. Unused: analytics
-- stays off unless ANALYTICS_ENABLED=true (design doc §1.6.9). A visitor is
-- approximated by a salted hash of their IP, never the raw address itself.
CREATE TABLE IF NOT EXISTS request_log (
    id BIGSERIAL PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    endpoint TEXT NOT NULL,
    visitor_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS request_log_occurred_at_idx ON request_log (occurred_at);
CREATE INDEX IF NOT EXISTS request_log_visitor_hash_idx ON request_log (visitor_hash);

"""The whole of Path C's validation on two local workbooks, shared by the
orchestrator, pipeline.manual_load and pipeline.dry_run so all three hold
files to exactly the same rules (design doc §2.5.3, §2.5.6):

  structure -> preprocess -> repair -> validate -> completeness -> content hash

Returns a Report; never touches the database or the network except through
the injected ESPN client.
"""

from dataclasses import dataclass, field
from datetime import date

from pipeline import completeness
from pipeline.fingerprint import content_hash
from pipeline.preprocessing import preprocess
from pipeline.repair import repair
from pipeline.validate import check_structure, validate

PASS = "pass"
BLOCKED = "blocked"   # core data -> outcome blocked_data
PENDING = "pending"   # schedule class -> outcome pending


@dataclass
class Report:
    status: str = PASS
    blocks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    fixes: list = field(default_factory=list)
    omissions: list = field(default_factory=list)
    discrepancies: list = field(default_factory=list)
    waived: list = field(default_factory=list)
    game_id_changes_applied: list = field(default_factory=list)
    game_id_changes_unmatched: list = field(default_factory=list)
    frames: dict | None = None
    content_hash: str | None = None
    latest_game_date: date | None = None
    trailing_dates: list = field(default_factory=list)
    espn_checked: bool = False
    games_matched: int = 0

    @property
    def espn_dependent(self) -> bool:
        """Does any block rest on ESPN's answer (the 7-day guard)? Then the
        block must be re-checked on later runs even with unchanged files."""
        return any(b.get("check") in completeness.ESPN_DEPENDENT_BLOCKS for b in self.blocks)

    def counts(self) -> dict:
        frames = self.frames or {}
        return {t: len(df) for t, df in frames.items()}


def run_checks(player_path, team_path, *, season: str, file_date: date, first_game_date: date,
               stored_game_ids=frozenset(), stored_loaded_through: date | None = None,
               game_id_changes=(), exceptions=(), espn_day=None) -> Report:
    """espn_day=None skips completeness (dry run without --with-espn only;
    the orchestrator and manual load always pass a client)."""
    report = Report()
    sheets, blocks = check_structure(player_path, team_path, season)
    if blocks:
        report.status, report.blocks = BLOCKED, blocks
        return report
    try:
        player = preprocess.preprocess_player_boxscore(player_path, sheets["player"])
        dnp = preprocess.preprocess_player_dnp(player_path, sheets["dnp"])
        team = preprocess.preprocess_team_boxscore(team_path, sheets["team"])
    except Exception as exc:
        report.status = BLOCKED
        report.blocks = [{"check": "preprocess_failed", "values": {"error": type(exc).__name__}}]
        return report

    player, dnp, team, report.fixes, report.omissions = repair(player, dnp, team)

    result = validate(
        player, dnp, team, season=season, file_date=file_date, first_game_date=first_game_date,
        stored_game_ids=stored_game_ids, stored_loaded_through=stored_loaded_through,
        game_id_changes=game_id_changes,
    )
    report.blocks, report.warnings = result.blocks, result.warnings
    report.game_id_changes_applied = result.game_id_changes_applied
    report.game_id_changes_unmatched = result.game_id_changes_unmatched
    report.latest_game_date, report.trailing_dates = result.latest_game_date, result.trailing_dates
    if result.blocked:
        report.status = BLOCKED
        return report

    if espn_day is not None:
        comp = completeness.check(
            espn_day, result.frames["team_boxscore"], season=season,
            first_game_date=first_game_date, file_date=file_date, exceptions=exceptions,
        )
        report.espn_checked, report.games_matched = True, comp.games_matched
        report.discrepancies, report.waived = comp.discrepancies, comp.waived
        if comp.blocks:
            report.blocks += comp.blocks
            report.status = BLOCKED
            return report
        if comp.pending:
            report.status = PENDING
            return report

    report.frames = result.frames
    report.content_hash = content_hash(result.frames)
    return report

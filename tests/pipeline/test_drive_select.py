import re
from datetime import date, datetime, timedelta, timezone

import pytest

from pipeline import drive

PATTERNS = {
    "player": re.compile(r"^(\d{2})-(\d{2})-(\d{4})-nba-season-player-feed\.xlsx$"),
    "team": re.compile(r"^(\d{2})-(\d{2})-(\d{4})-nba-season-team-feed\.xlsx$"),
}
T0 = datetime(2026, 12, 27, 5, 30, tzinfo=timezone.utc)


def f(name, minutes=0, md5="0" * 32):
    return drive.DriveFile(id=name, name=name, mime_type="application/octet-stream", md5=md5,
                           modified_time=T0 + timedelta(minutes=minutes), size=1)


def p(day, **kw):
    return f(f"{day}-2026-nba-season-player-feed.xlsx", **kw)


def t(day, **kw):
    return f(f"{day}-2026-nba-season-team-feed.xlsx", **kw)


def refused(listings, stored=None):
    with pytest.raises(drive.SelectionRefused) as exc:
        drive.select_pair(listings, PATTERNS, stored)
    return exc.value.reason


def test_pattern_and_newest_by_filename_date():
    # Newest by filename date, not modifiedTime.
    sel = drive.select_pair({"player": [p("12-27", minutes=0), p("12-26", minutes=60), f("notes.txt", -10)],
                             "team": [t("12-26"), t("12-27")]}, PATTERNS)
    assert sel.file_date == date(2026, 12, 27)
    assert sel.player.name.startswith("12-27") and sel.team.name.startswith("12-27")


def test_differing_newest_dates_never_fall_back_to_older_pair():
    listings = {"player": [p("12-27"), p("12-26")], "team": [t("12-26")]}
    assert refused(listings) == drive.DATES_DIFFER


def test_two_files_with_the_newest_date():
    dup = f("12-27-2026-nba-season-player-feed.xlsx", minutes=5)
    dup = drive.DriveFile("other-id", dup.name, dup.mime_type, dup.md5, dup.modified_time, 1)
    assert refused({"player": [p("12-27"), dup], "team": [t("12-27")]}) == drive.DUPLICATE_DATE


def test_older_duplicate_dates_are_irrelevant():
    old = p("12-25")
    old_dup = drive.DriveFile("x", old.name, None, "1" * 32, old.modified_time, 1)
    sel = drive.select_pair({"player": [p("12-27"), old, old_dup], "team": [t("12-27")]}, PATTERNS)
    assert sel.file_date == date(2026, 12, 27)


def test_unrecognized_file_modified_after_selected():
    listings = {"player": [p("12-27"), f("12-28-2026-nba-season-player-feed-v2.xlsx", minutes=30)],
                "team": [t("12-27")]}
    assert refused(listings) == drive.UNRECOGNIZED_NEWER_FILE


def test_unrecognized_file_modified_before_selected_is_ignored():
    listings = {"player": [p("12-27"), f("readme.pdf", minutes=-30)], "team": [t("12-27"), f("x", minutes=-1)]}
    assert drive.select_pair(listings, PATTERNS).file_date == date(2026, 12, 27)


def test_missing_md5():
    assert refused({"player": [p("12-27", md5=None)], "team": [t("12-27")]}) == drive.NO_MD5


def test_older_than_loaded():
    listings = {"player": [p("12-26")], "team": [t("12-26")]}
    assert refused(listings, stored=date(2026, 12, 27)) == drive.OLDER_THAN_LOADED
    assert drive.select_pair(listings, PATTERNS, date(2026, 12, 26)).file_date == date(2026, 12, 26)


def test_missing_folder_or_file():
    assert refused({"player": None, "team": [t("12-27")]}) == drive.FOLDER_MISSING
    assert refused({"player": [], "team": [t("12-27")]}) == drive.MISSING_FILE
    assert refused({"player": [f("other.xlsx")], "team": [t("12-27")]}) == drive.MISSING_FILE
    assert refused({"player": [p("02-30")], "team": [t("12-27")]}) == drive.MISSING_FILE  # not a real date


def test_md5_verification(tmp_path):
    path = tmp_path / "x.xlsx"
    path.write_bytes(b"hello")
    drive.verify_md5(path, "5D41402ABC4B2A76B9719D911017C592")
    with pytest.raises(drive.DriveError):
        drive.verify_md5(path, "0" * 32)


def test_metadata():
    meta = p("12-27").metadata()
    assert set(meta) == {"name", "md5", "drive_id", "modified_time"}


# --- Incomplete listings (independent review, finding 6) ---------------------

def _item(name, modified="2026-12-28T05:30:00Z"):
    return {"id": name, "name": name, "mimeType": "application/octet-stream", "md5Checksum": "1" * 32,
            "modifiedTime": modified, "size": "10"}


def test_collect_pages_joins_complete_pages():
    pages = {None: {"files": [_item("a")], "nextPageToken": "p2"}, "p2": {"files": [_item("b")]}}
    assert [f.name for f in drive.collect_pages(pages.__getitem__)] == ["a", "b"]


@pytest.mark.parametrize("bad_page", [None, "p2"])
def test_incomplete_listing_on_any_page_is_refused(bad_page):
    pages = {None: {"files": [_item("a")], "nextPageToken": "p2"}, "p2": {"files": [_item("b")]}}
    pages[bad_page]["incompleteSearch"] = True
    with pytest.raises(drive.DriveError, match="incomplete"):
        drive.collect_pages(pages.__getitem__)


class _FakeService:
    """Just enough of the Drive v3 client for list_folder()."""

    def __init__(self, pages):
        self.pages, self.list_kwargs = pages, []

    def files(self):
        return self

    def get(self, **kw):
        return self

    def list(self, **kw):
        self.list_kwargs.append(kw)
        self._next = self.pages[kw.get("pageToken")]
        return self

    def execute(self):
        return getattr(self, "_next", {"id": "folder"})


@pytest.fixture
def fake_google(monkeypatch):
    """googleapiclient is a pipeline-only dependency, absent here: stand in
    for the one name list_folder() imports."""
    import sys
    import types

    errors = types.ModuleType("googleapiclient.errors")
    errors.HttpError = type("HttpError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "googleapiclient", types.ModuleType("googleapiclient"))
    monkeypatch.setitem(sys.modules, "googleapiclient.errors", errors)


def test_list_folder_requests_incomplete_search_and_refuses_partial_results(fake_google):
    service = _FakeService({None: {"files": [_item("12-27-2026-nba-season-player-feed.xlsx")],
                                   "incompleteSearch": True}})
    with pytest.raises(drive.DriveError, match="incomplete"):
        drive.list_folder(service, "folder")
    assert "incompleteSearch" in service.list_kwargs[0]["fields"]
    assert service.list_kwargs[0]["supportsAllDrives"] and service.list_kwargs[0]["includeItemsFromAllDrives"]


def test_list_folder_complete_listing(fake_google):
    service = _FakeService({None: {"files": [_item("x.xlsx")], "incompleteSearch": False}})
    assert [f.name for f in drive.list_folder(service, "folder")] == ["x.xlsx"]


def test_incomplete_listing_makes_the_run_pending_and_selects_nothing():
    from pipeline import orchestrator
    from test_orchestrator import FakeDrive, make

    class Incomplete(FakeDrive):
        def list(self, kind):
            return drive.collect_pages(lambda token: {"files": [], "incompleteSearch": True})

    drv = Incomplete()
    deps, store, pings, check_calls = make(drv=drv)
    rec = orchestrator.run(deps)
    assert rec.outcome == "pending" and "incomplete" in rec.message
    assert drv.downloads == [] and check_calls == [] and pings == [] and rec.fingerprint is None

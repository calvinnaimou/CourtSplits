"""BigDataBall's Google Drive folders: list, pick the day's file pair,
download and verify it (design doc §2.5.2, "Strict Drive file selection").

select_pair() is pure and holds every selection rule. An older matching pair
must never hide missing or incomplete newer data, so each refusal is a typed
reason the orchestrator records as pending (infrastructure):

  folder_missing           a folder doesn't exist / isn't shared with us
  missing_file             a folder has no file matching the pattern
  duplicate_date           two matching files share the NEWEST date in one
                           folder (no tie-break by modifiedTime; older
                           duplicate dates are irrelevant and ignored)
  unrecognized_newer_file  a non-matching file was modified after the file
                           selected in that same folder (a renamed feed?)
  dates_differ             newest player date != newest team date; never
                           fall back to an older pair
  no_md5                   a selected file has no md5Checksum (not a binary
                           upload, e.g. a converted Google Sheet)
  older_than_loaded        the newest files are dated before the loaded ones

The Google client libraries are imported only inside the functions that use
them (requirements-pipeline.txt, not requirements.txt), so importing this
module -- and running the app or the test suite -- never needs them.
"""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from pipeline.config import FILE_KINDS, feed_date

SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
LIST_FIELDS = "nextPageToken, incompleteSearch, files(id, name, mimeType, md5Checksum, modifiedTime, size)"

FOLDER_MISSING = "folder_missing"
MISSING_FILE = "missing_file"
DUPLICATE_DATE = "duplicate_date"
UNRECOGNIZED_NEWER_FILE = "unrecognized_newer_file"
DATES_DIFFER = "dates_differ"
NO_MD5 = "no_md5"
OLDER_THAN_LOADED = "older_than_loaded"

# Before the season's first game date these mean "nothing expected yet"
# (design doc §2.5.2, L1); on or after it they are pending like the rest.
NOT_PUBLISHED_YET = {FOLDER_MISSING, MISSING_FILE}


class DriveError(Exception):
    """Drive unreachable, an incomplete listing, a failed download or an MD5
    mismatch -- all pending (infrastructure)."""


class SelectionRefused(Exception):
    def __init__(self, reason: str, detail: str):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class DriveFile:
    id: str | None
    name: str
    mime_type: str | None
    md5: str | None
    modified_time: datetime | None
    size: int | None

    @classmethod
    def from_api(cls, item: dict) -> "DriveFile":
        modified = item.get("modifiedTime")
        return cls(
            id=item.get("id"), name=item.get("name", ""), mime_type=item.get("mimeType"),
            md5=item.get("md5Checksum"),
            modified_time=datetime.fromisoformat(modified.replace("Z", "+00:00")) if modified else None,
            size=int(item["size"]) if item.get("size") is not None else None,
        )

    def metadata(self) -> dict:
        """What refresh_state.player_file / team_file record."""
        return {
            "name": self.name, "md5": self.md5, "drive_id": self.id,
            "modified_time": self.modified_time.isoformat() if self.modified_time else None,
        }


@dataclass(frozen=True)
class Selection:
    player: DriveFile
    team: DriveFile
    file_date: date


def _newest(kind: str, files: list, pattern) -> tuple:
    dated = [(feed_date(f.name, pattern), f) for f in files]
    matching = [(d, f) for d, f in dated if d is not None]
    if not matching:
        raise SelectionRefused(MISSING_FILE, f"no {kind} file matching the pattern")
    newest = max(d for d, _ in matching)
    chosen = [f for d, f in matching if d == newest]
    if len(chosen) > 1:
        raise SelectionRefused(DUPLICATE_DATE, f"{kind} files with the same date: {sorted(f.name for f in chosen)}")
    selected = chosen[0]
    newer_unknown = sorted(
        f.name for d, f in dated
        if d is None and f.modified_time and selected.modified_time and f.modified_time > selected.modified_time
    )
    if newer_unknown:
        raise SelectionRefused(
            UNRECOGNIZED_NEWER_FILE,
            f"{kind} folder has file(s) not matching the pattern, modified after {selected.name}: {newer_unknown}",
        )
    return newest, selected


def select_pair(listings: dict, patterns: dict, stored_file_date: date | None = None) -> Selection:
    """listings: {"player": [DriveFile] or None (folder missing), "team": ...}."""
    for kind in FILE_KINDS:
        if listings.get(kind) is None:
            raise SelectionRefused(FOLDER_MISSING, f"{kind} folder not found or not shared")
    picked = {kind: _newest(kind, listings[kind], patterns[kind]) for kind in FILE_KINDS}
    (player_date, player), (team_date, team) = picked["player"], picked["team"]
    if player_date != team_date:
        raise SelectionRefused(
            DATES_DIFFER, f"newest player file {player.name} and newest team file {team.name} have different dates",
        )
    for f in (player, team):
        if not f.md5:
            raise SelectionRefused(NO_MD5, f"{f.name} has no md5Checksum (not a binary upload)")
    if stored_file_date is not None and player_date < stored_file_date:
        raise SelectionRefused(
            OLDER_THAN_LOADED, f"newest Drive files ({player_date}) are older than the loaded data ({stored_file_date})",
        )
    return Selection(player=player, team=team, file_date=player_date)


def nothing_for_season(listings: dict, patterns: dict, first_game_date: date) -> bool:
    """Before opening night only: True if no folder holds a matching file
    dated on or after the season's first game date -- the folders are
    missing, empty, or still hold the previous season's feeds (e.g. the
    folder-ID secrets haven't been switched yet). Nothing of this season can
    be expected, so it isn't an alarm. From opening night on this is never
    consulted, and a previous-season file is selected and rejected as
    wrong_season like any other."""
    for kind in FILE_KINDS:
        for f in listings.get(kind) or []:
            d = feed_date(f.name, patterns[kind])
            if d is not None and d >= first_game_date:
                return False
    return True


# --- Google API (only exercised with real credentials) ----------------------

def build_service(service_account_json: str):
    import json

    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    credentials = service_account.Credentials.from_service_account_info(
        json.loads(service_account_json), scopes=SCOPES,
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def list_folder(service, folder_id: str) -> list | None:
    """The folder's files, or None if the folder doesn't exist / isn't shared
    with the service account. Raises DriveError if Drive can't be reached."""
    from googleapiclient.errors import HttpError

    try:
        service.files().get(fileId=folder_id, fields="id", supportsAllDrives=True).execute()
    except HttpError as exc:
        if exc.resp.status == 404:
            return None
        raise DriveError(f"Drive folder lookup failed (HTTP {exc.resp.status})") from None
    except Exception as exc:
        raise DriveError(f"Drive unreachable ({type(exc).__name__})") from None
    def fetch_page(token):
        try:
            return service.files().list(
                q=f"'{folder_id}' in parents and trashed = false", fields=LIST_FIELDS, pageSize=1000,
                pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True, spaces="drive",
            ).execute()
        except Exception as exc:
            raise DriveError(f"Drive listing failed ({type(exc).__name__})") from None

    return collect_pages(fetch_page)


def collect_pages(fetch_page) -> list:
    """Every file across the listing's pages. Drive sets incompleteSearch when
    it couldn't search everything; a partial listing could hide the newest
    file, so it's refused (pending) and nothing is selected from it."""
    files, token = [], None
    while True:
        response = fetch_page(token)
        if response.get("incompleteSearch"):
            raise DriveError("Drive returned an incomplete listing")
        files += [DriveFile.from_api(item) for item in response.get("files", [])]
        token = response.get("nextPageToken")
        if not token:
            return files


def verify_md5(path: Path, expected: str) -> None:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != (expected or "").lower():
        raise DriveError(f"MD5 mismatch for {path.name}")


def download(service, f: DriveFile, dest_dir: Path) -> Path:
    from googleapiclient.http import MediaIoBaseDownload

    path = Path(dest_dir) / Path(f.name).name
    try:
        request = service.files().get_media(fileId=f.id, supportsAllDrives=True)
        with open(path, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request, chunksize=8 << 20)
            done = False
            while not done:
                _, done = downloader.next_chunk(num_retries=3)
    except Exception as exc:
        raise DriveError(f"download of {f.name} failed ({type(exc).__name__})") from None
    verify_md5(path, f.md5)
    return path

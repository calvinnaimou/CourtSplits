"""Only the current head of main may write (design doc §2.5.2, revision 3 H2).

A re-run of an old workflow run executes that run's old code, and a commit
can land on main mid-run; either way, a run whose commit isn't the head of
main writes nothing (outcome "stale_revision"). The manual load script
applies the same rule to the local checkout.
"""

import http.client
import subprocess
import urllib.error
import urllib.request


class RevisionError(Exception):
    """The head of main couldn't be determined (treated as pending), or the
    local checkout isn't fit to load from (manual script refuses)."""


class StaleCheckout(RevisionError):
    """Manual load: the checkout is definitely not the head of main (HEAD !=
    origin/main after a successful fetch, or uncommitted changes). Mid-run,
    the orchestrator treats this exactly like a stale workflow commit."""


class GitUnavailable(RevisionError):
    """Manual load: git itself failed (e.g. the fetch couldn't reach origin),
    so whether the checkout is current is unknown."""


def head_of_main(repository: str, token: str | None, opener=urllib.request.urlopen) -> str:
    """SHA of main's head from the GitHub API. Raises RevisionError on any
    failure, which the orchestrator turns into pending (infrastructure)."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/commits/main",
        headers={"Accept": "application/vnd.github.sha", "User-Agent": "courtsplits-pipeline",
                 "X-GitHub-Api-Version": "2022-11-28",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with opener(request, timeout=15) as response:
            body = response.read().decode().strip()
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError,
            UnicodeDecodeError) as exc:
        raise RevisionError(f"could not read the head of main: {exc}") from None
    if not (len(body) == 40 and all(c in "0123456789abcdef" for c in body)):
        raise RevisionError("unexpected response for the head of main")
    return body


def is_current(own_sha: str, head_sha: str) -> bool:
    return bool(own_sha) and own_sha.lower() == head_sha.lower()


def _git(repo_dir, *args, run=subprocess.run) -> str:
    try:
        result = run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True)
    except OSError as exc:  # git not installed / not runnable
        raise GitUnavailable(f"git {' '.join(args)} could not run ({type(exc).__name__})") from None
    if result.returncode != 0:
        raise GitUnavailable(f"git {' '.join(args)} failed: {result.stderr.strip()[:200]}")
    return result.stdout.strip()


def check_local_checkout(repo_dir, run=subprocess.run) -> str:
    """For the manual load: fetch, then require a clean working tree whose
    HEAD is exactly origin/main. Returns that SHA. Raises GitUnavailable if
    git fails (the answer is unknown) and StaleCheckout if the checkout is
    definitely not fit to load from."""
    _git(repo_dir, "fetch", "--quiet", "origin", "main", run=run)
    if _git(repo_dir, "status", "--porcelain", run=run):
        raise StaleCheckout("the working tree has uncommitted changes; commit or stash them first")
    head = _git(repo_dir, "rev-parse", "HEAD", run=run)
    origin = _git(repo_dir, "rev-parse", "origin/main", run=run)
    if head != origin:
        raise StaleCheckout(f"HEAD {head[:7]} is not origin/main {origin[:7]}; check out the head of main")
    return head

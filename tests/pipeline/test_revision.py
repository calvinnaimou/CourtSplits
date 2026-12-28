import subprocess
import urllib.error

import pytest

from pipeline.revision import RevisionError, check_local_checkout, head_of_main, is_current

SHA = "c169627" + "0" * 33


class _Resp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_head_of_main_parses_sha_and_sends_headers():
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["accept"], seen["auth"] = req.full_url, req.get_header("Accept"), req.get_header("Authorization")
        return _Resp(SHA.encode() + b"\n")

    assert head_of_main("owner/repo", "tok", opener=opener) == SHA
    assert seen["url"].endswith("/repos/owner/repo/commits/main")
    assert seen["accept"] == "application/vnd.github.sha"
    assert seen["auth"] == "Bearer tok"


def test_head_of_main_failures_raise():
    def down(req, timeout):
        raise urllib.error.URLError("unreachable")

    with pytest.raises(RevisionError):
        head_of_main("owner/repo", "tok", opener=down)
    with pytest.raises(RevisionError):
        head_of_main("owner/repo", "tok", opener=lambda req, timeout: _Resp(b"<html>"))


def test_is_current():
    assert is_current(SHA, SHA) and is_current(SHA.upper(), SHA)
    assert not is_current(SHA, "d" * 40)
    assert not is_current("", SHA)


def _fake_git(status="", head=SHA, origin=SHA, fetch_ok=True):
    def run(args, **kwargs):
        cmd = args[args.index("-C") + 2:] if "-C" in args else args[1:]
        if cmd[0] == "fetch":
            return subprocess.CompletedProcess(args, 0 if fetch_ok else 1, "", "network down")
        if cmd[0] == "status":
            return subprocess.CompletedProcess(args, 0, status, "")
        if cmd[:2] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, head + "\n", "")
        if cmd[:2] == ["rev-parse", "origin/main"]:
            return subprocess.CompletedProcess(args, 0, origin + "\n", "")
        raise AssertionError(cmd)
    return run


def test_local_checkout_rules(tmp_path):
    assert check_local_checkout(tmp_path, run=_fake_git()) == SHA
    for bad in (_fake_git(status=" M engine/data.py\n"), _fake_git(origin="d" * 40), _fake_git(head="d" * 40),
                _fake_git(fetch_ok=False)):
        with pytest.raises(RevisionError):
            check_local_checkout(tmp_path, run=bad)


def test_head_of_main_truncated_or_garbled_response_raises_revision_error():
    """Independent review, finding 4: http.client errors (not OSError
    subclasses) become RevisionError -> pending, not an unexpected error."""
    import http.client

    class Truncated(_Resp):
        def read(self):
            raise http.client.IncompleteRead(b"c1696")

    def bad_status(req, timeout):
        raise http.client.BadStatusLine("garbage")

    with pytest.raises(RevisionError):
        head_of_main("owner/repo", "tok", opener=lambda req, timeout: Truncated(b""))
    with pytest.raises(RevisionError):
        head_of_main("owner/repo", "tok", opener=bad_status)

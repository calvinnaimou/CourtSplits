from datetime import date, datetime, timezone

from pipeline.timeutil import date_range, now_eastern, today_eastern, yesterday_eastern


def at(*args):
    return lambda: datetime(*args, tzinfo=timezone.utc)


def test_yesterday_around_midnight_utc():
    # 03:30 UTC on Jan 15 is still Jan 14 in New York (EST, UTC-5).
    assert today_eastern(at(2027, 1, 15, 3, 30)) == date(2027, 1, 14)
    assert yesterday_eastern(at(2027, 1, 15, 3, 30)) == date(2027, 1, 13)
    assert yesterday_eastern(at(2027, 1, 15, 5, 30)) == date(2027, 1, 14)


def test_spring_forward():
    # DST starts 2027-03-14 at 2am local. 04:30 UTC is 23:30 EST on the 13th.
    assert today_eastern(at(2027, 3, 14, 4, 30)) == date(2027, 3, 13)
    # 07:30 UTC on the 14th is 03:30 EDT, after the jump.
    assert now_eastern(at(2027, 3, 14, 7, 30)).utcoffset().total_seconds() == -4 * 3600
    assert yesterday_eastern(at(2027, 3, 14, 9, 30)) == date(2027, 3, 13)


def test_fall_back():
    # DST ends 2026-11-01 at 2am local. 03:30 UTC is 23:30 EDT on Oct 31.
    assert today_eastern(at(2026, 11, 1, 3, 30)) == date(2026, 10, 31)
    assert now_eastern(at(2026, 11, 1, 7, 30)).utcoffset().total_seconds() == -5 * 3600
    assert yesterday_eastern(at(2026, 11, 1, 9, 30)) == date(2026, 10, 31)


def test_date_range_inclusive_and_empty():
    assert list(date_range(date(2026, 12, 30), date(2027, 1, 1))) == [
        date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 1)]
    assert list(date_range(date(2027, 1, 2), date(2027, 1, 1))) == []

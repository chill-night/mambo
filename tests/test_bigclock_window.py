import datetime as dt

from src.bot.tasks import _in_ring_window


def _utc(hour, minute=0):
    return dt.datetime(2026, 1, 1, hour, minute, tzinfo=dt.timezone.utc).timestamp()


def test_ring_window_boundaries():
    assert not _in_ring_window(_utc(13))      # 21:00 KL — before window
    assert _in_ring_window(_utc(14))          # 22:00 KL — start, inclusive
    assert _in_ring_window(_utc(16))          # 00:00 KL — midnight rollover
    assert _in_ring_window(_utc(20, 59))      # 04:59 KL — last minute in window
    assert not _in_ring_window(_utc(21))      # 05:00 KL — end, exclusive
    assert not _in_ring_window(_utc(4))       # 12:00 KL — midday

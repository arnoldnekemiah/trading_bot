import fakeredis

from bot import bus as bus_mod
from bot.bus import Bus


def test_pending_approvals_does_not_remove_expired_ids(monkeypatch):
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.put_approval("sig1", {"signal_id": "sig1", "symbol": "EURUSD"}, ttl_s=10)
    assert [a["signal_id"] for a in bus.pending_approvals()] == ["sig1"]
    assert bus.expired_approval_ids() == []
    real = bus_mod.time.time
    monkeypatch.setattr(bus_mod.time, "time", lambda: real() + 20)
    assert bus.pending_approvals() == []  # a poll after the window hides it ...
    assert bus.expired_approval_ids() == ["sig1"]  # ... but leaves it for the bot to mark expired, once
    assert bus.expired_approval_ids() == []


def test_take_approval_is_atomic():
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.put_approval("sig1", {"signal_id": "sig1"}, ttl_s=10)
    assert bus.take_approval("sig1")["signal_id"] == "sig1"
    assert bus.take_approval("sig1") is None and bus.pending_approvals() == []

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


def test_events_are_kept_in_a_stream_for_consumers_that_were_away():
    from bot.bus import Ack, Command, CommandType, EventType

    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    bus.publish_event(EventType.ALERT, {"title": "before the consumer existed"})
    assert bus.read_events("telegram") == []  # a new consumer starts at the end: no replay of old events
    bus.publish_event(EventType.TRADE_OPENED, {"symbol": "EURUSD"})
    bus.publish_event(EventType.STATE, {"mode": "auto"})  # the 1 s pulse stays out of the stream
    bus.publish_event(EventType.APPROVAL_REQUEST, {"signal_id": "s1"})
    got = bus.read_events("telegram")
    assert [e["type"] for _, e in got] == ["trade_opened", "approval_request"]
    assert bus.read_events("telegram") == got  # not advanced until the consumer says so (at-least-once)
    bus.set_events_cursor("telegram", got[0][0])
    assert [e["type"] for _, e in bus.read_events("telegram")] == ["approval_request"]
    assert bus.for_account(2).read_events("telegram") == []  # namespaced per account

    cmd = Command(CommandType.PING)
    bus.ack(Ack(cmd.id, True, "pong"))  # the bot answered, but after the sender stopped listening
    assert bus.late_ack(cmd.id).message == "pong"
    assert bus.send_command(cmd, timeout=0.05).ok  # a timed-out wait still finds the stored answer
    assert bus.late_ack("unknown") is None


def test_the_telegram_bot_name_is_shared_by_every_account():
    owner = Bus(fakeredis.FakeRedis(decode_responses=True))
    assert owner.read_telegram_bot() is None
    owner.write_telegram_bot("neketrader_bot")
    assert owner.for_account(2).read_telegram_bot() == "neketrader_bot" == owner.central().read_telegram_bot()

"""PDF reports: period report from the database, API download, end-of-session report."""

from datetime import timedelta

import fakeredis
from pypdf import PdfReader

from bot.bus import Bus
from bot.domain import utcnow
from bot.engine import Engine
from bot.mt5_client import MT5Client
from bot.reporting.live import period_report
from bot.strategies import STRATEGIES
from db.repo import Repo


def seeded_repo() -> Repo:
    repo = Repo("sqlite://")
    repo.create_all()
    now = utcnow()
    for k, (kind, r) in enumerate([("live", 2.0), ("live", -1.0), ("paper", 1.5), ("paper", -1.0)]):
        tid = repo.open_trade(kind=kind, signal_id=None, strategy="order_block", config_version=1, symbol="XAUUSD",
                              side="buy", magic=1, position_ticket=100 + k, volume=0.1,
                              open_time=now - timedelta(hours=5 - k), open_price=2400.0, requested_price=2400.0,
                              sl=2390.0, tp=2420.0, initial_sl=2390.0, expires_at=None, spread_at_entry=20.0,
                              slippage_points=1.0)
        repo.close_trade(tid, close_time=now - timedelta(hours=4 - k), close_price=2400 + 10 * r,
                         close_reason="tp" if r > 0 else "sl", profit=100 * r if kind == "live" else None,
                         commission=0.0 if kind == "live" else None, swap=0.0 if kind == "live" else None,
                         r_multiple=r)
    repo.add_equity(balance=10_000, equity=10_000, margin=0, free_margin=10_000, open_positions=0, mode="watch",
                    time=now - timedelta(hours=6))
    return repo


def text_of(pdf: bytes) -> str:
    import io

    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def test_period_report_has_live_and_paper_sections():
    repo = seeded_repo()
    now = utcnow()
    pdf = period_report(repo, now - timedelta(days=1), now, "Performance report")
    assert pdf[:4] == b"%PDF"
    txt = text_of(pdf)
    assert "Live trades (the bot's own)" in txt and "Paper trades" in txt and "order_block" in txt


def test_period_report_without_trades():
    repo = Repo("sqlite://")
    repo.create_all()
    now = utcnow()
    assert "No closed trades" in text_of(period_report(repo, now - timedelta(days=1), now, "Empty"))


def test_engine_end_session_writes_pdf_and_announces(settings, broker, tmp_path):
    repo = seeded_repo()
    bus = Bus(fakeredis.FakeRedis(decode_responses=True))
    eng = Engine(settings.model_copy(update={"reports_dir": tmp_path / "reports"}),
                 MT5Client(broker, sleep=lambda s: None), repo, bus, order_sleep=lambda s: None)
    eng.boot(connect_attempts=1)
    assert set(eng.strat_cfgs) == set(STRATEGIES)  # all four engines load from config
    ps = bus.r.pubsub(ignore_subscribe_messages=True)
    ps.subscribe("bot:events")
    eng.session_start = utcnow() - timedelta(days=1)
    path = eng.end_session()
    assert path is not None and path.exists() and path.read_bytes()[:4] == b"%PDF"
    events = []
    for _ in range(20):
        m = ps.get_message(timeout=0.05)
        if m:
            events.append(m["data"])
    assert any('"session_ended"' in e for e in events)

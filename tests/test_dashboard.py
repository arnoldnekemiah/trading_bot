"""Dashboard table builders and symbol choices (pure; the Streamlit pages are thin wrappers around them)."""

from dashboard import tables
from dashboard.charts import SYMBOL_ORDER, symbol_color


def test_signals_frame_and_errors_frame():
    rows = [{"id": "abc", "created_at": "2026-10-20T07:15:00+00:00", "strategy": "order_block", "symbol": "XAUUSD",
             "side": "buy", "entry": 4100.5, "sl": 4090.0, "tp": 4120.0, "mode": "auto", "status": "blocked",
             "status_reason": "spread 350 pts > max 300", "decided_by": None, "timeframe": "M15"},
            {"id": "def", "created_at": "2026-10-20T08:15:00+00:00", "strategy": "order_block", "symbol": "XAUUSD",
             "side": "sell", "entry": 4105.0, "sl": 4115.0, "tp": 4085.0, "mode": "auto", "status": "filled",
             "status_reason": "ticket 42", "decided_by": "bot"}]
    df = tables.signals_frame(rows)
    assert list(df.columns) == tables.SIGNAL_COLUMNS and len(df) == 2
    assert df["created_at"].iloc[0] == "2026-10-20 10:15:00 EAT"  # Kampala time
    assert tables.status_counts(rows) == {"blocked": 1, "filled": 1}
    assert list(tables.signals_frame([]).columns) == tables.SIGNAL_COLUMNS
    err = tables.errors_frame([{"id": 1, "time": "2026-10-20T11:56:24+00:00", "component": "mt5",
                                "message": "IPC send failed", "details": {"signal_id": "abc"}}])
    assert err["details"].iloc[0] == '{"signal_id": "abc"}' and err["time"].iloc[0].endswith("EAT")
    modes = tables.mode_changes_frame([{"time": "2026-10-20T11:56:25+00:00", "from_mode": "auto", "to_mode": "off",
                                        "actor": "system", "source": "bot", "reason": "MT5 connection or login lost"}])
    assert modes.iloc[0]["to_mode"] == "off" and "lost" in modes.iloc[0]["reason"]
    ref = tables.refusals_frame([{"time": "2026-10-19T10:01:30+00:00", "actor": "owner", "source": "telegram",
                                  "action": "mode_change_refused",
                                  "details": {"to": "approve", "why": "Algo Trading is disabled"}}])
    assert ref.iloc[0]["to"] == "approve" and "Algo Trading" in ref.iloc[0]["why"]


def test_symbol_choices_include_configured_symbols():
    cfgs = [{"name": "order_block", "data": {"symbols": ["XAUUSD", "GBPUSD"]}},
            {"name": "quiet_range", "data": {"symbols": []}}, None]
    choices = tables.symbol_choices(cfgs)
    assert choices[: len(SYMBOL_ORDER)] == SYMBOL_ORDER and "XAUUSD" in choices and len(set(choices)) == len(choices)
    assert tables.symbol_choices([{"data": {"symbols": ["XAGUSD"]}}])[-1] == "XAGUSD"
    assert symbol_color("XAUUSD") != symbol_color("EURUSD")

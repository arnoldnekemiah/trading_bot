"""Pure table builders for the dashboard pages (no Streamlit import, so they are unit-tested)."""

from __future__ import annotations

import json

import pandas as pd

from dashboard import fmt
from dashboard.charts import SYMBOL_ORDER

SIGNAL_COLUMNS = ["created_at", "strategy", "symbol", "side", "entry", "sl", "tp", "mode", "status", "status_reason",
                  "decided_by", "id"]
ERROR_COLUMNS = ["time", "component", "message", "details"]
MODE_COLUMNS = ["time", "from_mode", "to_mode", "actor", "source", "reason"]
REFUSAL_COLUMNS = ["time", "actor", "source", "to", "why"]


def _frame(rows: list[dict], columns: list[str], time_cols: tuple[str, ...]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=columns)
    df = pd.DataFrame(rows)
    for c in time_cols:
        if c in df:
            df[c] = df[c].map(lambda t: fmt.local(t) if t else "-")
    for c in columns:
        if c not in df:
            df[c] = None
    return df[columns]


def signals_frame(rows: list[dict]) -> pd.DataFrame:
    """Signals newest first with what the bot did with each one (status) and why (status_reason)."""
    return _frame(rows, SIGNAL_COLUMNS, ("created_at",))


def errors_frame(rows: list[dict]) -> pd.DataFrame:
    df = _frame(rows, ERROR_COLUMNS, ("time",))
    if len(df):
        df["details"] = df["details"].map(lambda d: json.dumps(d, default=str) if d else "")
    return df


def mode_changes_frame(rows: list[dict]) -> pd.DataFrame:
    return _frame(rows, MODE_COLUMNS, ("time",))


def refusals_frame(audit_rows: list[dict]) -> pd.DataFrame:
    """Audit rows of action mode_change_refused: who asked for which mode and why the bot said no."""
    rows = [{"time": r.get("time"), "actor": r.get("actor"), "source": r.get("source"),
             "to": (r.get("details") or {}).get("to"), "why": (r.get("details") or {}).get("why")}
            for r in audit_rows]
    return _frame(rows, REFUSAL_COLUMNS, ("time",))


def status_counts(rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        out[r.get("status", "?")] = out.get(r.get("status", "?"), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def symbol_choices(configs: list[dict]) -> list[str]:
    """The fixed symbol order plus every symbol some strategy config lists (e.g. XAUUSD), each once."""
    extra = set()
    for cfg in configs:
        for s in ((cfg or {}).get("data") or {}).get("symbols") or []:
            extra.add(str(s))
    return [*SYMBOL_ORDER, *sorted(extra - set(SYMBOL_ORDER))]

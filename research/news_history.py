"""Historical high-impact news for backtests (FR-47): the scheduled releases the live news guard would have paused
for, as config/news.csv rows (time_utc,currency,impact,title), so the lab can apply the same +-30 minute blackout.

    .venv/bin/python -m research.news_history [--start 2023-01-01] [--end 2026-12-31] \\
        [--out research/data/news/history.csv]

APPROXIMATE, and a LOWER bound of the live filter: there is no free archive of the Forex Factory calendar, so the
file holds the releases whose dates follow a public schedule: US Non-Farm Payrolls (first Friday, 08:30 New York),
the FOMC, ECB and Bank of England rate decisions (dates below, from the banks' published calendars; the owner can
correct or extend the table and re-run). US CPI, PMIs, GDP and the other high-impact events of the live calendar
are NOT in it. The lab's report shows results with and without this filter so the gap is visible.
"""

from __future__ import annotations

import argparse
import csv
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bot.config import PROJECT_ROOT
from bot.news import NewsEvent

HISTORY = PROJECT_ROOT / "research" / "data" / "news" / "history.csv"

NY, BERLIN, LONDON = ZoneInfo("America/New_York"), ZoneInfo("Europe/Berlin"), ZoneInfo("Europe/London")

# Rate decision dates (local decision time: FOMC 14:00 New York, ECB 14:15 Frankfurt, BoE 12:00 London).
# 2026 dates are the banks' announced schedules; verify against the calendar before trusting a single day.
FOMC = {
    2023: ["02-01", "03-22", "05-03", "06-14", "07-26", "09-20", "11-01", "12-13"],
    2024: ["01-31", "03-20", "05-01", "06-12", "07-31", "09-18", "11-07", "12-18"],
    2025: ["01-29", "03-19", "05-07", "06-18", "07-30", "09-17", "10-29", "12-10"],
    2026: ["01-28", "03-18", "04-29", "06-17", "07-29", "09-16", "10-28", "12-09"],
}
ECB = {
    2023: ["02-02", "03-16", "05-04", "06-15", "07-27", "09-14", "10-26", "12-14"],
    2024: ["01-25", "03-07", "04-11", "06-06", "07-18", "09-12", "10-17", "12-12"],
    2025: ["01-30", "03-06", "04-17", "06-05", "07-24", "09-11", "10-30", "12-18"],
    2026: ["02-05", "03-19", "04-30", "06-11", "07-23", "09-10", "10-29", "12-17"],
}
BOE = {
    2023: ["02-02", "03-23", "05-11", "06-22", "08-03", "09-21", "11-02", "12-14"],
    2024: ["02-01", "03-21", "05-09", "06-20", "08-01", "09-19", "11-07", "12-19"],
    2025: ["02-06", "03-20", "05-08", "06-19", "08-07", "09-18", "11-06", "12-18"],
    2026: ["02-05", "03-19", "04-30", "06-18", "07-30", "09-17", "11-05", "12-17"],
}


def _at(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).astimezone(UTC)


def nfp_dates(start: date, end: date) -> list[date]:
    """US Non-Farm Payrolls: the first Friday of each month (the BLS moves a few releases by a week; approximate)."""
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        first_friday = d + timedelta(days=(4 - d.weekday()) % 7)
        if start <= first_friday <= end:
            out.append(first_friday)
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def build_history(start: date, end: date) -> list[NewsEvent]:
    events = [NewsEvent(_at(d, 8, 30, NY), "USD", "high", "Non-Farm Employment Change") for d in nfp_dates(start, end)]
    for table, cur, hour, minute, tz, title in ((FOMC, "USD", 14, 0, NY, "FOMC rate decision"),
                                                (ECB, "EUR", 14, 15, BERLIN, "ECB rate decision"),
                                                (BOE, "GBP", 12, 0, LONDON, "BoE rate decision")):
        for year, days in table.items():
            for md in days:
                d = date(year, int(md[:2]), int(md[3:]))
                if start <= d <= end:
                    events.append(NewsEvent(_at(d, hour, minute, tz), cur, "high", title))
    return sorted(events, key=lambda e: e.time)


def write_history(path: Path, events: list[NewsEvent]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "currency", "impact", "title"])
        for e in events:
            w.writerow([e.time.strftime("%Y-%m-%d %H:%M"), e.currency, e.impact, e.title])
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=date.fromisoformat, default=date(2023, 1, 1))
    ap.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 31))
    ap.add_argument("--out", type=Path, default=HISTORY)
    args = ap.parse_args()
    events = build_history(args.start, args.end)
    print(f"{len(events)} scheduled high-impact events {args.start} -> {args.end} written to "
          f"{write_history(args.out, events)} (approximate: NFP, FOMC, ECB, BoE only)")


if __name__ == "__main__":
    main()

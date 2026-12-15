#!/usr/bin/env python3
"""Friday-night recap of next week's major US macro events, market hours, and open-lot earnings.

Pulls scheduled US releases (FOMC, CPI, PPI, Nonfarm Payrolls, PCE, GDP, Retail
Sales, Jobless Claims, JOLTS, Treasury auctions) from the public agency-schedule
JSON feed (BLS, BEA, Census, Federal Reserve, DOL, Treasury), adds deterministic
NYSE holidays / early closes and monthly/quarterly OPEX, and flags any open
paper-book tickers reporting earnings that week.

Delivery: posts to Slack via ``SCREENER_SLACK_WEBHOOK`` (or ``SLACK_WEBHOOK_URL``),
matching ``scripts/alert_new_signals.py``. Use ``--print`` to preview without posting.

  python3 scripts/weekly_macro_recap.py --print
  python3 scripts/weekly_macro_recap.py --this-week --print
  python3 scripts/weekly_macro_recap.py --start 2026-12-21 --end 2026-12-25 --print
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output"
PAPER_BOOK_PATH = OUTPUT / "paper_book.json"

CALENDAR_API = "https://xoomar.com/api/markets/calendar"
CHICAGO = ZoneInfo("America/Chicago")
EASTERN = ZoneInfo("America/New_York")

# Events we always treat as headline macro movers even if the upstream feed tags them "med".
HEADLINE_KEYWORDS = (
    "fomc",
    "cpi",
    "consumer price",
    "pce",
    "personal income and outlays",
    "nonfarm payroll",
    "employment situation",
    "gdp",
    "ppi",
    "producer price",
    "retail sales",
    "jolts",
)

RISK_NOTE_KEYWORDS = ("fomc", "cpi", "consumer price", "pce", "nonfarm payroll", "employment situation")


def next_week_window(as_of: date) -> tuple[date, date]:
    """Return the upcoming Monday..Friday calendar week strictly after ``as_of``."""
    days_to_monday = 7 - as_of.weekday()
    monday = as_of + timedelta(days=days_to_monday)
    return monday, monday + timedelta(days=4)


def this_week_window(as_of: date) -> tuple[date, date]:
    """Return Monday..Friday of the calendar week containing ``as_of``."""
    monday = as_of - timedelta(days=as_of.weekday())
    return monday, monday + timedelta(days=4)


def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian Easter algorithm (valid for any Gregorian year)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month, day = divmod(h + el - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(d: date) -> date:
    """NYSE observed holiday rule: Sat -> Fri, Sun -> Mon."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def nyse_holidays(year: int) -> dict[date, str]:
    """Major NYSE full-day holiday closures for ``year``."""
    out: dict[date, str] = {}
    for y in (year - 1, year, year + 1):
        out[_observed(date(y, 1, 1))] = "New Year's Day (NYSE closed)"
    out[_nth_weekday(year, 1, 0, 3)] = "MLK Jr. Day (NYSE closed)"
    out[_nth_weekday(year, 2, 0, 3)] = "Presidents' Day (NYSE closed)"
    out[_easter_sunday(year) - timedelta(days=2)] = "Good Friday (NYSE closed)"
    out[_last_weekday(year, 5, 0)] = "Memorial Day (NYSE closed)"
    out[_observed(date(year, 6, 19))] = "Juneteenth (NYSE closed)"
    out[_observed(date(year, 7, 4))] = "Independence Day (NYSE closed)"
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day (NYSE closed)"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day (NYSE closed)"
    out[_observed(date(year, 12, 25))] = "Christmas Day (NYSE closed)"
    return {d: name for d, name in out.items() if d.year == year}


def nyse_early_closes(year: int) -> dict[date, str]:
    """Standard NYSE 1:00 PM ET (12:00 PM CT) early-close days for ``year``."""
    holidays = nyse_holidays(year)
    out: dict[date, str] = {}
    for cand, label in (
        (date(year, 7, 3), "NYSE early close (12:00 PM CT / 1:00 PM ET, pre-July 4)"),
        (_nth_weekday(year, 11, 3, 4) + timedelta(days=1), "NYSE early close (12:00 PM CT / 1:00 PM ET, day after Thanksgiving)"),
        (date(year, 12, 24), "NYSE early close (12:00 PM CT / 1:00 PM ET, Christmas Eve)"),
    ):
        if cand.weekday() < 5 and cand not in holidays:
            out[cand] = label
    return out


def market_structure_events(start: date, end: date) -> list[dict[str, Any]]:
    """Deterministic holidays, early closes, and monthly/quarterly OPEX in ``[start, end]``."""
    years = range(start.year, end.year + 1)
    holidays: dict[date, str] = {}
    early: dict[date, str] = {}
    for y in years:
        holidays.update(nyse_holidays(y))
        early.update(nyse_early_closes(y))

    events: list[dict[str, Any]] = []
    cur = start
    while cur <= end:
        if cur in holidays:
            events.append(
                {
                    "date": cur,
                    "sort_ts": f"{cur.isoformat()}T00:00:00+00:00",
                    "time_ct": "All day",
                    "name": holidays[cur],
                    "importance": "high",
                    "source": "NYSE",
                    "previous": None,
                    "period": None,
                }
            )
        elif cur in early:
            events.append(
                {
                    "date": cur,
                    "sort_ts": f"{cur.isoformat()}T18:00:00+00:00",
                    "time_ct": "12:00 PM CT",
                    "name": early[cur],
                    "importance": "high",
                    "source": "NYSE",
                    "previous": None,
                    "period": None,
                }
            )
        # Third Friday of the month = monthly OPEX (Mar/Jun/Sep/Dec = Quad Witching).
        if cur.weekday() == 4 and 15 <= cur.day <= 21:
            is_quad = cur.month in (3, 6, 9, 12)
            label = "Quarterly Quadruple Witching (OPEX)" if is_quad else "Monthly Options Expiration (OPEX)"
            events.append(
                {
                    "date": cur,
                    "sort_ts": f"{cur.isoformat()}T00:00:00+00:00",
                    "time_ct": "All day",
                    "name": label,
                    "importance": "high" if is_quad else "med",
                    "source": "Market",
                    "previous": None,
                    "period": None,
                }
            )
        cur += timedelta(days=1)
    return events


def _parse_utc_iso(raw: str) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def normalize_api_events(rows: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """Convert raw calendar API rows into normalized local-time event dicts in ``[start, end]``."""
    out: list[dict[str, Any]] = []
    for row in rows:
        dt_utc = _parse_utc_iso(str(row.get("scheduledAt") or ""))
        if dt_utc is None:
            continue
        dt_ct = dt_utc.astimezone(CHICAGO)
        dt_et = dt_utc.astimezone(EASTERN)
        ev_date = dt_ct.date()
        if ev_date < start or ev_date > end:
            continue
        name = str(row.get("eventName") or "").strip()
        if not name:
            continue
        imp = str(row.get("importance") or "low").strip().lower()
        low_name = name.lower()
        if any(k in low_name for k in HEADLINE_KEYWORDS):
            imp = "high"
        time_ct = f"{dt_ct.strftime('%-I:%M %p')} CT ({dt_et.strftime('%-I:%M %p')} ET)"
        prev = row.get("previous")
        unit = row.get("unit")
        prev_str = None
        if prev not in (None, ""):
            try:
                num = f"{float(prev):g}"
            except (TypeError, ValueError):
                num = str(prev)
            prev_str = f"{num} {unit}".strip() if unit else num
        out.append(
            {
                "date": ev_date,
                "sort_ts": dt_utc.isoformat(),
                "time_ct": time_ct,
                "name": name,
                "importance": imp,
                "source": str(row.get("source") or "").upper() or "US",
                "previous": prev_str,
                "period": row.get("periodLabel") or None,
            }
        )
    return out


def fetch_macro_events(start: date, end: date, *, timeout: int = 15) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch scheduled US macro releases for ``[start, end]``. Returns ``(events, warning)``."""
    params = {"from": start.isoformat(), "to": end.isoformat()}
    try:
        resp = requests.get(CALENDAR_API, params=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001 — degrade gracefully to market calendar
        return [], f"Macro calendar API unavailable ({exc.__class__.__name__}); showing market calendar only."
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return [], "Macro calendar API returned unexpected format; showing market calendar only."
    return normalize_api_events(rows, start, end), None


def open_paper_book_tickers(path: Path = PAPER_BOOK_PATH) -> list[str]:
    """Unique tickers currently open across any paper book."""
    if not path.is_file():
        return []
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tickers: set[str] = set()
    for book in (state.get("books") or {}).values():
        for lot in book.get("open") or []:
            t = str(lot.get("ticker") or "").strip().upper()
            if t:
                tickers.add(t)
    return sorted(tickers)


def fetch_open_lot_earnings(
    tickers: list[str], start: date, end: date
) -> list[tuple[date, str]]:
    """Return ``(earnings_date, ticker)`` for open paper-book tickers reporting in ``[start, end]``."""
    if not tickers:
        return []
    try:
        import yfinance as yf
    except ImportError:
        return []
    hits: list[tuple[date, str]] = []
    for ticker in tickers:
        try:
            cal = yf.Ticker(ticker).calendar
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(cal, dict):
            continue
        raw_dates = cal.get("Earnings Date") or []
        if not isinstance(raw_dates, (list, tuple)):
            raw_dates = [raw_dates]
        for item in raw_dates:
            d: date | None = None
            if isinstance(item, datetime):
                d = item.date()
            elif isinstance(item, date):
                d = item
            elif isinstance(item, str):
                try:
                    d = date.fromisoformat(item[:10])
                except ValueError:
                    d = None
            if d is not None and start <= d <= end:
                hits.append((d, ticker))
                break
    hits.sort()
    return hits


def format_recap(
    start: date,
    end: date,
    events: list[dict[str, Any]],
    *,
    earnings: list[tuple[date, str]] | None = None,
    warning: str | None = None,
    include_low: bool = False,
) -> str:
    """Format a compact Slack mrkdwn weekly recap grouped by day."""
    header = f"*Next Week Macro & Market Calendar ({start.strftime('%b %-d')} – {end.strftime('%b %-d, %Y')})*"
    lines = [header]
    if warning:
        lines.append(f"_Note: {warning}_")

    kept = [
        ev for ev in events if include_low or ev.get("importance") in ("high", "med")
    ]
    rank = {"high": 0, "med": 1, "low": 2}
    kept.sort(key=lambda e: (e["date"], rank.get(e["importance"], 2), e.get("sort_ts") or "", e["name"]))

    if not kept:
        lines.append("No high- or medium-impact US macro releases or NYSE schedule changes found.")
    else:
        by_day: dict[date, list[dict[str, Any]]] = {}
        for ev in kept:
            by_day.setdefault(ev["date"], []).append(ev)
        for day in sorted(by_day):
            lines.append(f"\n*{day.strftime('%a %b %-d')}*")
            for ev in by_day[day]:
                tag = "[HIGH]" if ev["importance"] == "high" else "[med]"
                title = ev["name"]
                if ev.get("period"):
                    title = f"{title} ({ev['period']})"
                extra = f" · prev {ev['previous']}" if ev.get("previous") else ""
                lines.append(f"• {tag} {ev['time_ct']} — *{title}* [{ev['source']}]{extra}")

    if earnings:
        lines.append("\n*Open paper-book earnings next week*")
        for d, ticker in earnings:
            lines.append(f"• {d.strftime('%a %b %-d')} — *{ticker}*")

    # Brief risk-management reminder only when major policy/inflation/jobs prints are on deck.
    major_hits = [
        ev["name"]
        for ev in kept
        if any(k in ev["name"].lower() for k in RISK_NOTE_KEYWORDS)
    ]
    if major_hits:
        lines.append(
            "\n_Risk note: Major macro event(s) on deck — expect wider intraday swings and "
            "overnight gap risk around release times on open athdip lots._"
        )
    return "\n".join(lines) + "\n"


def notify_slack(text: str) -> bool:
    """Post to Slack using the repo's standard webhook env vars."""
    url = (
        os.getenv("SCREENER_SLACK_WEBHOOK")
        or os.getenv("SLACK_WEBHOOK_URL")
        or ""
    ).strip()
    if not url:
        return False
    try:
        resp = requests.post(url, json={"text": text}, timeout=15)
        return resp.status_code < 300
    except Exception as exc:  # noqa: BLE001
        print(f"Slack webhook failed: {exc}", file=sys.stderr)
        return False


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Next-week US macro & market calendar recap.")
    p.add_argument("--as-of", default=None, help="Reference date YYYY-MM-DD (default: today CT)")
    p.add_argument("--this-week", action="store_true", help="Report the week containing --as-of")
    p.add_argument("--start", default=None, help="Explicit start date YYYY-MM-DD")
    p.add_argument("--end", default=None, help="Explicit end date YYYY-MM-DD")
    p.add_argument("--include-low", action="store_true", help="Include low-impact releases/auctions")
    p.add_argument("--no-earnings", action="store_true", help="Skip Yahoo earnings lookup for open lots")
    p.add_argument("--print", dest="print_only", action="store_true", help="Print only; do not post to Slack")
    p.add_argument("--no-slack", action="store_true", help="Alias for --print")
    args = p.parse_args(argv)

    ref = date.fromisoformat(args.as_of) if args.as_of else datetime.now(CHICAGO).date()
    if args.start and args.end:
        start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    elif args.this_week:
        start, end = this_week_window(ref)
    else:
        start, end = next_week_window(ref)

    api_events, warning = fetch_macro_events(start, end)
    all_events = api_events + market_structure_events(start, end)
    earnings = (
        []
        if args.no_earnings
        else fetch_open_lot_earnings(open_paper_book_tickers(), start, end)
    )
    text = format_recap(
        start,
        end,
        all_events,
        earnings=earnings,
        warning=warning,
        include_low=args.include_low,
    )
    print(text, end="")

    if args.print_only or args.no_slack:
        return 0
    if notify_slack(text):
        print("Weekly macro recap: posted to Slack")
        return 0
    if os.getenv("SCREENER_SLACK_WEBHOOK") or os.getenv("SLACK_WEBHOOK_URL"):
        print("Weekly macro recap: Slack post failed", file=sys.stderr)
        return 1
    print("Weekly macro recap: no SCREENER_SLACK_WEBHOOK set; printed only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

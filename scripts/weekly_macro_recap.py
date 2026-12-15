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

# How surprises vs. expectations typically move US equities for each macro release.
REACTION_GUIDES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("fomc",),
        "Dovish tone -> stocks up; hawkish -> stocks down (high 2-way whip)",
    ),
    (
        ("cpi", "consumer price", "pce", "personal income and outlays", "ppi", "producer price"),
        "Cooler print -> stocks up (rate relief); hotter -> stocks down (yields up)",
    ),
    (
        ("nonfarm payroll", "employment situation"),
        "Steady jobs + cool wages -> stocks up; hot wages or job drop -> stocks down",
    ),
    (
        ("jobless claims",),
        "Steady claims -> neutral/up; sharp spike -> stocks down (growth fear)",
    ),
    (
        ("jolts",),
        "Gradual cooling -> stocks up (less wage pressure); hot jump -> stocks down",
    ),
    (
        ("retail sales", "gdp", "durable goods", "industrial production", "housing starts", "home sales"),
        "Solid beat -> stocks up (growth); sharp miss -> stocks down (slowdown fear)",
    ),
    (
        ("quadruple witching", "options expiration", "opex"),
        "Directionally neutral; heavier volume and pin/whip risk into close",
    ),
)


def event_equity_reaction(event_name: str) -> str | None:
    """Plain-English directional guide for how a surprise typically moves stocks."""
    low = (event_name or "").lower()
    for keywords, guide in REACTION_GUIDES:
        if any(k in low for k in keywords):
            return guide
    return None


def classify_market_mood(
    *,
    vix: float | None,
    vix_5d: float | None,
    spy_5d_pct: float | None,
    spy_20d_pct: float | None,
    tnx: float | None,
    tnx_5d_bps: float | None,
) -> dict[str, Any]:
    """Classify pre-week equity mood from VIX, SPY trend, and 10Y Treasury yield move."""
    v = vix if vix is not None else 18.0
    s5 = spy_5d_pct if spy_5d_pct is not None else 0.0
    t5 = tnx_5d_bps if tnx_5d_bps is not None else 0.0

    if v >= 28.0 or (v >= 22.0 and s5 <= -3.0):
        label = "Risk-off / stressed"
        bias = (
            "Elevated volatility and recent selling heading in; negative surprises tend to hit "
            "harder, though cool inflation or dovish relief rallies can be sharp."
        )
    elif v >= 20.0 or s5 <= -2.0 or t5 >= 15.0:
        label = "Cautious / choppy"
        bias = (
            "Elevated vol or rate/tape pressure heading in; stocks are sensitive to hotter "
            "inflation or hawkish Fed surprises."
        )
    elif v < 16.0 and s5 >= 0.0 and t5 <= 10.0:
        label = "Risk-on / calm"
        bias = (
            "Low volatility and steady tape favor upside drift unless a hot inflation or "
            "hawkish surprise breaks the calm."
        )
    else:
        label = "Neutral / mixed"
        bias = "Moderate volatility and mixed tape; direction next week will hinge on the data surprises."

    return {
        "label": label,
        "bias": bias,
        "vix": vix,
        "vix_5d": vix_5d,
        "spy_5d_pct": spy_5d_pct,
        "spy_20d_pct": spy_20d_pct,
        "tnx": tnx,
        "tnx_5d_bps": tnx_5d_bps,
    }


def fetch_market_mood() -> dict[str, Any] | None:
    """Pull current VIX, SPY, and 10Y yield (^TNX) from Yahoo to gauge pre-week mood."""
    try:
        import yfinance as yf
    except ImportError:
        return None

    def _closes(sym: str) -> list[float]:
        try:
            h = yf.Ticker(sym).history(period="2mo")["Close"].dropna()
            return [float(x) for x in h.tolist() if x > 0]
        except Exception:  # noqa: BLE001
            return []

    vix_c = _closes("^VIX")
    spy_c = _closes("SPY")
    tnx_c = _closes("^TNX")
    if not vix_c and not spy_c:
        return None

    vix = vix_c[-1] if vix_c else None
    vix_5d = (vix_c[-1] - vix_c[-6]) if len(vix_c) >= 6 else None
    spy_5d_pct = ((spy_c[-1] / spy_c[-6] - 1.0) * 100.0) if len(spy_c) >= 6 else None
    spy_20d_pct = ((spy_c[-1] / spy_c[-21] - 1.0) * 100.0) if len(spy_c) >= 21 else None
    tnx = tnx_c[-1] if tnx_c else None
    tnx_5d_bps = ((tnx_c[-1] - tnx_c[-6]) * 100.0) if len(tnx_c) >= 6 else None

    return classify_market_mood(
        vix=vix,
        vix_5d=vix_5d,
        spy_5d_pct=spy_5d_pct,
        spy_20d_pct=spy_20d_pct,
        tnx=tnx,
        tnx_5d_bps=tnx_5d_bps,
    )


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
    mood: dict[str, Any] | None = None,
    warning: str | None = None,
    include_low: bool = False,
) -> str:
    """Format a compact Slack mrkdwn weekly recap grouped by day."""
    header = f"*Next Week Macro & Market Calendar ({start.strftime('%b %-d')} – {end.strftime('%b %-d, %Y')})*"
    lines = [header]
    if warning:
        lines.append(f"_Note: {warning}_")

    if mood:
        bits = []
        if mood.get("vix") is not None:
            v5 = f" ({mood['vix_5d']:+.1f} 5d)" if mood.get("vix_5d") is not None else ""
            bits.append(f"VIX {mood['vix']:.1f}{v5}")
        if mood.get("spy_5d_pct") is not None:
            s20 = f", {mood['spy_20d_pct']:+.1f}% 20d" if mood.get("spy_20d_pct") is not None else ""
            bits.append(f"SPY {mood['spy_5d_pct']:+.1f}% 5d{s20}")
        if mood.get("tnx") is not None:
            t5 = f" ({mood['tnx_5d_bps']:+.0f} bps 5d)" if mood.get("tnx_5d_bps") is not None else ""
            bits.append(f"10Y {mood['tnx']:.2f}%{t5}")
        metrics = f" ({' · '.join(bits)})" if bits else ""
        lines.append(f"\n*Market Mood Entering Week: {mood['label']}*{metrics}")
        lines.append(f"_{mood['bias']} (Market pricing entering the week, not a forecast of unreleased prints.)_")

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
                guide = event_equity_reaction(ev["name"])
                if guide and ev["importance"] in ("high", "med"):
                    lines.append(f"  _{guide}_")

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
    p.add_argument("--no-mood", action="store_true", help="Skip VIX/SPY/10Y pre-week market mood lookup")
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
    mood = None if args.no_mood else fetch_market_mood()
    text = format_recap(
        start,
        end,
        all_events,
        earnings=earnings,
        mood=mood,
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

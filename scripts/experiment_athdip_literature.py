#!/usr/bin/env python3
"""Literature-motivated athdip entry filters and exits on the full S&P 500.

Triggers are the production athdip signals (``experiment_athdip_robustness``).
Entry is the trigger day's close (paper-book assumption). Every candidate below
was fixed from the literature BEFORE looking at results; nothing is tuned.

Entry filters are scored as a split: trades the filter keeps vs. the trades it
drops, on the same exit. A filter only matters if "kept" beats "dropped" with a
cluster-bootstrap CI (clustered by trigger date) that excludes zero and the sign
holds in both halves of the sample.

  vix_ge20 / vix_lt20      prior-session VIX >= 20          Nagel (2012) liquidity provision
  spy5_down / spy5_up      SPY 5-session return < 0         Da-Liu-Schaumburg (2014): market-wide
                                                            fire-sale dips vs stock-specific dips
  mom12_7_top / _rest      12-7 month return in top third   Novy-Marx / Zhu-Yung / Gu-Zhu-Yung
                           of the universe on the day       "short-term loser, medium-term winner"
  low20 / not_low20        trigger close is the 20d low     (earlier in-sample finding, re-checked)
  earn5 / no_earn5         earnings reaction in last 5      Da et al.: news-driven drops do not
                           sessions (covered names only)    revert; liquidity-driven drops do

Exits (baseline entry, no filter), time stop 20 sessions unless noted:
  hold3 hold5 hold10 hold21 hold42 rsi50 rsi50_t42 (42-session cap) rsi50_cap10 sma5
  hold10_stop10 hold10_stop15 rsi50_stop15   close-based stops (Kaminski-Lo: stops hurt
                                             mean reversion; Alvarez: gaps bypass them)
  tp2atr tp3atr                              profit target = 2 / 3 x ATR(14)%, 10-session cap

Controls: SPY over the same dates, and an equal-weight basket of every universe name
that made a 252d high within the last 63 sessions (the athdip pre-condition) with NO
dip signal, over the same holding horizon. Costs: 10 bps per side.

  python3 scripts/experiment_athdip_literature.py
  python3 scripts/experiment_athdip_literature.py --months 24 --boot 2000
"""

from __future__ import annotations

import argparse
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from _venv_bootstrap import reexec_venv_if_needed  # noqa: E402

reexec_venv_if_needed(ROOT)

import backtest_ytd as bt  # noqa: E402
from experiment_athdip_robustness import collect_base_signals  # noqa: E402
from stock_screener.config import ScreenerConfig  # noqa: E402
from stock_screener.data.prices import download_intraday  # noqa: E402
from stock_screener.data.universe import resolve_universe  # noqa: E402
from stock_screener.features import compute_rsi_series  # noqa: E402

OUTPUT = ROOT / "output"
COST = 0.001
TIME_STOP = 20
MAX_H = 42
RECENT_HIGH_SESSIONS = 63

EXITS = (
    "hold3",
    "hold5",
    "hold10",
    "hold21",
    "hold42",
    "rsi50",
    "rsi50_t42",
    "rsi50_cap10",
    "sma5",
    "hold10_stop10",
    "hold10_stop15",
    "rsi50_stop15",
    "tp2atr",
    "tp3atr",
)
FILTER_EXITS = ("hold10", "rsi50")


def _net(entry: float, exit_: float, cost: float = COST) -> float:
    return (exit_ * (1 - cost)) / (entry * (1 + cost)) - 1


def _exit(rule, j, c, rsi, sma5, atr_pct):
    """(exit index, held) or None if still open at the last bar."""
    n = len(c)
    entry = c[j]
    cap = TIME_STOP
    if rule.startswith("hold") and rule[4:].isdigit():
        cap = max(TIME_STOP, int(rule[4:]))
    if rule == "rsi50_t42":
        cap = 42
    for held in range(1, cap + 1):
        k = j + held
        if k >= n:
            return None
        if np.isnan(c[k]):
            continue
        if held == cap:
            return k, held
        r = c[k] / entry - 1
        rsi_ok = held >= 1 and not np.isnan(rsi[k]) and rsi[k] > 50
        if rule.startswith("hold") and rule[4:].isdigit() and held >= int(rule[4:]):
            return k, held
        if rule in ("rsi50", "rsi50_t42") and rsi_ok:
            return k, held
        if rule == "rsi50_cap10" and (rsi_ok or held >= 10):
            return k, held
        if rule == "sma5" and held >= 1 and not np.isnan(sma5[k]) and c[k] > sma5[k]:
            return k, held
        if rule in ("hold10_stop10", "hold10_stop15", "rsi50_stop15"):
            stop = -0.10 if rule == "hold10_stop10" else -0.15
            if r <= stop:
                return k, held
            if rule == "rsi50_stop15" and rsi_ok:
                return k, held
            if rule.startswith("hold10") and held >= 10:
                return k, held
        if rule in ("tp2atr", "tp3atr"):
            mult = 2.0 if rule == "tp2atr" else 3.0
            a = atr_pct[j]
            if not np.isnan(a) and r >= mult * a:
                return k, held
            if held >= 10:
                return k, held
    return None


def _cluster_boot(dates: np.ndarray, vals: np.ndarray, boot: int, seed: int = 7):
    """Mean and 95% CI resampling whole trigger dates."""
    df = pd.DataFrame({"d": dates, "v": vals}).dropna()
    if df.empty:
        return np.nan, np.nan, np.nan
    g = df.groupby("d")["v"].agg(["sum", "count"])
    s, n = g["sum"].to_numpy(), g["count"].to_numpy().astype(float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), size=(boot, len(g)))
    means = s[idx].sum(1) / n[idx].sum(1)
    return float(s.sum() / n.sum()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def _cluster_boot_diff(dates, vals, keep, boot: int, seed: int = 11):
    """mean(kept) - mean(dropped) with 95% CI, resampling trigger dates."""
    df = pd.DataFrame({"d": dates, "v": vals, "k": keep}).dropna(subset=["v"])
    df["k"] = df["k"].astype(bool)
    a = df[df["k"]].groupby("d")["v"].agg(["sum", "count"])
    b = df[~df["k"]].groupby("d")["v"].agg(["sum", "count"])
    allv = sorted(df["d"].unique())
    a = a.reindex(allv, fill_value=0.0)
    b = b.reindex(allv, fill_value=0.0)
    sa, na = a["sum"].to_numpy(), a["count"].to_numpy().astype(float)
    sb, nb = b["sum"].to_numpy(), b["count"].to_numpy().astype(float)
    if na.sum() == 0 or nb.sum() == 0:
        return np.nan, np.nan, np.nan
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(allv), size=(boot, len(allv)))
    with np.errstate(divide="ignore", invalid="ignore"):
        d = sa[idx].sum(1) / na[idx].sum(1) - sb[idx].sum(1) / nb[idx].sum(1)
    d = d[np.isfinite(d)]
    point = sa.sum() / na.sum() - sb.sum() / nb.sum()
    return float(point), float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--months", type=int, default=24)
    ap.add_argument("--limit", type=int, default=None, help="cap universe (default: full S&P 500)")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument(
        "--use-cached-signals",
        action="store_true",
        help="reuse output/athdip_literature_signals.csv instead of re-collecting triggers (~17 min)",
    )
    ap.add_argument(
        "--collect-only",
        action="store_true",
        help="save output/athdip_literature_signals.csv (trigger table with score) and stop",
    )
    args = ap.parse_args(argv)

    today = datetime.now(timezone.utc).date()
    start = pd.Timestamp(today) - pd.DateOffset(months=args.months)
    warmup = (start - pd.Timedelta(days=1825)).strftime("%Y-%m-%d")
    end = (pd.Timestamp(today) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")

    universe = resolve_universe(limit=args.limit, universe="sp500")
    print(f"Universe {len(universe)} names · trailing {args.months}m from {start.date()} → {today}", flush=True)
    prices = bt.download_panel(universe, warmup, end)
    vix = bt._col(prices, "Close", "^VIX")
    spy_s = bt._col(prices, "Close", "SPY").dropna()
    cal = pd.DatetimeIndex(spy_s.index)
    spy = spy_s.to_numpy(dtype=float)
    vix_a = vix.reindex(cal).ffill().to_numpy(dtype=float)

    cfg = ScreenerConfig(
        athdip_require_uptrend=False,
        athdip_require_sma50=False,
        require_above_sma_slow=False,
    )
    cached = OUTPUT / "athdip_literature_signals.csv"
    if args.use_cached_signals and cached.exists():
        print(f"Using cached triggers {cached}", flush=True)
        sig = pd.read_csv(cached)
    else:
        print("Downloading 4h bars (Yahoo, 730d)…", flush=True)
        bars_4h = download_intraday(universe, interval="4h", period="730d", chunk_size=20)
        print("Collecting athdip triggers…", flush=True)
        sig = collect_base_signals(prices, vix, universe, cfg, bars_4h, start)
    if sig.empty:
        print("No triggers.")
        return 1
    sig["trigger_date"] = sig["trigger_date"].astype(str).str[:10]
    sig = sig.drop_duplicates(subset=["ticker", "trigger_date"]).reset_index(drop=True)
    print(f"{len(sig)} triggers on {sig['trigger_date'].nunique()} days", flush=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    sig.to_csv(OUTPUT / "athdip_literature_signals.csv", index=False)
    if args.collect_only:
        print(f"Wrote {OUTPUT / 'athdip_literature_signals.csv'} (collect-only)")
        return 0

    # ---- universe matrices (calendar x names)
    cols, closes = [], []
    for t in universe:
        try:
            s = bt._col(prices, "Close", t).reindex(cal)
        except Exception:  # noqa: BLE001
            continue
        if s.notna().sum() < 300:
            continue
        cols.append(t)
        closes.append(s.to_numpy(dtype=float))
    C = np.vstack(closes).T  # T x N
    col_ix = {t: i for i, t in enumerate(cols)}
    T = C.shape[0]

    # recent-high population (control): made a 252d high within the last 63 sessions
    cdf = pd.DataFrame(C)
    roll_max = cdf.rolling(252, min_periods=200).max()
    is_high = (cdf >= roll_max) & roll_max.notna()
    pos = np.where(is_high.to_numpy(), np.arange(T)[:, None], np.nan)
    last_high = pd.DataFrame(pos).ffill().to_numpy()
    since = np.arange(T)[:, None] - last_high
    recent_high = since <= RECENT_HIGH_SESSIONS

    ctrl = np.full((MAX_H + 1, T), np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        for h in range(1, MAX_H + 1):
            r = np.full_like(C, np.nan)
            r[: T - h] = C[h:] / C[: T - h] - 1
            ctrl[h] = np.nanmean(np.where(recent_high, r, np.nan), axis=1)

    # ---- earnings coverage (news proxy)
    earn_path = OUTPUT / "pead_events.csv"
    earn: dict[str, set] = {}
    if earn_path.exists():
        ev = pd.read_csv(earn_path, usecols=["ticker", "reaction_date"])
        ev["reaction_date"] = pd.to_datetime(ev["reaction_date"])
        for t, g in ev.groupby("ticker"):
            earn[t] = set(g["reaction_date"].dt.normalize())
    print(f"Earnings dates available for {len(earn)} names", flush=True)

    # ---- per-ticker arrays for exits + features
    cache: dict[str, tuple] = {}

    def arrays(t):
        if t in cache:
            return cache[t]
        c = C[:, col_ix[t]]
        h = bt._col(prices, "High", t).reindex(cal).to_numpy(dtype=float)
        low = bt._col(prices, "Low", t).reindex(cal).to_numpy(dtype=float)
        cs = pd.Series(c, index=cal)
        sma5 = cs.rolling(5, min_periods=5).mean().to_numpy(dtype=float)
        rsi = compute_rsi_series(cs.dropna(), 14).reindex(cal).to_numpy(dtype=float)
        prev = np.r_[np.nan, c[:-1]]
        tr = np.nanmax(np.vstack([h - low, np.abs(h - prev), np.abs(low - prev)]), axis=0)
        atr = pd.Series(tr).rolling(14, min_periods=14).mean().to_numpy()
        atr_pct = atr / c
        cache[t] = (c, rsi, sma5, atr_pct)
        return cache[t]

    mid = start + (pd.Timestamp(today) - start) / 2
    rows = []
    for rec in sig.itertuples(index=False):
        t = rec.ticker
        if t not in col_ix:
            continue
        i = int(cal.get_indexer([pd.Timestamp(rec.trigger_date)])[0])
        if i < 260:
            continue
        c, rsi, sma5, atr_pct = arrays(t)
        if np.isnan(c[i]):
            continue
        trig = pd.Timestamp(rec.trigger_date)
        # features
        m = C[i - 126] / C[i - 252] - 1
        valid = np.isfinite(m)
        mine = m[col_ix[t]]
        mom_rank = float((m[valid] <= mine).mean()) if np.isfinite(mine) else np.nan
        low20 = bool(i >= 19 and np.nanmin(c[i - 19 : i + 1]) == c[i])
        spy5 = spy[i] / spy[i - 5] - 1
        if t in earn:
            window = set(cal[max(0, i - 4) : i + 1].normalize())
            earn5 = bool(window & earn[t])
            covered = True
        else:
            earn5, covered = False, False
        feat = {
            "vix_prior": vix_a[i - 1],
            "spy5": spy5,
            "mom_rank": mom_rank,
            "low20": low20,
            "earn5": earn5,
            "earn_covered": covered,
            "half": "first" if trig < mid else "second",
        }
        for rule in EXITS:
            out = _exit(rule, i, c, rsi, sma5, atr_pct)
            base = {"ticker": t, "trigger": trig, "exit": rule, **feat}
            if out is None:
                rows.append({**base, "status": "open"})
                continue
            k, held = out
            net = _net(c[i], c[k])
            cg = ctrl[held, i]
            rows.append(
                {
                    **base,
                    "status": "closed",
                    "held": held,
                    "net": net,
                    "ex_spy": net - (spy[k] / spy[i] - 1),
                    "ex_ctrl": net - (((1 + cg) * (1 - COST) / (1 + COST)) - 1) if np.isfinite(cg) else np.nan,
                }
            )
    trades = pd.DataFrame(rows)
    closed = trades[trades["status"] == "closed"].copy()
    print(f"{closed['trigger'].nunique()} trigger dates · {closed[closed.exit=='hold10'].shape[0]} closed trades (hold10)", flush=True)

    # ------------------------------------------------------------ exits table
    base10 = closed[closed["exit"] == "hold10"].set_index(["ticker", "trigger"])["net"]
    exit_rows = []
    for rule in EXITS:
        g = closed[closed["exit"] == rule]
        mean, lo, hi = _cluster_boot(g["trigger"].to_numpy(), g["net"].to_numpy(), args.boot)
        paired = g.set_index(["ticker", "trigger"])["net"].sub(base10, fill_value=np.nan).dropna()
        pd_dates = paired.index.get_level_values("trigger").to_numpy()
        dm, dlo, dhi = _cluster_boot(pd_dates, paired.to_numpy(), args.boot)
        h1 = g[g["half"] == "first"]["net"].mean()
        h2 = g[g["half"] == "second"]["net"].mean()
        exit_rows.append(
            {
                "exit": rule,
                "n": len(g),
                "win_pct": round((g["net"] > 0).mean() * 100, 1),
                "avg_net_pct": round(mean * 100, 2),
                "ci_lo": round(lo * 100, 2),
                "ci_hi": round(hi * 100, 2),
                "med_net_pct": round(g["net"].median() * 100, 2),
                "avg_held": round(g["held"].mean(), 1),
                "net_per_session_bp": round(g["net"].sum() / g["held"].sum() * 1e4, 1),
                "ex_spy_pct": round(g["ex_spy"].mean() * 100, 2),
                "ex_ctrl_pct": round(g["ex_ctrl"].mean() * 100, 2),
                "vs_hold10_pct": round(dm * 100, 2),
                "vs_hold10_lo": round(dlo * 100, 2),
                "vs_hold10_hi": round(dhi * 100, 2),
                "half1_pct": round(h1 * 100, 2),
                "half2_pct": round(h2 * 100, 2),
            }
        )
    exits = pd.DataFrame(exit_rows)

    # ---------------------------------------------------------- filters table
    ce = closed.copy()
    ce["vix_ge20"] = ce["vix_prior"] >= 20
    ce["spy5_down"] = ce["spy5"] < 0
    ce["mom_top"] = ce["mom_rank"] >= 2 / 3
    pairs = [
        ("vix_ge20", ce["vix_prior"] >= 20, "vix_lt20", ce["vix_prior"] < 20),
        ("spy5_down", ce["spy5"] < 0, "spy5_up", ce["spy5"] >= 0),
        ("mom12_7_top", ce["mom_rank"] >= 2 / 3, "mom12_7_rest", ce["mom_rank"] < 2 / 3),
        ("low20", ce["low20"], "not_low20", ~ce["low20"]),
        (
            "earn5",
            ce["earn_covered"] & ce["earn5"],
            "no_earn5",
            ce["earn_covered"] & ~ce["earn5"],
        ),
    ]
    frows = []
    for rule in FILTER_EXITS:
        g = ce[ce["exit"] == rule]
        mean, lo, hi = _cluster_boot(g["trigger"].to_numpy(), g["net"].to_numpy(), args.boot)
        frows.append(
            {
                "exit": rule,
                "variant": "ALL",
                "n": len(g),
                "win_pct": round((g["net"] > 0).mean() * 100, 1),
                "avg_net_pct": round(mean * 100, 2),
                "ci_lo": round(lo * 100, 2),
                "ci_hi": round(hi * 100, 2),
                "med_net_pct": round(g["net"].median() * 100, 2),
                "ex_spy_pct": round(g["ex_spy"].mean() * 100, 2),
                "ex_ctrl_pct": round(g["ex_ctrl"].mean() * 100, 2),
                "half1_pct": round(g[g.half == "first"]["net"].mean() * 100, 2),
                "half2_pct": round(g[g.half == "second"]["net"].mean() * 100, 2),
            }
        )
        for name_in, m_in, name_out, m_out in pairs:
            mi = m_in.loc[g.index]
            mo = m_out.loc[g.index]
            both = g[mi | mo]
            keep = mi.loc[both.index]
            point, dlo, dhi = _cluster_boot_diff(
                both["trigger"].to_numpy(), both["net"].to_numpy(), keep.to_numpy(), args.boot
            )
            # per-half sign check
            half_diff = {}
            for h in ("first", "second"):
                hb = both[both["half"] == h]
                hk = keep.loc[hb.index]
                a, b = hb[hk]["net"], hb[~hk]["net"]
                half_diff[h] = (a.mean() - b.mean()) * 100 if len(a) and len(b) else np.nan
            for nm, mask in ((name_in, mi), (name_out, mo)):
                s = g[mask]
                if s.empty:
                    continue
                mean_s, lo_s, hi_s = _cluster_boot(s["trigger"].to_numpy(), s["net"].to_numpy(), args.boot)
                frows.append(
                    {
                        "exit": rule,
                        "variant": nm,
                        "n": len(s),
                        "win_pct": round((s["net"] > 0).mean() * 100, 1),
                        "avg_net_pct": round(mean_s * 100, 2),
                        "ci_lo": round(lo_s * 100, 2),
                        "ci_hi": round(hi_s * 100, 2),
                        "med_net_pct": round(s["net"].median() * 100, 2),
                        "ex_spy_pct": round(s["ex_spy"].mean() * 100, 2),
                        "ex_ctrl_pct": round(s["ex_ctrl"].mean() * 100, 2),
                        "half1_pct": round(s[s.half == "first"]["net"].mean() * 100, 2),
                        "half2_pct": round(s[s.half == "second"]["net"].mean() * 100, 2),
                        "kept_minus_dropped_pct": round(point * 100, 2) if nm == name_in else np.nan,
                        "diff_lo": round(dlo * 100, 2) if nm == name_in else np.nan,
                        "diff_hi": round(dhi * 100, 2) if nm == name_in else np.nan,
                        "diff_h1": round(half_diff["first"], 2) if nm == name_in else np.nan,
                        "diff_h2": round(half_diff["second"], 2) if nm == name_in else np.nan,
                    }
                )
    filters = pd.DataFrame(frows)

    OUTPUT.mkdir(parents=True, exist_ok=True)
    exits.to_csv(OUTPUT / "athdip_literature_exits.csv", index=False)
    filters.to_csv(OUTPUT / "athdip_literature_filters.csv", index=False)
    trades.to_csv(OUTPUT / "athdip_literature_trades.csv", index=False)
    with pd.option_context("display.width", 240, "display.max_columns", 30):
        print("\n=== EXITS (baseline entry, 10 bps/side, per trade) ===")
        print(exits.to_string(index=False))
        print("\n=== ENTRY FILTERS (kept vs dropped) ===")
        print(filters.to_string(index=False))
    print(f"\nWrote {OUTPUT / 'athdip_literature_exits.csv'} and _filters.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

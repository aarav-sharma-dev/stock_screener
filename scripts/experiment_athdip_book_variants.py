#!/usr/bin/env python3
"""Slot-limited athdip book: does a literature-motivated priority/gate beat the score rank?

Reads the cached trigger table from ``experiment_athdip_literature.py --collect-only``
(``output/athdip_literature_signals.csv``) and replays a 10-slot, equal-weight book:
buy at the trigger day's close, exit by rule, 10 bps per side, daily mark-to-market.
Production fills free slots by score (then ticker); that is the baseline.

Entry variants (fixed before running):
  base_score          rank by score                          (production)
  mom_rank            rank by 12-7 month momentum percentile   priority only, no gate
  gate_mom_top        only 12-7 momentum top third, rank by score
  gate_low20          only triggers at a 20-session closing low, rank by score
  gate_low20_mom_top  both gates, rank by score
  low20_mom_rank      low20 gate, rank by momentum percentile
  gate_vix20          only when prior-session VIX >= 20, rank by score
  depth_rank          rank by distance below ATH, deepest first   EXPLORATORY: found after seeing data
  gate_mom_top_depth  momentum top-third gate, deepest first      EXPLORATORY
  random_pick         random priority, mean of 30 seeds       (is the score rank worth anything?)

Exits: hold10, hold21, hold42, rsi50, rsi50_t42 (42-session cap), sma5.

  python3 scripts/experiment_athdip_book_variants.py
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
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
import experiment_athdip_literature as lit  # noqa: E402
from stock_screener.data.universe import resolve_universe  # noqa: E402
from stock_screener.features import compute_rsi_series  # noqa: E402

OUTPUT = ROOT / "output"
SLOTS = 10
COST = lit.COST
EXITS = ("hold10", "hold21", "hold42", "rsi50", "rsi50_t42", "sma5")
VARIANTS = (
    "base_score",
    "mom_rank",
    "gate_mom_top",
    "gate_low20",
    "gate_low20_mom_top",
    "low20_mom_rank",
    "gate_vix20",
    "depth_rank",
    "gate_mom_top_depth",
    "random_pick",
)


@dataclass
class Pos:
    ticker: str
    col: int
    shares: float
    entry_i: int
    exit_k: int | None
    entry_px: float


def simulate(trig, by_day, T, C_raw, Cf, arrays, rule, gate, rank, spy, rng=None):
    start_i = min(by_day)
    cash, equity, pos, trades = 1.0, [], [], []
    expo = []
    for d in range(start_i, T):
        for p in pos[:]:
            if p.exit_k == d:
                px = C_raw[d, p.col]
                cash += p.shares * px * (1 - COST)
                trades.append(px * (1 - COST) / (p.entry_px * (1 + COST)) - 1)
                pos.remove(p)
        mv = sum(p.shares * Cf[d, p.col] for p in pos)
        eq = cash + mv
        cands = [r for r in by_day.get(d, []) if gate(r) and r["ticker"] not in {p.ticker for p in pos}]
        if rank == "random":
            order = list(rng.permutation(len(cands)))
            cands = [cands[i] for i in order]
        elif rank == "depth":
            cands.sort(key=lambda r: (r["pct_from_ath"] if np.isfinite(r["pct_from_ath"]) else 0.0, r["ticker"]))
        elif rank == "mom":
            cands.sort(key=lambda r: (-(r["mom_rank"] if np.isfinite(r["mom_rank"]) else -1), -r["score"], r["ticker"]))
        else:
            cands.sort(key=lambda r: (-r["score"], r["ticker"]))
        for r in cands[: max(0, SLOTS - len(pos))]:
            notional = min(eq / SLOTS, cash / (1 + COST))
            if notional <= 0:
                break
            col = r["col"]
            px = C_raw[d, col]
            if not np.isfinite(px) or px <= 0:
                continue
            c, rsi, sma5, atr = arrays(r["ticker"])
            out = lit._exit(rule, d, c, rsi, sma5, atr)
            k = out[0] if out else None
            shares = notional / px
            cash -= notional * (1 + COST)
            pos.append(Pos(r["ticker"], col, shares, d, k, px))
        mv = sum(p.shares * Cf[d, p.col] for p in pos)
        eq = cash + mv
        equity.append(eq)
        expo.append(mv / eq if eq else 0.0)
    eq = np.array(equity)
    rets = np.diff(eq) / eq[:-1]
    peak = np.maximum.accumulate(eq)
    mid = len(eq) // 2
    return {
        "total_ret_pct": (eq[-1] / eq[0] - 1) * 100,
        "half1_pct": (eq[mid] / eq[0] - 1) * 100,
        "half2_pct": (eq[-1] / eq[mid] - 1) * 100,
        "max_dd_pct": float(((eq - peak) / peak).min() * 100),
        "sharpe": float(rets.mean() / rets.std() * np.sqrt(252)) if rets.std() > 0 else np.nan,
        "avg_exposure_pct": float(np.mean(expo) * 100),
        "n_trades": len(trades),
        "avg_trade_pct": float(np.mean(trades) * 100) if trades else np.nan,
        "win_pct": float((np.array(trades) > 0).mean() * 100) if trades else np.nan,
        "spy_pct": float((spy[-1] / spy[start_i] - 1) * 100),
        "days": len(eq),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--months", type=int, default=24)
    ap.add_argument("--seeds", type=int, default=30)
    args = ap.parse_args(argv)

    sig_path = OUTPUT / "athdip_literature_signals.csv"
    if not sig_path.exists():
        print("Run experiment_athdip_literature.py --collect-only first.")
        return 1
    sig = pd.read_csv(sig_path)
    sig["trigger_date"] = pd.to_datetime(sig["trigger_date"])

    today = datetime.now(timezone.utc).date()
    start = pd.Timestamp(today) - pd.DateOffset(months=args.months)
    warmup = (start - pd.Timedelta(days=1825)).strftime("%Y-%m-%d")
    end = (pd.Timestamp(today) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    universe = resolve_universe(limit=None, universe="sp500")
    print(f"Universe {len(universe)} · {len(sig)} triggers · downloading daily panel…", flush=True)
    prices = bt.download_panel(universe, warmup, end)
    vix = bt._col(prices, "Close", "^VIX")
    spy_s = bt._col(prices, "Close", "SPY").dropna()
    cal = pd.DatetimeIndex(spy_s.index)
    spy = spy_s.to_numpy(dtype=float)
    vix_a = vix.reindex(cal).ffill().to_numpy(dtype=float)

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
    C_raw = np.vstack(closes).T
    Cf = pd.DataFrame(C_raw).ffill().to_numpy()
    col_ix = {t: i for i, t in enumerate(cols)}
    T = C_raw.shape[0]

    cache: dict[str, tuple] = {}

    def arrays(t):
        if t in cache:
            return cache[t]
        c = C_raw[:, col_ix[t]]
        h = bt._col(prices, "High", t).reindex(cal).to_numpy(dtype=float)
        low = bt._col(prices, "Low", t).reindex(cal).to_numpy(dtype=float)
        cs = pd.Series(c, index=cal)
        sma5 = cs.rolling(5, min_periods=5).mean().to_numpy(dtype=float)
        rsi = compute_rsi_series(cs.dropna(), 14).reindex(cal).to_numpy(dtype=float)
        prev = np.r_[np.nan, c[:-1]]
        tr = np.nanmax(np.vstack([h - low, np.abs(h - prev), np.abs(low - prev)]), axis=0)
        cache[t] = (c, rsi, sma5, pd.Series(tr).rolling(14, min_periods=14).mean().to_numpy() / c)
        return cache[t]

    by_day: dict[int, list[dict]] = {}
    for rec in sig.itertuples(index=False):
        t = rec.ticker
        if t not in col_ix:
            continue
        i = int(cal.get_indexer([rec.trigger_date])[0])
        if i < 260 or np.isnan(C_raw[i, col_ix[t]]):
            continue
        m = C_raw[i - 126] / C_raw[i - 252] - 1
        mine = m[col_ix[t]]
        valid = np.isfinite(m)
        mom = float((m[valid] <= mine).mean()) if np.isfinite(mine) else np.nan
        c = C_raw[:, col_ix[t]]
        low20 = bool(i >= 19 and np.nanmin(c[i - 19 : i + 1]) == c[i])
        by_day.setdefault(i, []).append(
            {
                "ticker": t,
                "col": col_ix[t],
                "score": float(getattr(rec, "score", 0.0) or 0.0),
                "mom_rank": mom,
                "low20": low20,
                "vix_prior": float(vix_a[i - 1]),
                "pct_from_ath": float(getattr(rec, "pct_from_ath", np.nan)),
            }
        )
    n_trig = sum(len(v) for v in by_day.values())
    print(f"{n_trig} usable triggers on {len(by_day)} days; first {cal[min(by_day)].date()}", flush=True)

    mom_top = lambda r: np.isfinite(r["mom_rank"]) and r["mom_rank"] >= 2 / 3  # noqa: E731
    defs = {
        "base_score": (lambda r: True, "score"),
        "mom_rank": (lambda r: True, "mom"),
        "gate_mom_top": (mom_top, "score"),
        "gate_low20": (lambda r: r["low20"], "score"),
        "gate_low20_mom_top": (lambda r: r["low20"] and mom_top(r), "score"),
        "low20_mom_rank": (lambda r: r["low20"], "mom"),
        "gate_vix20": (lambda r: r["vix_prior"] >= 20, "score"),
        "depth_rank": (lambda r: True, "depth"),
        "gate_mom_top_depth": (mom_top, "depth"),
    }
    rows = []
    for rule in EXITS:
        for name in VARIANTS:
            if name == "random_pick":
                res = []
                for s in range(args.seeds):
                    rng = np.random.default_rng(1000 + s)
                    res.append(simulate(None, by_day, T, C_raw, Cf, arrays, rule, lambda r: True, "random", spy, rng))
                df = pd.DataFrame(res)
                out = df.mean(numeric_only=True).to_dict()
                out["total_ret_sd"] = float(df["total_ret_pct"].std())
            else:
                gate, rank = defs[name]
                out = simulate(None, by_day, T, C_raw, Cf, arrays, rule, gate, rank, spy)
            rows.append({"exit": rule, "variant": name, **{k: round(float(v), 2) for k, v in out.items()}})
    res = pd.DataFrame(rows)
    res.to_csv(OUTPUT / "athdip_literature_books.csv", index=False)
    with pd.option_context("display.width", 240, "display.max_columns", 30):
        for rule in EXITS:
            print(f"\n=== exit {rule} · 10 slots · 10 bps/side ===")
            print(res[res["exit"] == rule].drop(columns=["exit"]).to_string(index=False))
    print(f"\nWrote {OUTPUT / 'athdip_literature_books.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

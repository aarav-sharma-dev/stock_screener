"""Sharpe significance: PSR and minimum track record length. Standard library only.

Formulas from Bailey & Lopez de Prado, "The Sharpe Ratio Efficient Frontier"
(Journal of Risk, 2012). They were cross-checked against the MIT-licensed
``qtmath`` package (github.com/51bodila/quant-trading-math), whose doctest values
are used in ``tests/test_sharpe_stats.py``.

All Sharpe values here are per observation, not annualised. The tests assume
independent observations. Overlapping trades that share a market factor break
that, so treat the output as optimistic.
"""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Sequence

_NORM = NormalDist()


def moments(values: Sequence[float]) -> dict | None:
    """Mean, sample sd, per-observation Sharpe, bias-corrected skew, raw kurtosis.

    None when there are fewer than 4 values or no variance.
    """
    n = len(values)
    if n < 4:
        return None
    mean = sum(values) / n
    dev = [v - mean for v in values]
    var = sum(d * d for d in dev) / (n - 1)
    if var <= 0:
        return None
    sd = math.sqrt(var)
    m2 = sum(d * d for d in dev) / n
    m3 = sum(d ** 3 for d in dev) / n
    m4 = sum(d ** 4 for d in dev) / n
    g1 = m3 / m2 ** 1.5
    skew = g1 * math.sqrt(n * (n - 1)) / (n - 2)
    g2 = m4 / m2 ** 2 - 3.0  # excess, biased
    excess = ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6.0)  # sample excess kurtosis
    return {
        "n": n,
        "mean": mean,
        "sd": sd,
        "sharpe": mean / sd,
        "skew": skew,
        "kurtosis": excess + 3.0,
    }


def _variance_term(sr: float, skew: float, kurtosis: float) -> float:
    return 1.0 - skew * sr + (kurtosis - 1.0) / 4.0 * sr ** 2


def psr(sr: float, benchmark: float, n: int, skew: float = 0.0, kurtosis: float = 3.0) -> float:
    """Probability that the true per-observation Sharpe exceeds ``benchmark``.

    Falls back to the normal-returns variance when the skew and kurtosis are
    incompatible with the Sharpe (the variance term would be non-positive).
    """
    if n < 2:
        raise ValueError("n must be at least 2")
    var = _variance_term(sr, skew, kurtosis)
    if var <= 0:
        var = _variance_term(sr, 0.0, 3.0)
    return _NORM.cdf((sr - benchmark) * math.sqrt(n - 1) / math.sqrt(var))


def min_track_record_length(
    sr: float,
    benchmark: float = 0.0,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    confidence: float = 0.95,
) -> float | None:
    """Observations needed for the PSR to reach ``confidence``.

    None when the Sharpe is not above the benchmark, so no length is enough.
    """
    if sr <= benchmark:
        return None
    var = _variance_term(sr, skew, kurtosis)
    if var <= 0:
        var = _variance_term(sr, 0.0, 3.0)
    z = _NORM.inv_cdf(confidence)
    return 1.0 + var * (z / (sr - benchmark)) ** 2


def trade_stats(returns: Sequence[float], *, min_obs: int = 10, confidence: float = 0.95) -> dict:
    """Per-trade significance of a list of net trade returns (decimals).

    Returns ``{"n": n, "enough": False}`` below ``min_obs`` trades. Otherwise adds
    the per-trade Sharpe, PSR against zero, and the trades needed for ``confidence``.
    """
    m = moments(list(returns)) if len(returns) >= min_obs else None
    if m is None:
        return {"n": len(returns), "enough": False}
    p = psr(m["sharpe"], 0.0, m["n"], m["skew"], m["kurtosis"])
    need = min_track_record_length(m["sharpe"], 0.0, m["skew"], m["kurtosis"], confidence)
    return {
        "n": m["n"],
        "enough": True,
        "sharpe": m["sharpe"],
        "psr": p,
        "min_trades": need,
        "skew": m["skew"],
        "kurtosis": m["kurtosis"],
    }

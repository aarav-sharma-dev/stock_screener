"""PSR and minimum track record, pinned to published or hand-checkable values."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sharpe_stats as ss  # noqa: E402


class Psr(unittest.TestCase):
    def test_matches_qtmath_doctest(self):
        # qtmath: probabilistic_sharpe_ratio(0.1, 0.0, 100) rounds to 0.84
        self.assertAlmostEqual(ss.psr(0.1, 0.0, 100), 0.84, places=2)

    def test_zero_sharpe_is_a_coin_flip(self):
        self.assertAlmostEqual(ss.psr(0.0, 0.0, 50), 0.5)

    def test_more_data_raises_confidence(self):
        self.assertGreater(ss.psr(0.1, 0.0, 400), ss.psr(0.1, 0.0, 100))

    def test_fat_left_tail_lowers_confidence(self):
        normal = ss.psr(0.2, 0.0, 100)
        fat = ss.psr(0.2, 0.0, 100, skew=-1.5, kurtosis=9.0)
        self.assertLess(fat, normal)

    def test_incompatible_moments_fall_back_to_normal(self):
        # 1 - skew*sr + (k-1)/4*sr^2 <= 0 here
        self.assertAlmostEqual(
            ss.psr(1.0, 0.0, 30, skew=4.0, kurtosis=1.0), ss.psr(1.0, 0.0, 30)
        )


class MinTrackRecord(unittest.TestCase):
    def test_matches_qtmath_doctest(self):
        # qtmath: round(min_track_record_length(0.1, 0.0)) == 273
        self.assertEqual(round(ss.min_track_record_length(0.1, 0.0)), 273)

    def test_none_when_not_above_benchmark(self):
        self.assertIsNone(ss.min_track_record_length(0.0, 0.0))
        self.assertIsNone(ss.min_track_record_length(-0.1, 0.0))

    def test_reaching_it_gives_the_requested_confidence(self):
        need = ss.min_track_record_length(0.15, 0.0, confidence=0.95)
        self.assertAlmostEqual(ss.psr(0.15, 0.0, round(need)), 0.95, places=2)


class Moments(unittest.TestCase):
    def test_small_samples_are_rejected(self):
        self.assertIsNone(ss.moments([0.1, 0.2, 0.3]))

    def test_constant_series_is_rejected(self):
        self.assertIsNone(ss.moments([0.01] * 8))

    def test_known_values(self):
        m = ss.moments([1.0, 2.0, 3.0, 4.0, 10.0])
        self.assertAlmostEqual(m["mean"], 4.0)
        self.assertAlmostEqual(m["sd"], math.sqrt(12.5))
        self.assertAlmostEqual(m["sharpe"], 4.0 / math.sqrt(12.5))
        # Hand-computed: g1 = 36 / 10**1.5, then g1 * sqrt(n * (n - 1)) / (n - 2).
        self.assertAlmostEqual(m["skew"], 1.6971, places=3)

    def test_symmetric_data_has_zero_skew(self):
        m = ss.moments([-2.0, -1.0, 0.0, 1.0, 2.0, 0.5, -0.5])
        self.assertAlmostEqual(m["skew"], 0.0, places=9)


class TradeStats(unittest.TestCase):
    def test_too_few_trades(self):
        self.assertEqual(ss.trade_stats([0.01] * 5), {"n": 5, "enough": False})

    def test_losing_book_has_no_track_record_length(self):
        out = ss.trade_stats([-0.02, 0.01, -0.03, 0.0, -0.01, 0.005, -0.02, -0.01, 0.0, -0.015])
        self.assertTrue(out["enough"])
        self.assertLess(out["sharpe"], 0)
        self.assertIsNone(out["min_trades"])
        self.assertLess(out["psr"], 0.5)

    def test_winning_book_reports_trades_needed(self):
        rets = [0.03, -0.01, 0.02, 0.04, -0.02, 0.03, 0.01, 0.02, -0.01, 0.03, 0.02, 0.0]
        out = ss.trade_stats(rets)
        self.assertGreater(out["sharpe"], 0)
        self.assertGreater(out["psr"], 0.9)
        self.assertGreater(out["min_trades"], 1)


if __name__ == "__main__":
    unittest.main()

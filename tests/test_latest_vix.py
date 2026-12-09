"""VIX falls back to Yahoo when the Schwab quote is missing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from stock_screener.data import prices  # noqa: E402


class _Ticker:
    def __init__(self, closes):
        self._closes = closes

    def history(self, **_kwargs):
        return pd.DataFrame({"Close": self._closes})


class LatestVix(unittest.TestCase):
    def test_schwab_quote_is_used_first(self):
        with mock.patch.object(prices, "_schwab_vix", return_value=22.1), mock.patch.object(
            prices.yf, "Ticker", side_effect=AssertionError("Yahoo should not be called")
        ):
            self.assertEqual(prices.latest_vix(source="schwab"), 22.1)

    def test_yahoo_backup_when_schwab_is_missing(self):
        for missing in (None, 0.0):
            with mock.patch.object(prices, "_schwab_vix", return_value=missing), mock.patch.object(
                prices.yf, "Ticker", return_value=_Ticker([21.0, 21.83])
            ):
                self.assertEqual(prices.latest_vix(source="schwab"), 21.83)

    def test_none_when_both_fail(self):
        with mock.patch.object(prices, "_schwab_vix", return_value=None), mock.patch.object(
            prices.yf, "Ticker", return_value=_Ticker([])
        ):
            self.assertIsNone(prices.latest_vix(source="schwab"))

    def test_yahoo_source_skips_schwab(self):
        with mock.patch.object(
            prices, "_schwab_vix", side_effect=AssertionError("Schwab should not be called")
        ), mock.patch.object(prices.yf, "Ticker", return_value=_Ticker([19.5])):
            self.assertEqual(prices.latest_vix(source="yahoo"), 19.5)


if __name__ == "__main__":
    unittest.main()

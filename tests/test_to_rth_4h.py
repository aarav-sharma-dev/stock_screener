"""Overnight / pre-market 30m bars must never reach the athdip 4h RSI input."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from stock_screener.data.schwab import to_rth_4h  # noqa: E402

NY = "America/New_York"


def _bars(stamps_ny, closes):
    idx = pd.DatetimeIndex([pd.Timestamp(s, tz=NY) for s in stamps_ny])
    df = pd.DataFrame(
        {
            "Open": closes,
            "High": [c + 0.5 for c in closes],
            "Low": [c - 0.5 for c in closes],
            "Close": closes,
            "Volume": [100] * len(closes),
        },
        index=idx,
    )
    return df


def _rth_session_30m(day, start_close=10.0):
    """Regular-session 30m bars 09:30..15:30 ET (13 bars), rising closes."""
    stamps = pd.date_range(f"{day} 09:30", f"{day} 15:30", freq="30min", tz=NY)
    closes = [start_close + i for i in range(len(stamps))]
    return [str(s) for s in stamps], closes


class ToRth4h(unittest.TestCase):
    def test_overnight_and_premarket_bars_are_dropped(self):
        day = "2026-12-08"
        rth_stamps, rth_closes = _rth_session_30m(day)
        extra_stamps = [
            f"{day} 04:00",
            f"{day} 08:00",
            f"{day} 09:00",
            f"{day} 16:00",
            f"{day} 19:30",
            f"{day} 21:00",
            f"{day} 23:30",
        ]
        extra_closes = [999.0] * len(extra_stamps)  # wildly different prices
        clean = to_rth_4h(_bars(rth_stamps, rth_closes))
        mixed = to_rth_4h(
            _bars(rth_stamps + extra_stamps, rth_closes + extra_closes)
        )
        pd.testing.assert_frame_equal(clean, mixed)

    def test_overnight_bar_does_not_move_next_session_bucket(self):
        # 21:00 ET on Sunday belongs to the Monday trade date under the 23/5
        # schedule. It must not create or alter a 4h bar on either day.
        sun_stamps = ["2026-12-06 21:00", "2026-12-06 23:30"]
        sun_closes = [500.0, 501.0]
        mon_stamps, mon_closes = _rth_session_30m("2026-12-07")
        out = to_rth_4h(
            _bars(sun_stamps + mon_stamps, sun_closes + mon_closes)
        )
        self.assertFalse(
            any(ts.date().isoformat() == "2026-12-06" for ts in out.index)
        )
        self.assertTrue(out["High"].max() < 100.0)

    def test_4h_buckets_are_0930_and_1330(self):
        day = "2026-12-08"
        stamps, closes = _rth_session_30m(day)
        out = to_rth_4h(_bars(stamps, closes))
        times = sorted(ts.tz_convert(NY).strftime("%H:%M") for ts in out.index)
        self.assertEqual(times, ["09:30", "13:30"])
        self.assertEqual(float(out["Close"].iloc[-1]), closes[-1])


if __name__ == "__main__":
    unittest.main()

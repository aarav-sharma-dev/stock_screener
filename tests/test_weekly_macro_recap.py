"""Tests for scripts/weekly_macro_recap.py (offline, no network calls)."""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import weekly_macro_recap as wmr  # noqa: E402


class WeekWindow(unittest.TestCase):
    def test_friday_night_points_to_coming_monday_to_friday(self):
        # Fri Dec 18, 2026 -> Mon Dec 21 .. Fri Dec 25, 2026
        self.assertEqual(wmr.next_week_window(date(2026, 12, 18)), (date(2026, 12, 21), date(2026, 12, 25)))

    def test_monday_points_to_following_week(self):
        self.assertEqual(wmr.next_week_window(date(2026, 12, 14)), (date(2026, 12, 21), date(2026, 12, 25)))

    def test_sunday_points_to_tomorrow_monday(self):
        self.assertEqual(wmr.next_week_window(date(2026, 12, 20)), (date(2026, 12, 21), date(2026, 12, 25)))

    def test_this_week_contains_reference_date(self):
        self.assertEqual(wmr.this_week_window(date(2026, 12, 16)), (date(2026, 12, 14), date(2026, 12, 18)))


class MarketStructure(unittest.TestCase):
    def test_christmas_week_2026_has_early_close_and_holiday(self):
        evs = wmr.market_structure_events(date(2026, 12, 21), date(2026, 12, 25))
        by_date = {e["date"]: e["name"] for e in evs}
        self.assertIn("early close", by_date[date(2026, 12, 24)].lower())
        self.assertIn("christmas", by_date[date(2026, 12, 25)].lower())

    def test_quad_witching_detected_on_third_friday_of_quarter_end(self):
        evs = wmr.market_structure_events(date(2026, 12, 14), date(2026, 12, 18))
        names = [e["name"] for e in evs]
        self.assertTrue(any("Quadruple Witching" in n for n in names))

    def test_non_quarter_third_friday_is_monthly_opex(self):
        # Jan 2027: 3rd Friday is Jan 15
        evs = wmr.market_structure_events(date(2027, 1, 11), date(2027, 1, 15))
        names = [e["name"] for e in evs]
        self.assertTrue(any("Monthly Options Expiration" in n for n in names))

    def test_thanksgiving_and_black_friday_2026(self):
        evs = wmr.market_structure_events(date(2026, 11, 23), date(2026, 11, 27))
        by_date = {e["date"]: e["name"] for e in evs}
        self.assertIn("thanksgiving", by_date[date(2026, 11, 26)].lower())
        self.assertIn("early close", by_date[date(2026, 11, 27)].lower())


class NormalizeAndFormat(unittest.TestCase):
    def test_utc_to_ct_and_headline_promotion(self):
        raw = [
            {
                "source": "bea",
                "eventName": "Personal Income and Outlays (PCE)",
                "importance": "high",
                "scheduledAt": "2026-12-23T13:30:00.000Z",
                "periodLabel": "November 2026",
                "previous": "2.8",
                "unit": "% y/y",
            },
            {
                "source": "fed",
                "eventName": "FOMC Minutes",
                "importance": "med",  # promoted to high by HEADLINE_KEYWORDS
                "scheduledAt": "2026-12-23T19:00:00.000Z",
                "periodLabel": "December 2026",
            },
            {
                "source": "treasury",
                "eventName": "Treasury auction: 20Y",
                "importance": "low",
                "scheduledAt": "2026-12-23T18:00:00.000Z",
            },
            {
                "source": "bls",
                "eventName": "Out-of-window CPI",
                "importance": "high",
                "scheduledAt": "2026-12-30T13:30:00.000Z",
            },
        ]
        norm = wmr.normalize_api_events(raw, date(2026, 12, 21), date(2026, 12, 25))
        self.assertEqual(len(norm), 3)
        fomc = next(e for e in norm if "FOMC" in e["name"])
        self.assertEqual(fomc["importance"], "high")
        self.assertIn("1:00 PM CT", fomc["time_ct"])
        self.assertIn("2:00 PM ET", fomc["time_ct"])

        text = wmr.format_recap(
            date(2026, 12, 21),
            date(2026, 12, 25),
            norm,
            earnings=[(date(2026, 12, 22), "MU")],
        )
        self.assertIn("Personal Income and Outlays (PCE)", text)
        self.assertIn("FOMC Minutes", text)
        self.assertNotIn("Treasury auction", text)  # low filtered out by default
        self.assertIn("Open paper-book earnings next week", text)
        self.assertIn("MU", text)
        self.assertIn("Risk note:", text)

    def test_warning_renders_when_api_fails(self):
        evs = wmr.market_structure_events(date(2026, 12, 21), date(2026, 12, 25))
        text = wmr.format_recap(
            date(2026, 12, 21),
            date(2026, 12, 25),
            evs,
            warning="Macro calendar API unavailable (Timeout); showing market calendar only.",
        )
        self.assertIn("Macro calendar API unavailable", text)
        self.assertIn("Christmas Day", text)


if __name__ == "__main__":
    unittest.main()

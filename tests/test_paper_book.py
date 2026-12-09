"""Paper-book rules: trigger-day entry, hold-10 and RSI exits. No market data."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import paper_book as pb  # noqa: E402


def _cal(n: int, start: str = "2026-11-02") -> list[str]:
    import pandas as pd

    days = pd.bdate_range(start, periods=n)
    return [d.strftime("%Y-%m-%d") for d in days]


def _go(state, session, ranked, cal, bars, rsi=None, allow=True):
    return pb.advance(
        state,
        session=session,
        ranked=ranked,
        allow_entries=allow,
        calendar=cal,
        bars=bars,
        rsi_by_ticker=rsi or {},
    )


class ExitRules(unittest.TestCase):
    def test_hold10_and_time_stop(self):
        self.assertIsNone(pb.exit_reason("hold10", 9, None))
        self.assertEqual(pb.exit_reason("hold10", 10, None), "hold10")
        self.assertEqual(pb.exit_reason("hold10", 20, None), "time20")

    def test_rsi_needs_a_later_close_above_50(self):
        self.assertIsNone(pb.exit_reason("rsi50", 0, 60))
        self.assertIsNone(pb.exit_reason("rsi50", 1, 50))
        self.assertEqual(pb.exit_reason("rsi50", 1, 50.1), "rsi50")

    def test_round_trip_cost(self):
        # 10 bps each way on a flat trade is a loss.
        self.assertLess(pb.net_return(100.0, 100.0), 0)


class Signals(unittest.TestCase):
    def test_only_the_trigger_day_enters(self):
        rows = [
            {"ticker": "NEW", "composite": 10, "trigger_date": "2026-11-20"},
            {"ticker": "OLD", "composite": 90, "trigger_date": "2026-11-19"},
            {"ticker": "mid", "composite": 50, "trigger_date": "2026-11-20 00:00:00"},
        ]
        got = pb.ranked_signals(rows, "2026-11-20")
        self.assertEqual([r["ticker"] for r in got], ["MID", "NEW"])


class Book(unittest.TestCase):
    def test_new_name_enters_both_main_books_at_the_close(self):
        cal = _cal(3)
        state = pb.new_state()
        bars = {"CCC": {cal[1]: 20.0}}
        _go(state, cal[1], [{"ticker": "CCC", "score": 5}], cal, bars)
        for name in ("hold10", "rsi50"):
            opens = state["books"][name]["open"]
            self.assertEqual([p["ticker"] for p in opens], ["CCC"])
            self.assertEqual(opens[0]["entry_px"], 20.0)
            self.assertEqual(opens[0]["entry_date"], cal[1])
        # Three sessions is short of the 20-session window, so the gated books skip.
        for name in ("hold10_low20", "rsi50_low20"):
            self.assertEqual(state["books"][name]["open"], [])

    def test_low20_books_need_the_trigger_close_to_be_a_20_session_low(self):
        cal = _cal(21)
        # Flat history, then a new low on the last session.
        lows = {d: 100.0 for d in cal}
        lows[cal[-1]] = 90.0
        state = pb.new_state()
        bars = {"LOW": lows}
        _go(state, cal[-1], [{"ticker": "LOW", "score": 1}], cal, bars)
        for name in ("hold10", "rsi50", "hold10_low20", "rsi50_low20"):
            self.assertEqual(
                [p["ticker"] for p in state["books"][name]["open"]], ["LOW"], name
            )

    def test_low20_books_skip_a_name_that_is_not_at_a_20_session_low(self):
        cal = _cal(21)
        # The prior session was lower, so today's close is not the 20-session low.
        px = {d: 100.0 for d in cal}
        px[cal[-2]] = 80.0
        px[cal[-1]] = 90.0
        state = pb.new_state()
        bars = {"NOT": px}
        _go(state, cal[-1], [{"ticker": "NOT", "score": 1}], cal, bars)
        self.assertEqual([p["ticker"] for p in state["books"]["hold10"]["open"]], ["NOT"])
        self.assertEqual([p["ticker"] for p in state["books"]["rsi50"]["open"]], ["NOT"])
        self.assertEqual(state["books"]["hold10_low20"]["open"], [])
        self.assertEqual(state["books"]["rsi50_low20"]["open"], [])

    def test_low20_books_use_the_same_exits_as_their_main_book(self):
        cal = _cal(31)
        # Steadily falling closes: the trigger session (index 19) is the 20-session low.
        bars = {"DRP": {d: 150.0 - i * 0.5 for i, d in enumerate(cal)}}
        rsi = {"DRP": {d: 40.0 for d in cal}}  # never above 50, so rsi50 never fires
        state = pb.new_state()
        _go(state, cal[19], [{"ticker": "DRP", "score": 1}], cal, bars, rsi)
        _go(state, cal[29], [], cal, bars, rsi, allow=False)
        self.assertEqual(
            [t["reason"] for t in state["books"]["hold10_low20"]["closed"]], ["hold10"]
        )
        self.assertEqual(state["books"]["rsi50_low20"]["open"][0]["ticker"], "DRP")
        self.assertEqual(state["books"]["rsi50_low20"]["closed"], [])

    def test_hold10_exits_on_the_tenth_session(self):
        cal = _cal(12)
        state = pb.new_state()
        bars = {"AAA": {d: 100.0 + i for i, d in enumerate(cal)}}
        rsi = {"AAA": {d: 40.0 for d in cal}}
        _go(state, cal[0], [{"ticker": "AAA", "score": 1}], cal, bars, rsi)
        _go(state, cal[10], [], cal, bars, rsi, allow=False)
        closed = state["books"]["hold10"]["closed"]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["exit_date"], cal[10])
        self.assertEqual(closed[0]["held"], 10)
        self.assertEqual(closed[0]["reason"], "hold10")
        self.assertEqual(state["books"]["rsi50"]["open"][0]["ticker"], "AAA")

    def test_rsi_exits_and_can_reenter_same_close(self):
        cal = _cal(4)
        state = pb.new_state()
        bars = {"AAA": {d: 50.0 for d in cal}}
        rsi = {"AAA": {cal[0]: 30.0, cal[1]: 55.0, cal[2]: 55.0}}
        _go(state, cal[0], [{"ticker": "AAA", "score": 1}], cal, bars, rsi)
        _go(state, cal[1], [{"ticker": "AAA", "score": 1}], cal, bars, rsi)
        closed = state["books"]["rsi50"]["closed"]
        self.assertEqual(closed[0]["reason"], "rsi50")
        self.assertEqual(closed[0]["exit_date"], cal[1])
        self.assertEqual(state["books"]["rsi50"]["open"][0]["entry_date"], cal[1])
        # Still inside its 10-session hold, so the hold book keeps the first lot.
        self.assertEqual(state["books"]["hold10"]["open"][0]["entry_date"], cal[0])
        self.assertEqual(len(state["books"]["hold10"]["open"]), 1)

    def test_same_session_does_not_open_twice(self):
        cal = _cal(2)
        state = pb.new_state()
        bars = {"AAA": {cal[0]: 10.0}}
        ranked = [{"ticker": "AAA", "score": 1}]
        _go(state, cal[0], ranked, cal, bars)
        _go(state, cal[0], ranked, cal, bars)
        self.assertEqual(len(state["books"]["hold10"]["open"]), 1)

    def test_eleventh_name_is_skipped(self):
        cal = _cal(2)
        state = pb.new_state()
        names = [f"T{i:02d}" for i in range(11)]
        bars = {n: {cal[0]: 10.0} for n in names}
        ranked = [{"ticker": n, "score": 100 - i} for i, n in enumerate(names)]
        _go(state, cal[0], ranked, cal, bars)
        held = [p["ticker"] for p in state["books"]["hold10"]["open"]]
        self.assertEqual(held, names[:10])
        self.assertNotIn("T10", held)

    def test_old_state_files_drop_the_seed_fields(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.json"
            path.write_text(
                json.dumps({"seeded": True, "ineligible": ["X"], "books": {}}),
                encoding="utf-8",
            )
            state = pb.load_state(path)
        self.assertNotIn("ineligible", state)
        self.assertNotIn("seeded", state)
        self.assertEqual(set(state["books"]), set(pb.BOOKS))


class MomentumExit(unittest.TestCase):
    def test_rsi_with_long_stop_waits_past_20_sessions(self):
        self.assertIsNone(pb.exit_reason("rsi50_t42", 20, 40))
        self.assertIsNone(pb.exit_reason("rsi50_t42", 41, 40))
        self.assertEqual(pb.exit_reason("rsi50_t42", 42, 40), "time42")
        self.assertEqual(pb.exit_reason("rsi50_t42", 3, 50.1), "rsi50")
        self.assertIsNone(pb.exit_reason("rsi50_t42", 0, 60))

    def test_default_rsi_exit_still_stops_at_20(self):
        self.assertEqual(pb.exit_reason("rsi50", 20, 40), "time20")


def _universe(cal, n=9):
    """Names with growth strengthening in the ticker number, so M0 is the weakest."""
    bars = {"SPY": {d: 100.0 for d in cal}}
    for k in range(n):
        # Close 252 sessions back is 100; close 126 sessions back is 100 * (1 + 0.1 * k).
        px = {}
        for i, d in enumerate(cal):
            if i == len(cal) - 1 - pb.MOM_LONG_SESSIONS:
                px[d] = 100.0
            elif i == len(cal) - 1 - pb.MOM_RECENT_SESSIONS:
                px[d] = 100.0 * (1.0 + 0.1 * k)
            else:
                px[d] = 100.0
        bars[f"M{k}"] = px
    return bars


class Momentum(unittest.TestCase):
    def test_return_needs_both_closes(self):
        cal = _cal(pb.MOM_LONG_SESSIONS + 5)
        bars = _universe(cal)
        session = cal[-1]
        self.assertAlmostEqual(pb.momentum_return("M5", session, cal, bars), 0.5)
        self.assertIsNone(pb.momentum_return("NOPE", session, cal, bars))
        self.assertIsNone(pb.momentum_return("M5", cal[10], cal, bars))  # too little history

    def test_percentile_is_share_of_universe_at_or_below(self):
        cal = _cal(pb.MOM_LONG_SESSIONS + 5)
        bars = _universe(cal, n=9)  # M0..M8, returns 0.0 .. 0.8
        got = pb.momentum_percentiles(cal[-1], cal, bars, ["M0", "M2", "M8"])
        self.assertAlmostEqual(got["M0"], 1 / 9)
        self.assertAlmostEqual(got["M2"], 3 / 9)
        self.assertAlmostEqual(got["M8"], 1.0)

    def test_name_without_history_is_left_out(self):
        cal = _cal(pb.MOM_LONG_SESSIONS + 5)
        bars = _universe(cal)
        got = pb.momentum_percentiles(cal[-1], cal, bars, ["M8", "IPO"])
        self.assertIn("M8", got)
        self.assertNotIn("IPO", got)

    def test_outside_name_ranks_against_the_universe_with_other_bars(self):
        cal = _cal(pb.MOM_LONG_SESSIONS + 5)
        bars = _universe(cal, n=9)
        extra = {"EXTRA": dict(bars["M8"])}  # same return as the strongest name
        got = pb.momentum_percentiles(cal[-1], cal, bars, ["EXTRA"], other_bars=extra)
        self.assertAlmostEqual(got["EXTRA"], 1.0)


FWD = "2026-12-07"


class MomentumBooks(unittest.TestCase):
    def _setup(self, n=4):
        cal = _cal(30, "2026-11-23")  # 2026-12-07 is index 10
        self.assertEqual(cal[10], FWD)
        names = [f"N{i}" for i in range(n)]
        bars = {nm: {cal[10]: 10.0} for nm in names}
        return cal, names, bars

    def _ranked(self, names, depths=None):
        depths = depths or {}
        return [
            {"ticker": nm, "score": 90 - i, "pct_from_ath": depths.get(nm)}
            for i, nm in enumerate(names)
        ]

    def test_only_top_third_enters_and_score_order_is_kept(self):
        cal, names, bars = self._setup(4)
        mom = {"N0": 0.5, "N1": 0.9, "N2": 0.66, "N3": 0.95}  # 0.66 is just under 2/3
        state = pb.new_state()
        pb.advance(
            state, session=FWD, ranked=self._ranked(names), allow_entries=True,
            calendar=cal, bars=bars, rsi_by_ticker={}, momentum=mom,
        )
        got = [p["ticker"] for p in state["books"]["mom_rsi42"]["open"]]
        self.assertEqual(got, ["N1", "N3"])
        self.assertAlmostEqual(state["books"]["mom_rsi42"]["open"][0]["mom_rank"], 0.9)
        # The other books ignore momentum.
        self.assertEqual(len(state["books"]["rsi50"]["open"]), 4)

    def test_depth_book_takes_the_deepest_first_when_slots_are_short(self):
        cal, names, bars = self._setup(4)
        mom = {nm: 0.9 for nm in names}
        depths = {"N0": -8.0, "N1": -30.0, "N2": -15.0, "N3": None}
        state = pb.new_state()
        state["max_positions"] = 2
        pb.advance(
            state, session=FWD, ranked=self._ranked(names, depths), allow_entries=True,
            calendar=cal, bars=bars, rsi_by_ticker={}, momentum=mom,
        )
        self.assertEqual(
            [p["ticker"] for p in state["books"]["mom_depth_rsi42"]["open"]], ["N1", "N2"]
        )
        # Same gate, score order: the two highest scores.
        self.assertEqual(
            [p["ticker"] for p in state["books"]["mom_rsi42"]["open"]], ["N0", "N1"]
        )

    def test_missing_depth_sorts_as_zero(self):
        cal, names, bars = self._setup(3)
        mom = {nm: 0.9 for nm in names}
        depths = {"N0": -5.0, "N1": None, "N2": -1.0}
        state = pb.new_state()
        state["max_positions"] = 3
        pb.advance(
            state, session=FWD, ranked=self._ranked(names, depths), allow_entries=True,
            calendar=cal, bars=bars, rsi_by_ticker={}, momentum=mom,
        )
        self.assertEqual(
            [p["ticker"] for p in state["books"]["mom_depth_rsi42"]["open"]],
            ["N0", "N2", "N1"],
        )

    def test_momentum_books_never_enter_before_their_start(self):
        cal, names, bars = self._setup(2)
        early = cal[9]
        bars = {nm: {early: 10.0} for nm in names}
        state = pb.new_state()
        pb.advance(
            state, session=early, ranked=self._ranked(names), allow_entries=True,
            calendar=cal, bars=bars, rsi_by_ticker={},
            momentum={nm: 0.99 for nm in names},
        )
        for name in pb.MOMENTUM_BOOKS:
            self.assertEqual(state["books"][name]["open"], [], name)
        self.assertEqual(len(state["books"]["rsi50"]["open"]), 2)

    def test_missing_momentum_skips_and_says_so(self):
        cal, names, bars = self._setup(2)
        state = pb.new_state()
        notes = pb.advance(
            state, session=FWD, ranked=self._ranked(names), allow_entries=True,
            calendar=cal, bars=bars, rsi_by_ticker={}, momentum=None,
        )
        for name in pb.MOMENTUM_BOOKS:
            self.assertEqual(state["books"][name]["open"], [], name)
            self.assertTrue(any(name in n and "unavailable" in n for n in notes), name)
        self.assertEqual(len(state["books"]["hold10"]["open"]), 2)

    def test_momentum_books_hold_past_20_sessions_until_rsi_or_42(self):
        cal = _cal(60, "2026-12-07")
        bars = {"AAA": {d: 50.0 for d in cal}}
        rsi = {"AAA": {d: 40.0 for d in cal}}  # never above 50
        state = pb.new_state()
        pb.advance(
            state, session=cal[0], ranked=[{"ticker": "AAA", "score": 1, "pct_from_ath": -10.0}],
            allow_entries=True, calendar=cal, bars=bars, rsi_by_ticker=rsi,
            momentum={"AAA": 0.9},
        )
        pb.advance(
            state, session=cal[25], ranked=[], allow_entries=False,
            calendar=cal, bars=bars, rsi_by_ticker=rsi,
        )
        # The 20-session books are done; the 42-session momentum books are not.
        self.assertEqual(state["books"]["rsi50"]["closed"][0]["reason"], "time20")
        self.assertEqual(state["books"]["mom_rsi42"]["closed"], [])
        pb.advance(
            state, session=cal[45], ranked=[], allow_entries=False,
            calendar=cal, bars=bars, rsi_by_ticker=rsi,
        )
        closed = state["books"]["mom_rsi42"]["closed"]
        self.assertEqual([t["reason"] for t in closed], ["time42"])
        self.assertEqual(closed[0]["held"], 42)


class MomentumLoader(unittest.TestCase):
    SESSION = "2026-12-04"
    UNIVERSE = [f"M{k}" for k in range(9)]

    @staticmethod
    def _frames(names, n=pb.MOM_LONG_SESSIONS + 8, end="2026-12-04"):
        """Flat closes, except the close 126 sessions back is 100 * (1 + 0.1 k) for M<k>."""
        import pandas as pd

        idx = pd.bdate_range(end=end, periods=n)
        out = {}
        for name in names:
            close = [100.0] * n
            if name.startswith("M"):
                close[n - 1 - pb.MOM_RECENT_SESSIONS] = 100.0 * (1.0 + 0.1 * int(name[1:]))
            out[name] = pd.DataFrame({"Close": close}, index=idx)
        return out

    def _load(self, *, schwab, yahoo, tickers=("M8",)):
        """Run load_momentum with fake sources. ``schwab``/``yahoo`` are callables or frames."""
        import tempfile
        from unittest import mock

        yahoo_calls: list[list[str]] = []

        def fake_schwab(names, *args, **kwargs):
            if isinstance(schwab, Exception):
                raise schwab
            return schwab(names) if callable(schwab) else schwab

        def fake_yahoo(names, years=2):
            yahoo_calls.append(list(names))
            if isinstance(yahoo, Exception):
                raise yahoo
            return {n: f for n, f in self._frames(names).items()}

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
            "stock_screener.data.universe.resolve_universe", return_value=self.UNIVERSE
        ), mock.patch.object(pb, "fetch_schwab_history", fake_schwab), mock.patch.object(
            pb, "fetch_yahoo_frames", fake_yahoo
        ):
            ranks, note = pb.load_momentum(
                self.SESSION, list(tickers), {}, cache_path=Path(tmp) / "mom.json"
            )
        return ranks, note, yahoo_calls

    def test_schwab_is_used_first_and_yahoo_is_not_called(self):
        ranks, note, yahoo_calls = self._load(
            schwab=lambda n: (self._frames(n), None), yahoo=AssertionError("no Yahoo")
        )
        self.assertIsNone(note)
        self.assertEqual(yahoo_calls, [])
        self.assertAlmostEqual(ranks["M8"], 1.0)

    def test_dead_schwab_login_falls_back_to_yahoo_and_says_so(self):
        ranks, note, yahoo_calls = self._load(schwab=RuntimeError("login"), yahoo=None)
        self.assertEqual(len(yahoo_calls), 1)
        self.assertIn("Schwab failed (RuntimeError)", note)
        self.assertIn("Yahoo", note)
        self.assertAlmostEqual(ranks["M8"], 1.0)

    def test_only_names_schwab_missed_go_to_yahoo(self):
        def partial(names):
            frames = self._frames(names)
            frames["M0"] = None  # an error for one name
            frames["M1"] = frames["M1"].iloc[:50]  # too little history
            return frames, "SchwabAPIError"

        ranks, note, yahoo_calls = self._load(schwab=partial, yahoo=None)
        self.assertEqual(yahoo_calls, [["M0", "M1"]])
        self.assertIn("2 of 10 names", note)
        self.assertAlmostEqual(ranks["M8"], 1.0)

    def test_short_schwab_history_everywhere_uses_yahoo(self):
        def short(names):
            return {n: f.iloc[:50] for n, f in self._frames(names).items()}, None

        ranks, note, yahoo_calls = self._load(schwab=short, yahoo=None)
        self.assertEqual(len(yahoo_calls[0]), 10)
        self.assertIn("history too short", note)
        self.assertAlmostEqual(ranks["M8"], 1.0)

    def test_both_sources_failing_is_reported_not_raised(self):
        ranks, note, _ = self._load(schwab=RuntimeError("login"), yahoo=OSError("no network"))
        self.assertIsNone(ranks)
        self.assertIn("momentum books skipped", note)

    def test_schwab_loop_stops_after_repeated_errors(self):
        from unittest import mock

        calls = []

        def boom(symbol, **kwargs):
            calls.append(symbol)
            raise RuntimeError("401")

        with mock.patch("stock_screener.data.schwab.get_client", return_value=object()), mock.patch(
            "stock_screener.data.schwab.price_history_daily", boom
        ):
            frames, err = pb.fetch_schwab_history(["A", "B", "C", "D", "E"])
        self.assertEqual(calls, ["A", "B", "C"])
        self.assertEqual(err, "RuntimeError")
        self.assertNotIn("D", frames)

    def test_schwab_loop_resets_the_error_streak_on_success(self):
        from unittest import mock

        def flaky(symbol, **kwargs):
            if symbol in ("B", "D"):
                raise RuntimeError("one bad symbol")
            return "ok"

        with mock.patch("stock_screener.data.schwab.get_client", return_value=object()), mock.patch(
            "stock_screener.data.schwab.price_history_daily", flaky
        ):
            frames, _ = pb.fetch_schwab_history(["A", "B", "C", "D", "E"])
        self.assertEqual(set(frames), {"A", "B", "C", "D", "E"})
        self.assertIsNone(frames["B"])
        self.assertEqual(frames["E"], "ok")

    def test_cached_ranks_are_reused_for_the_same_session(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mom.json"
            path.write_text(
                json.dumps({"session": "2026-12-07", "covered": ["AAA"], "ranks": {"AAA": 0.8}}),
                encoding="utf-8",
            )
            original = pb.fetch_yahoo_frames

            def boom(tickers, years=2):
                raise AssertionError("should not fetch")

            pb.fetch_yahoo_frames = boom
            try:
                ranks, note = pb.load_momentum("2026-12-07", ["AAA"], {}, cache_path=path)
            finally:
                pb.fetch_yahoo_frames = original
        self.assertEqual(ranks, {"AAA": 0.8})
        self.assertIsNone(note)


class PriceSource(unittest.TestCase):
    def setUp(self):
        self._saved = (pb.fetch_frames, pb.fetch_yahoo_frames)

    def tearDown(self):
        pb.fetch_frames, pb.fetch_yahoo_frames = self._saved

    def test_schwab_is_used_when_it_works(self):
        pb.fetch_frames = lambda tickers: {"SPY": "schwab"}
        pb.fetch_yahoo_frames = lambda tickers: self.fail("should not call Yahoo")
        frames, note = pb.load_prices(["SPY"])
        self.assertEqual(frames, {"SPY": "schwab"})
        self.assertIsNone(note)

    def test_yahoo_fallback_says_schwab_failed(self):
        def broken(tickers):
            raise ConnectionError("token expired")

        pb.fetch_frames = broken
        pb.fetch_yahoo_frames = lambda tickers: {"SPY": "yahoo"}
        frames, note = pb.load_prices(["SPY"])
        self.assertEqual(frames, {"SPY": "yahoo"})
        self.assertIn("Schwab daily history failed (ConnectionError)", note)
        self.assertIn("used Yahoo daily closes", note)
        self.assertNotIn("token expired", note)  # no raw error text in the note

    def test_both_failing_raises(self):
        def broken(tickers):
            raise ConnectionError("x")

        pb.fetch_frames = broken
        pb.fetch_yahoo_frames = broken
        with self.assertRaises(RuntimeError):
            pb.load_prices(["SPY"])


if __name__ == "__main__":
    unittest.main()

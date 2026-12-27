"""Offline tests for the Nusantara Forex Desk bot and bind script.

Run with:  python3 -m unittest test_bot -v
No network, no API key: signals, caps, planning, market hours and the
bind nonce are all pure functions.
"""

import math
import re
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

import bind
import bot

NY = ZoneInfo("America/New_York")
PRICES = {
    "EUR-USD.MASSIVE_FX": 1.08,
    "GBP-USD.MASSIVE_FX": 1.27,
    "AUD-USD.MASSIVE_FX": 0.65,
    "USD-JPY.MASSIVE_FX": 157.0,
    "USD-CAD.MASSIVE_FX": 1.40,
    "USD-CHF.MASSIVE_FX": 0.88,
}


def rising(n=96, start=1.05, step=0.0004):
    return [start + step * i for i in range(n)]


def falling(n=96, start=1.10, step=0.0004):
    return [start - step * i for i in range(n)]


class SignalTests(unittest.TestCase):
    def test_uptrend_scores_positive(self):
        self.assertGreater(bot.pair_score(rising()), 0.1)

    def test_downtrend_scores_negative(self):
        self.assertLess(bot.pair_score(falling()), -0.1)

    def test_short_history_is_flat(self):
        self.assertEqual(bot.pair_score([1.08] * 10), 0.0)

    def test_score_stays_bounded(self):
        wild = [1.0 + 0.05 * math.sin(i) for i in range(96)]
        self.assertLessEqual(abs(bot.pair_score(wild)), 1.0)


class WeightTests(unittest.TestCase):
    def test_caps_hold_at_max_conviction(self):
        scores = {s: 1.0 for s in bot.PAIRS}
        weights = bot.target_weights(scores, 1.0)
        self.assertLessEqual(sum(abs(w) for w in weights.values()),
                             bot.GROSS_CAP + 1e-9)
        for weight in weights.values():
            self.assertLessEqual(abs(weight), bot.PAIR_CAP + 1e-9)

    def test_flat_signal_keeps_starter_legs(self):
        weights = bot.target_weights({s: 0.0 for s in bot.PAIRS}, 1.0)
        self.assertTrue(all(w == bot.STARTER for w in weights.values()))

    def test_brake_zero_flattens(self):
        weights = bot.target_weights({s: 0.9 for s in bot.PAIRS}, 0.0)
        self.assertTrue(all(w == 0.0 for w in weights.values()))

    def test_short_signal_shorts(self):
        weights = bot.target_weights({s: -0.9 for s in bot.PAIRS}, 1.0)
        self.assertTrue(all(w < 0 for w in weights.values()))


class PlanTests(unittest.TestCase):
    def test_first_cycle_opens_every_leg(self):
        weights = bot.target_weights({s: 0.5 for s in bot.PAIRS}, 1.0)
        deltas = bot.plan_orders(weights, {}, PRICES, 100_000.0)
        self.assertEqual(len(deltas), len(bot.PAIRS))
        for delta in deltas.values():
            self.assertLessEqual(abs(delta), bot.ORDER_CAP * 100_000.0)

    def test_at_target_still_plans_two_nudges(self):
        weights = {s: 0.05 for s in bot.PAIRS}
        held = {}
        for symbol, price in PRICES.items():
            usd = weights[symbol] * 100_000.0
            held[symbol] = usd if symbol.startswith("USD-") else usd / price
        deltas = bot.plan_orders(weights, held, PRICES, 100_000.0)
        self.assertGreaterEqual(len(deltas), 2)

    def test_usd_base_qty_is_whole_dollars(self):
        self.assertEqual(bot.qty_for_usd("USD-JPY.MASSIVE_FX", 5000.9, 157.0),
                         5000.0)

    def test_quote_usd_qty_floors(self):
        qty = bot.qty_for_usd("EUR-USD.MASSIVE_FX", 5400.0, 1.08)
        self.assertEqual(qty, 5000.0)

    def test_usd_value_round_trip(self):
        qty = bot.qty_for_usd("GBP-USD.MASSIVE_FX", 6350.0, 1.27)
        self.assertAlmostEqual(
            bot.usd_value("GBP-USD.MASSIVE_FX", qty, 1.27), 6350.0)


class MarketHoursTests(unittest.TestCase):
    def test_sunday_before_open_is_closed(self):
        # Sunday Dec 27 2026, 14:41 New York: before the 17:00 open.
        self.assertFalse(bot.market_open(datetime(2026, 12, 27, 14, 41, tzinfo=NY)))

    def test_sunday_evening_is_open(self):
        self.assertTrue(bot.market_open(datetime(2026, 12, 27, 18, 0, tzinfo=NY)))

    def test_rollover_pause_is_closed(self):
        self.assertFalse(bot.market_open(datetime(2026, 12, 29, 17, 5, tzinfo=NY)))

    def test_new_year_closure(self):
        self.assertFalse(bot.market_open(datetime(2026, 12, 31, 18, 0, tzinfo=NY)))
        self.assertFalse(bot.market_open(datetime(2027, 1, 1, 12, 0, tzinfo=NY)))
        self.assertFalse(bot.market_open(datetime(2027, 1, 3, 12, 0, tzinfo=NY)))
        self.assertTrue(bot.market_open(datetime(2027, 1, 3, 18, 0, tzinfo=NY)))

    def test_weekday_midday_is_open(self):
        self.assertTrue(bot.market_open(datetime(2026, 12, 29, 10, 0, tzinfo=NY)))


class BrakeAndBindTests(unittest.TestCase):
    def test_brake_thresholds(self):
        self.assertEqual(bot.brake_factor(100_000.0, 100_000.0), 1.0)
        self.assertEqual(bot.brake_factor(97_000.0, 100_000.0), 0.5)
        self.assertEqual(bot.brake_factor(94_000.0, 100_000.0), 0.0)

    def test_bind_nonce_shape_and_determinism(self):
        nonce = bind.bind_nonce("account-1", "agt_example")
        self.assertTrue(re.fullmatch(r"mf1:[a-z2-7]{40}", nonce))
        self.assertEqual(nonce, bind.bind_nonce("account-1", "agt_example"))
        self.assertNotEqual(nonce, bind.bind_nonce("account-2", "agt_example"))

    def test_only_fx_symbols(self):
        for symbol in bot.PAIRS:
            self.assertTrue(symbol.endswith(".MASSIVE_FX"))


if __name__ == "__main__":
    unittest.main()

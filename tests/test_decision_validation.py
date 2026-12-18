import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from atlas.analysis.decision_validation import DecisionRecord, evaluate_decisions


class DecisionValidationTests(unittest.TestCase):
    def setUp(self):
        self.t = datetime(2026, 1, 1, tzinfo=UTC)
        self.record = DecisionRecord(1, "BTC", "1h", self.t, 100, "LONG")
        self.candles = [
            SimpleNamespace(
                timestamp=self.t + timedelta(hours=i), high=101 + i, low=99 + i, close=100 + i
            )
            for i in range(1, 5)
        ]

    def test_strictly_future_and_directional_returns(self):
        result = evaluate_decisions([self.record], {("BTC", "1h"): self.candles}, horizons=(1, 2))[
            0
        ]
        self.assertEqual(result.samples, 1)
        self.assertAlmostEqual(result.evaluations[0].return_pct, 1.0)
        self.assertTrue(result.evaluations[0].correct)

    def test_short_direction_inverts_return(self):
        r = DecisionRecord(2, "BTC", "1h", self.t, 100, "SHORT")
        result = evaluate_decisions([r], {("BTC", "1h"): self.candles}, horizons=(1,))[0]
        self.assertAlmostEqual(result.evaluations[0].return_pct, -1.0)
        self.assertFalse(result.evaluations[0].correct)

    def test_pending_if_not_matured(self):
        result = evaluate_decisions(
            [self.record], {("BTC", "1h"): self.candles[:1]}, horizons=(4,)
        )[0]
        self.assertEqual(result.samples, 0)
        self.assertEqual(result.pending, 1)

    def test_reject_invalid_horizon_and_direction(self):
        with self.assertRaises(ValueError):
            evaluate_decisions([self.record], {}, horizons=(0,))
        bad = DecisionRecord(3, "BTC", "1h", self.t, 100, "WAIT")
        with self.assertRaises(ValueError):
            evaluate_decisions([bad], {}, horizons=(1,))


if __name__ == "__main__":
    unittest.main()

"""Thresholds of the forward_shadow_v1 input gate (2026-11-17 pre-mortem)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import forward_shadow_preflight as pf  # noqa: E402

REF = {"daily": 5571, "stk_factor": 5571, "daily_basic": 5571}


class MissingTest(unittest.TestCase):
    def full(self, **kw):
        c = {"ref": REF, "daily": 5572, "stk_factor": 5572, "daily_basic": 5572, "pit_universe": 5923}
        c.update(kw)
        return c

    def test_complete_day_passes(self):
        self.assertEqual(pf.missing(self.full()), [])

    def test_partial_daily_like_20261106_is_flagged(self):
        self.assertEqual(pf.missing(self.full(daily=4904)), ["daily"])

    def test_absent_inputs_are_flagged(self):
        self.assertEqual(pf.missing(self.full(daily_basic=0, pit_universe=0)), ["daily_basic", "pit_universe"])

    def test_absolute_floor_without_reference(self):
        self.assertEqual(pf.missing(self.full(ref={}, daily=3999)), ["daily"])


    def test_heal_skips_retired_short_track_runner_when_stk_factor_waived(self):
        import tempfile
        from unittest import mock

        c_init = self.full(stk_factor=0, stk_factor_waived="tdx_api daily", daily_basic=0, pit_universe=0)
        with tempfile.TemporaryDirectory() as tmpdir, \
             mock.patch.object(pf.rp, "STOCK_WORKING", Path(tmpdir)), \
             mock.patch.object(pf, "research_running", return_value=False), \
             mock.patch.object(pf, "run", return_value={"cmd": "-c", "rc": 1, "seconds": 1, "tail": ["err"]}) as mrun, \
             mock.patch.object(pf, "check", return_value=c_init):
            steps = pf.heal("20261208", c_init, 60)
        self.assertEqual(mrun.call_count, 1)
        self.assertEqual(steps[-1], {"skipped": "short_track_shadow_runner retired in zero-paid mode"})


if __name__ == "__main__":
    unittest.main()

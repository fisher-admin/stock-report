from __future__ import annotations

from datetime import datetime
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core7p_p1_enhancements as p1  # noqa: E402
import forward_shadow as fs  # noqa: E402
import forward_shadow_v2 as v2  # noqa: E402


def _make_df(n: int = 120) -> pd.DataFrame:
    codes = []
    for i in range(n):
        if i % 3 == 0:
            codes.append(f"60{i:04d}.SH")
        elif i % 3 == 1:
            codes.append(f"00{i:04d}.SZ")
        else:
            codes.append(f"30{i:04d}.SZ")
    scores = np.linspace(0.95, 0.05, n)
    inds = [f"SW{i % 10}" for i in range(n)]
    dedt_ttm = np.full(n, 1e8, dtype=float)
    dedt_yoy = np.full(n, 0.15, dtype=float)
    roe_dedt = np.full(n, 0.12, dtype=float)
    ocf_ttm = np.full(n, 5e7, dtype=float)
    ocf_app = np.ones(n, dtype=bool)
    return pd.DataFrame({
        "ts_code": codes,
        "name": [f"N{i}" for i in range(n)],
        "ind_sw1_name": inds,
        "close": np.full(n, 20.0),
        "core7p_native": scores,
        "dedt_ttm": dedt_ttm,
        "dedt_yoy": dedt_yoy,
        "roe_dedt": roe_dedt,
        "ocf_ttm": ocf_ttm,
        "ocf_applicable": ocf_app,
    })


class Core7PP1EnhancementsTests(unittest.TestCase):
    def test_strict_mandate_filtering_and_uniqueness(self):
        df = _make_df(10)
        rogue = pd.DataFrame({
            "ts_code": ["688001.SH", "830001.BJ", "430001.BJ", "920001.BJ"],
            "name": ["R1", "R2", "R3", "R4"],
            "ind_sw1_name": ["SW0"] * 4,
            "close": [20.0] * 4,
            "core7p_native": [0.99] * 4,
            "dedt_ttm": [1e9] * 4,
            "dedt_yoy": [0.5] * 4,
            "roe_dedt": [0.2] * 4,
            "ocf_ttm": [1e9] * 4,
            "ocf_applicable": [True] * 4,
        })
        mixed = pd.concat([rogue, df], ignore_index=True)
        clean = p1.filter_strict_mandate_df(mixed)
        self.assertEqual(len(clean), 10)
        self.assertTrue(all(not c.startswith(("688", "8", "4", "9")) for c in clean["ts_code"]))

        dup = pd.concat([df.iloc[:2], df.iloc[:1]], ignore_index=True)
        with self.assertRaises(ValueError):
            p1.filter_strict_mandate_df(dup)

    def test_b0_matches_v2_profit_order_and_replay_exact(self):
        df = _make_df(120)
        df.loc[df.index[::7], "dedt_ttm"] = -5e7
        df.loc[df.index[5], "dedt_ttm"] = np.nan
        self.assertEqual(p1.profit_order(df), v2.profit_order(df))

        cal = [f"202611{d:02d}" for d in range(1, 15)]
        codes = df["ts_code"].tolist()
        rng = np.random.default_rng(7)
        quotes = {}
        for d in cal[1:]:
            q_d = {}
            for j, c in enumerate(codes):
                r_po = float(rng.normal(0.001, 0.015))
                r_oc = float(rng.normal(0.0005, 0.015))
                r_cc = (1.0 + r_po) * (1.0 + r_oc) - 1.0
                can_buy = (j != 2)
                can_sell = (j != 9)
                q_d[c] = (r_po, r_oc, r_cc, can_buy, can_sell)
            quotes[d] = q_d

        decs_v2, decs_p1 = [], []
        for idx, d in enumerate(cal[:-1]):
            Lv2 = v2.book_lists(df, v2.PRODUCT_BOOK)
            Lp1 = p1.build_p1_book_list(df, mode="profit")
            decs_v2.append({
                "signal_date": d,
                "anchor": cal[0],
                "subbook": idx % 5,
                "universe": codes,
                "books": {v2.PRODUCT_BOOK: Lv2},
                "official_books": {v2.PRODUCT_BOOK: True},
                "degraded": False,
            })
            decs_p1.append({
                "signal_date": d,
                "anchor": cal[0],
                "subbook": idx % 5,
                "universe": codes,
                "books": {"B0_profitable_top25": Lp1},
                "official_books": {"B0_profitable_top25": True},
                "degraded": False,
            })

        with mock.patch.object(v2.fsm, "day_quotes", side_effect=lambda d, _st: quotes[d]), \
             mock.patch.object(v2.fsm, "_st", return_value=set()):
            rep_v2 = v2.replay(decs_v2, cal, cal[-1])
        rep_p1 = p1.replay_books(
            decs_p1, cal, cal[-1],
            {"B0_profitable_top25": p1.P1_STRATEGY_SPECS["B0_profitable_top25"]},
            quotes_override=quotes,
        )
        s_v2 = rep_v2[rep_v2["book"] == v2.PRODUCT_BOOK].set_index("date")
        s_p1 = rep_p1[rep_p1["book"] == "B0_profitable_top25"].set_index("date")
        self.assertEqual(list(s_v2.index), list(s_p1.index))
        for col in ("ret_9.6bp", "ret_15.1bp", "ret_20bp", "turnover", "n_hold"):
            np.testing.assert_allclose(s_v2[col].to_numpy(), s_p1[col].to_numpy(), rtol=0, atol=1e-14)

    def test_lever1_overnight_signal_strict_causality_and_gates(self):
        deadline = datetime(2026, 12, 7, 9, 30, tzinfo=fs.TZ)
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            # Missing -> unused
            r0 = p1.load_overnight_avoid_signal("20261204", sdir, deadline)
            self.assertFalse(r0["used"])
            self.assertEqual(r0["reason"], "missing")

            base_sig = {
                "signal_date": "20261204",
                "official": True,
                "test": False,
                "written_at": "2026-12-04T14:47:35+08:00",
                "avoid": {
                    "q05": ["600000.SH", "000001.SZ", "688001.SH"],
                    "q02": ["000001.SZ", "830001.BJ"],
                },
            }
            # test=True rejected
            (sdir / "20261204.json").write_text(json.dumps({**base_sig, "test": True}))
            self.assertEqual(p1.load_overnight_avoid_signal("20261204", sdir, deadline)["reason"], "test_signal")

            # official=False rejected
            (sdir / "20261204.json").write_text(json.dumps({**base_sig, "official": False}))
            self.assertEqual(p1.load_overnight_avoid_signal("20261204", sdir, deadline)["reason"], "non_official")

            # date mismatch rejected
            (sdir / "20261204.json").write_text(json.dumps({**base_sig, "signal_date": "20261203"}))
            self.assertEqual(p1.load_overnight_avoid_signal("20261204", sdir, deadline)["reason"], "signal_date_mismatch")

            # post-deadline rejected
            (sdir / "20261204.json").write_text(json.dumps({**base_sig, "written_at": "2026-12-07T09:30:01+08:00"}))
            self.assertEqual(p1.load_overnight_avoid_signal("20261204", sdir, deadline)["reason"], "written_after_deadline")

            # valid official signal accepted & strips non-mandate codes
            (sdir / "20261204.json").write_text(json.dumps(base_sig))
            ok = p1.load_overnight_avoid_signal("20261204", sdir, deadline)
            self.assertTrue(ok["used"])
            self.assertEqual(ok["q05"], {"600000.SH", "000001.SZ"})
            self.assertEqual(ok["q02"], {"000001.SZ"})

    def test_lever1_blocks_new_buys_in_q05_keeps_held_and_exit_q02_variant(self):
        df = _make_df(100)
        order = p1.profit_order(df)
        held_in_q05 = order[3]
        held_in_q02 = order[4]
        new_in_q05 = order[5]
        q05 = {held_in_q05, held_in_q02, new_in_q05}
        q02 = {held_in_q02}

        # Standard L1 (exit_q02=False): held stocks in q05/q02 stay in hold; new_in_q05 excluded from entry
        L_std = p1.build_p1_book_list(df, mode="profit", avoid_q05=q05, avoid_q02=q02, exit_q02=False)
        self.assertNotIn(new_in_q05, L_std["entry"])
        self.assertIn(held_in_q05, L_std["hold"])
        self.assertIn(held_in_q02, L_std["hold"])
        q = {c: (0.0, 0.0, 0.0, True, True) for c in order}
        tgt_std = p1.select_exec_targets(L_std, {held_in_q05, held_in_q02}, q)
        self.assertEqual(len(tgt_std), 25)
        self.assertIn(held_in_q05, tgt_std)
        self.assertIn(held_in_q02, tgt_std)
        self.assertNotIn(new_in_q05, tgt_std)

        # Variant L1b (exit_q02=True): held_in_q02 is removed from hold zone -> exited on rebalance
        L_ex = p1.build_p1_book_list(df, mode="profit", avoid_q05=q05, avoid_q02=q02, exit_q02=True)
        self.assertIn(held_in_q05, L_ex["hold"])
        self.assertNotIn(held_in_q02, L_ex["hold"])

    def test_daily_tail_proxy_zero_lookahead(self):
        dates = [f"202605{d:02d}" for d in range(1, 29)]
        codes = [f"60{i:04d}.SH" for i in range(40)]
        rng = np.random.default_rng(123)
        rows = []
        for d in dates:
            for c in codes:
                pc = 10.0
                lo = pc * float(rng.uniform(0.96, 0.99))
                hi = pc * float(rng.uniform(1.01, 1.05))
                cl = float(rng.uniform(lo, hi))
                amt = float(rng.uniform(1e4, 1e6))
                rows.append({"ts_code": c, "trade_date": d, "open": pc, "high": hi, "low": lo, "close": cl, "pre_close": pc, "vol": 1000.0, "amount": amt})
        px_full = pd.DataFrame(rows)
        sig_d = dates[22]
        res_past = p1.compute_daily_tail_proxy(px_full[px_full["trade_date"] <= sig_d], sig_d)
        # Mutate future rows wildly -> must have zero effect on signal_date D
        px_mut = px_full.copy()
        px_mut.loc[px_mut["trade_date"] > sig_d, "amount"] = 1e12
        px_mut.loc[px_mut["trade_date"] > sig_d, "close"] = 999.0
        res_with_future = p1.compute_daily_tail_proxy(px_mut, sig_d)
        self.assertGreater(res_past["n_q05"], 0)
        self.assertEqual(res_past["q05"], res_with_future["q05"])
        self.assertEqual(res_past["q02"], res_with_future["q02"])

    def test_lever2_open_gap_cap_skips_new_buys_and_keeps_1_over_n_cash_sleeve(self):
        df = _make_df(60)
        order = p1.profit_order(df)
        cal = ["20261102", "20261103", "20261104"]
        # Day 1 open: top 5 new buys open at +4.5% (> +3.0% cap); next 20 open at +1.0% (<= +3.0% cap)
        q_d1 = {}
        q_d2 = {}
        for idx, c in enumerate(order):
            gap = 0.045 if idx < 5 else 0.010
            q_d1[c] = (gap, 0.02, (1.0 + gap) * 1.02 - 1.0, True, True)
            # On Day 2, suppose we rebalance again; already-held stocks opening at +4.5% MUST NOT be skipped!
            q_d2[c] = (0.045, 0.01, 1.045 * 1.01 - 1.0, True, True)
        quotes = {"20261103": q_d1, "20261104": q_d2}

        L_gap = p1.build_p1_book_list(df, mode="profit", max_buy_gap=0.03)
        decs = [
            {
                "signal_date": "20261102",
                "anchor": "20261102",
                "subbook": 0,
                "universe": order,
                "books": {"L2": L_gap},
                "official_books": {"L2": True},
                "degraded": False,
            },
            {
                "signal_date": "20261103",
                "anchor": "20261102",
                "subbook": 0,
                "universe": order,
                "books": {"L2": L_gap},
                "official_books": {"L2": True},
                "degraded": False,
            },
        ]
        daily, det = p1.replay_books(
            decs, cal, "20261104",
            {"L2": {"max_buy_gap": 0.03}},
            sides={"0bp": 0.0, "9.6bp": 0.00096},
            h=1,
            quotes_override=quotes,
            return_details=True,
        )
        r_day1 = daily.loc[daily["book"] == "L2"].set_index("date").loc["20261103"]
        # 5 out of 25 skipped -> 20 stocks held, 5/25 = 20% sleeve in cash!
        self.assertEqual(float(r_day1["n_hold"]), 20.0)
        self.assertEqual(int(r_day1["n_skipped_gap"]), 5)
        # At 0bp: 20 stocks each earn +2% open-to-close (weight 0.80 * 1.02 = 0.816) + 0.20 cash = 1.016 (+1.6%)
        self.assertAlmostEqual(float(r_day1["ret_0bp"]), 0.80 * 0.02, places=12)

        # On Day 2 (20261104), the 20 ALREADY HELD stocks open at +4.5% -> kept (not skipped!), while the 5 unheld
        # stocks also open at +4.5% -> still skipped as new buys! So n_hold remains 20, skipped_gap == 5.
        r_day2 = daily.loc[daily["book"] == "L2"].set_index("date").loc["20261104"]
        self.assertEqual(float(r_day2["n_hold"]), 20.0)
        self.assertEqual(int(r_day2["n_skipped_gap"]), 5)

    def test_lever3_garp_quality_gate_financial_ocf_exemption_and_shortfall_fallback(self):
        df = _make_df(60)
        # Make only 15 stocks pass GARP; check financial exemption on row 0
        df["dedt_yoy"] = -0.10
        df["roe_dedt"] = 0.04
        df["ocf_ttm"] = -1e7
        df["ocf_applicable"] = True

        # Row 0: Bank (ocf_applicable=False, negative ocf_ttm, roe_dedt=0.10 >= 0.08) -> MUST PASS GARP
        df.loc[0, "ind_sw1_name"] = "银行"
        df.loc[0, "ocf_applicable"] = False
        df.loc[0, "roe_dedt"] = 0.10

        # Rows 1..14 (14 stocks across distinct industries): dedt_yoy > 0 and ocf_ttm > 0 -> PASS GARP
        for j in range(1, 15):
            df.loc[j, "dedt_yoy"] = 0.20
            df.loc[j, "ocf_ttm"] = 2e7

        # Row 15: dedt_yoy > 0, roe_dedt = 0.15, BUT non-financial with ocf_ttm <= 0 -> MUST FAIL GARP (fallback only)
        df.loc[15, "dedt_yoy"] = 0.30
        df.loc[15, "roe_dedt"] = 0.15
        df.loc[15, "ocf_ttm"] = -1.0

        L_garp = p1.build_p1_book_list(df, mode="garp")
        self.assertEqual(L_garp["n_garp_eligible"], 15)
        self.assertEqual(L_garp["raw_garp_shortfall"], 10)
        self.assertEqual(L_garp["garp_shortfall"], 10)
        self.assertIn(df.loc[0, "ts_code"], L_garp["hold"])
        self.assertNotIn(df.loc[15, "ts_code"], L_garp["hold"])  # hold zone strictly within GARP set!
        # Entry list has all 15 GARP names first, followed by profit_only fallback names to fill up to 25
        self.assertEqual(set(L_garp["entry"][:15]), set(df.loc[0:14, "ts_code"]))
        tgt = p1.select_constrained_target(L_garp["entry"], L_garp["industry"], set(), hold_order=L_garp["hold_order"])
        self.assertEqual(len(tgt), 25)
        self.assertTrue(set(df.loc[0:14, "ts_code"]).issubset(set(tgt)))


    def test_combined_hybrid_lever_simultaneous_garp_avoid_and_gap_cap(self):
        df = _make_df(80)
        # Mark row 2 as failing GARP (negative ocf_ttm on non-financial)
        df.loc[2, "ocf_ttm"] = -1.0
        bad_garp_code = df.loc[2, "ts_code"]
        # Mark row 0 as in overnight avoid.q05
        avoid_code = df.loc[0, "ts_code"]
        L_comb = p1.build_p1_book_list(df, mode="garp", avoid_q05={avoid_code}, max_buy_gap=0.03)
        self.assertNotIn(avoid_code, L_comb["entry"])
        self.assertNotIn(bad_garp_code, L_comb["entry"][:30])

        cal = ["20261116", "20261117"]
        codes = df["ts_code"].tolist()
        # Top 2 planned buys open at +5.0% (> +3% cap)
        top2 = set(L_comb["entry"][:2])
        q = {
            c: ((0.05 if c in top2 else 0.005), 0.01, (1.05 if c in top2 else 1.005) * 1.01 - 1.0, True, True)
            for c in codes
        }
        decs = [{
            "signal_date": "20261116",
            "anchor": "20261116",
            "subbook": 0,
            "universe": codes,
            "books": {"C": L_comb},
            "official_books": {"C": True},
            "degraded": False,
        }]
        daily, det = p1.replay_books(
            decs, cal, "20261117", {"C": {"max_buy_gap": 0.03}},
            sides={"0bp": 0.0}, h=1, quotes_override={"20261117": q}, return_details=True,
        )
        row = daily[daily["book"] == "C"].iloc[0]
        self.assertEqual(float(row["n_hold"]), 23.0)
        self.assertEqual(int(row["n_skipped_gap"]), 2)
        self.assertAlmostEqual(float(row["cash_share"]), round(2.0 / (23.0 * 1.01 + 2.0), 6), places=5)

    def test_corrupt_overnight_avoid_element_fails_closed(self):
        deadline = datetime(2026, 12, 7, 9, 30, tzinfo=fs.TZ)
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td)
            bad = {
                "signal_date": "20261204",
                "official": True,
                "test": False,
                "written_at": "2026-12-04T14:47:35+08:00",
                "avoid": {"q05": ["600000.SH", 123], "q02": ["000001.SZ"]},
            }
            (sdir / "20261204.json").write_text(json.dumps(bad))
            res = p1.load_overnight_avoid_signal("20261204", sdir, deadline)
            self.assertFalse(res["used"])
            self.assertEqual(res["reason"], "corrupt_avoid_element")

    def test_stock_roundtrip_waits_for_delayed_unfreeze_matches_open_to_open_bench_and_filters_window(self):
        df = _make_df(30)
        codes = df["ts_code"].tolist()
        L_first = p1.build_p1_book_list(df, mode="profit", size=2, hold_rank=2, cap=2)
        df2 = df.copy()
        df2["core7p_native"] = np.linspace(0.05, 0.95, 30)
        L_second = p1.build_p1_book_list(df2, mode="profit", size=2, hold_rank=2, cap=2)

        c_sellable = L_first["entry"][0]
        c_frozen = L_first["entry"][1]
        cal = ["20261102", "20261103", "20261104", "20261105"]
        q1 = {c: (0.0, (0.10 if c == c_sellable else (-0.05 if c == c_frozen else 0.0)), 0.0, True, True) for c in codes}
        q2 = {
            c: (
                (0.02 if c == c_sellable else (-0.10 if c == c_frozen else 0.01)),
                0.0,
                (-0.10 if c == c_frozen else 0.01),
                True,
                (c != c_frozen),
            )
            for c in codes
        }
        q3 = {c: ((-0.03 if c == c_frozen else 0.0), 0.0, 0.0, True, True) for c in codes}

        decs = [
            {"signal_date": "20261102", "anchor": "20261102", "subbook": 0, "universe": codes, "books": {"B0_profitable_top25": L_first}, "official_books": {"B0_profitable_top25": True}, "degraded": False},
            {"signal_date": "20261103", "anchor": "20261102", "subbook": 0, "universe": codes, "books": {"B0_profitable_top25": L_second}, "official_books": {"B0_profitable_top25": True}, "degraded": False},
        ]
        daily, det = p1.replay_books(
            decs, cal, "20261105", {"B0_profitable_top25": {"max_buy_gap": None}},
            sides={"9.6bp": 0.0}, h=1, quotes_override={"20261103": q1, "20261104": q2, "20261105": q3}, return_details=True,
        )
        rts = det["completed_roundtrips"]["B0_profitable_top25"]
        by_c = {r["ts_code"]: r for r in rts}
        self.assertEqual(by_c[c_sellable]["exit_date"], "20261104")
        self.assertFalse(by_c[c_sellable]["delayed_unfreeze"])
        self.assertAlmostEqual(by_c[c_sellable]["stock_ret"], 1.10 * 1.02 - 1.0, places=12)
        self.assertEqual(by_c[c_frozen]["exit_date"], "20261105")
        self.assertTrue(by_c[c_frozen]["delayed_unfreeze"])
        self.assertAlmostEqual(by_c[c_frozen]["stock_ret"], 0.95 * 0.90 * 0.97 - 1.0, places=12)

        m_short = p1.summarize_window_metrics(daily, ["B0_profitable_top25"], replay_details=det, date_min="20261103", date_max="20261104")
        b_m = m_short["books"]["B0_profitable_top25"]
        self.assertEqual(b_m["stock_level"]["completed_roundtrips_in_window"]["n_completed_roundtrips_in_window"], 1)
        self.assertIsNone(b_m["costs"]["9.6bp"]["ann_arith_net_pct"])
        self.assertIsNone(b_m["costs"]["9.6bp"]["sharpe_net"])


if __name__ == "__main__":
    unittest.main()

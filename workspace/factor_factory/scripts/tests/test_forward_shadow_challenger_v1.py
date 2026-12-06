from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import forward_shadow as fs  # noqa: E402
import forward_shadow_challenger_v1 as ch  # noqa: E402


def _synth_scores_df(n: int = 120) -> pd.DataFrame:
    codes = []
    for i in range(n):
        if i % 3 == 0:
            codes.append(f"60{i:04d}.SH")
        elif i % 3 == 1:
            codes.append(f"00{i:04d}.SZ")
        else:
            codes.append(f"30{i:04d}.SZ")
    return pd.DataFrame({
        "ts_code": codes,
        "name": [f"Stock{i}" for i in range(n)],
        "ind_sw1_name": [f"IND{i % 10}" for i in range(n)],
        "close": np.full(n, 25.0),
        "core7p_native": np.linspace(0.95, 0.05, n),
        "core7p_cgo_missing": np.linspace(0.94, 0.04, n),
        "qarp_pit_si": np.linspace(0.9, 0.1, n),
        "acc_pit_si": np.linspace(0.9, 0.1, n),
        "dedt_ttm": np.full(n, 1e8),
        "dedt_yoy": np.where(np.arange(n) % 4 == 0, -0.1, 0.25),
        "rev_yoy": np.full(n, 0.12),
        "roe_dedt": np.where(np.arange(n) % 4 == 0, 0.03, 0.14),
        "ocf_ttm": np.full(n, 8e7),
        "ocf_applicable": np.ones(n, dtype=bool),
        "dedt_source": ["seed_profit_dedt"] * n,
        "latest_report_date": ["20260930"] * n,
        "latest_ann_date": ["20261030"] * n,
    })


def _healthy_cov(n: int = 120) -> dict:
    return {
        "n_mask": n,
        "qarp_real_dedt_cov": 0.98,
        "acc_real_cov": 0.99,
        "ocf_nonfin_cov": 0.96,
        "rev_ttm_cov": 0.99,
        "dedt_ttm_cov": 0.98,
    }


def _write_v2_day(v2_dir: Path, d: str, df: pd.DataFrame, *, official: bool = True, cov: dict | None = None, uni_mode: str = "none") -> None:
    (v2_dir / "scores").mkdir(parents=True, exist_ok=True)
    df.to_parquet(v2_dir / "scores" / f"v2_scores_{d}.parquet", index=False)
    rec = {
        "signal_date": d,
        "official": official,
        "spec_hash": "v2spec1234567890",
        "coverage": cov or _healthy_cov(len(df)),
        "degraded_pillars": [],
        "scorer": {"universe": {"universe_degraded_mode": uni_mode}},
    }
    with (v2_dir / "decisions.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")


def _write_daily_and_crosscheck(ws: Path, bc_dir: Path, d: str, codes: list[str], *, exdiv_valid: bool = True) -> None:
    bc_dir.mkdir(parents=True, exist_ok=True)
    px = pd.DataFrame({
        "ts_code": codes,
        "trade_date": d,
        "open": 20.0,
        "high": 20.5,
        "low": 19.5,
        "close": 20.2,
        "pre_close": 20.0,
        "vol": 100000.0,
        "amount": 2000000.0,
        "source_provider": "tdx_api",
        "pre_close_source": "tdx_exdiv" if exdiv_valid else "",
    })
    px.to_parquet(bc_dir / f"daily_{d}.parquet", index=False)
    cc_dir = ws / "stock_data/03-working/health/price_crosscheck"
    cc_dir.mkdir(parents=True, exist_ok=True)
    cc = {
        "trade_date": d,
        "pre_close_exdiv_ok": bool(exdiv_valid),
        "pre_close_exdiv_status": "ok" if exdiv_valid else "error:missing",
        "pre_close_exdiv_unavailable_rows": 0 if exdiv_valid else 5,
    }
    (cc_dir / f"crosscheck_{d}.json").write_text(json.dumps(cc), encoding="utf-8")


class ForwardShadowChallengerV1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "ws"
        self.ff = self.ws / "factor_factory"
        self.v2_dir = self.ff / "data/forward_shadow/v2"
        self.ovn_dir = self.ff / "data/forward_shadow/overnight_v1/signals"
        self.out_dir = self.ff / "data/forward_shadow/challenger_v1"
        self.spec_path = self.ff / "contracts/forward_shadow_challenger_v1.json"
        self.bc_dir = self.ws / "stock_data/03-working/backtest_cache"
        for p in (self.v2_dir, self.ovn_dir, self.bc_dir, self.spec_path.parent):
            p.mkdir(parents=True, exist_ok=True)

        self.cal = [
            "20261116", "20261117", "20261118", "20261119", "20261120",
            "20261123", "20261124", "20261125", "20261126", "20261127",
            "20261130", "20261201", "20261202", "20261203", "20261204", "20261207",
        ]
        self.patches = [
            mock.patch.object(ch, "WS", self.ws),
            mock.patch.object(ch, "FS_V2", self.v2_dir),
            mock.patch.object(ch, "OVN_SIGNALS", self.ovn_dir),
            mock.patch.object(ch, "OUT", self.out_dir),
            mock.patch.object(ch, "SPEC_PATH", self.spec_path),
            mock.patch.object(ch, "MIN_SIGNAL_DATE", "20261116"),
            mock.patch.object(ch.fsm.rp, "BACKTEST_CACHE", self.bc_dir),
            mock.patch.object(ch.fs, "official_sessions", return_value=list(self.cal)),
            mock.patch.object(ch.fs, "committed_and_clean", return_value=True),
            mock.patch.object(ch.rp, "git_commit", return_value="deadbeef1234"),
            mock.patch.object(ch, "pipelines_running", return_value=False),
            mock.patch.object(ch.fsm, "_st", return_value=set()),
        ]
        for pt in self.patches:
            pt.start()

    def tearDown(self):
        for pt in reversed(self.patches):
            pt.stop()
        self.tmp.cleanup()

    def test_write_spec_and_frozen_spec_guards(self):
        with self.assertRaises(SystemExit):
            ch.main(["--write-spec", "--test"])

        # Missing spec fails closed on official run
        with self.assertRaises(SystemExit):
            ch._verify_frozen_spec()

        # --write-spec creates contract cleanly and leaves OUT absent when previously absent
        self.assertFalse(self.out_dir.exists())
        rc = ch.main(["--write-spec"])
        self.assertEqual(rc, 0)
        self.assertTrue(self.spec_path.exists())
        self.assertFalse(self.out_dir.exists())
        saved = json.loads(self.spec_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["spec_hash"], ch.spec_hash())
        self.assertEqual(saved["writes"], "factor_factory/data/forward_shadow/challenger_v1/ only")
        ch._verify_frozen_spec()

        # Uncommitted spec rejected
        with mock.patch.object(ch.fs, "committed_and_clean", return_value=False):
            with self.assertRaises(SystemExit):
                ch._verify_frozen_spec()

        # Tampered spec rejected
        tampered = {**saved, "writes": "somewhere_else"}
        self.spec_path.write_text(json.dumps(tampered), encoding="utf-8")
        with self.assertRaises(SystemExit):
            ch._verify_frozen_spec()

        # Non-empty official decisions.jsonl refuses --write-spec
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / "decisions.jsonl").write_text('{"signal_date":"20261204"}\n', encoding="utf-8")
        with self.assertRaises(SystemExit):
            ch.main(["--write-spec"])

    def test_mandate_and_duplicate_ts_code_guards(self):
        df = _synth_scores_df(40)
        rogue = df.iloc[:2].copy()
        rogue["ts_code"] = ["688001.SH", "830001.BJ"]
        _write_v2_day(self.v2_dir, "20261204", pd.concat([rogue, df], ignore_index=True))
        v2_dec = ch.v2_recorded("20261204")
        loaded, meta = ch.load_v2_scores_day("20261204", v2_dec)
        self.assertEqual(len(loaded), 40)
        self.assertEqual(meta["universe"]["size"], 40)

        # Duplicate allowed ts_code raises ValueError
        dup = pd.concat([df, df.iloc[:1]], ignore_index=True)
        dup.to_parquet(self.v2_dir / "scores" / "v2_scores_20261204.parquet", index=False)
        with self.assertRaises(ValueError):
            ch.load_v2_scores_day("20261204", v2_dec)

    def test_upstream_readiness_pipeline_kline_exdiv_and_fin_gates(self):
        ch.main(["--write-spec"])
        df = _synth_scores_df(120)
        codes = df["ts_code"].tolist()

        # 1. Waiting for v2 before deadline vs gap_logged after deadline
        with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 4, 23, 55, tzinfo=fs.TZ)):
            r_wait = ch.run("20261204", test=False)
            self.assertEqual(r_wait["status"], "waiting_for_forward_shadow_v2")
            self.assertFalse((self.out_dir / "gaps.jsonl").exists())

        with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 7, 9, 36, tzinfo=fs.TZ)):
            r_gap = ch.run("20261204", test=False)
            self.assertEqual(r_gap["status"], "gap_logged")
            gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
            self.assertEqual(gaps[-1]["reason"], "forward_shadow_v2 not recorded by T+1 09:30")

        # 2. Pipelines running at cutoff logs pipelines_running_at_cutoff
        _write_v2_day(self.v2_dir, "20261203", df)
        with mock.patch.object(ch, "pipelines_running", return_value=True):
            with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 3, 23, 55, tzinfo=fs.TZ)):
                self.assertEqual(ch.run("20261203", test=False)["status"], "waiting_for_pipelines")
            with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 4, 9, 36, tzinfo=fs.TZ)):
                self.assertEqual(ch.run("20261203", test=False)["status"], "gap_logged")
                gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
                self.assertEqual(gaps[-1]["reason"], "pipelines_running_at_cutoff")

        # 3. Ex-dividend unavailable -> decision written with official=False and reason=exdiv_unavailable
        _write_v2_day(self.v2_dir, "20261202", df)
        _write_daily_and_crosscheck(self.ws, self.bc_dir, "20261202", codes, exdiv_valid=False)
        with mock.patch.object(ch.kq, "check_day", return_value={"ok": True}), \
             mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 2, 23, 55, tzinfo=fs.TZ)):
            res_ex = ch.run("20261202", test=False)
            self.assertEqual(res_ex["status"], "decided")
            self.assertFalse(res_ex["official"])
            self.assertTrue(all(not v for v in res_ex["official_books"].values()))
            gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
            self.assertEqual(gaps[-1]["reason"], "exdiv_unavailable")

        # 4. Low financial coverage: waits before deadline - 60m, writes non-official inside last 60m
        bad_cov = {**_healthy_cov(120), "qarp_real_dedt_cov": 0.50}
        _write_v2_day(self.v2_dir, "20261201", df, cov=bad_cov)
        _write_daily_and_crosscheck(self.ws, self.bc_dir, "20261201", codes, exdiv_valid=True)
        with mock.patch.object(ch.kq, "check_day", return_value={"ok": True}):
            with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 1, 23, 55, tzinfo=fs.TZ)):
                r_fwait = ch.run("20261201", test=False)
                self.assertEqual(r_fwait["status"], "waiting_for_fundamentals")
            with mock.patch.object(ch, "_now", return_value=datetime(2026, 12, 2, 8, 45, tzinfo=fs.TZ)):
                r_flow = ch.run("20261201", test=False)
                self.assertEqual(r_flow["status"], "decided")
                self.assertTrue(r_flow["official"])  # base inputs official, books requiring fin non-official
                self.assertTrue(all(not v for v in r_flow["official_books"].values()))
                gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
                self.assertEqual(gaps[-1]["reason"], "fin_coverage_low")

    def test_pre_replace_deadline_crossed_demotes_decision_to_late(self):
        ch.main(["--write-spec"])
        df = _synth_scores_df(120)
        codes = df["ts_code"].tolist()
        _write_v2_day(self.v2_dir, "20261204", df)
        _write_daily_and_crosscheck(self.ws, self.bc_dir, "20261204", codes, exdiv_valid=True)

        # Sequence of _now() calls:
        # 1. initial _run_locked _now() -> before deadline (09:29:50)
        # 2. pre-_build_dec _now() -> before deadline (09:29:55)
        # 3. _guard_deadline inside before_replace -> AFTER deadline (09:30:01) -> triggers _DeadlineCrossed!
        # 4+. fallback rebuild -> AFTER deadline (09:30:02)
        times = iter([
            datetime(2026, 12, 7, 9, 29, 50, tzinfo=fs.TZ),
            datetime(2026, 12, 7, 9, 29, 55, tzinfo=fs.TZ),
            datetime(2026, 12, 7, 9, 30, 1, tzinfo=fs.TZ),
            datetime(2026, 12, 7, 9, 30, 2, tzinfo=fs.TZ),
            datetime(2026, 12, 7, 9, 30, 2, tzinfo=fs.TZ),
        ])
        with mock.patch.object(ch.kq, "check_day", return_value={"ok": True}), \
             mock.patch.object(ch, "_now", side_effect=lambda: next(times, datetime(2026, 12, 7, 9, 30, 3, tzinfo=fs.TZ))):
            res = ch.run("20261204", test=False)
        self.assertEqual(res["status"], "decided")
        self.assertFalse(res["official"])
        decs = fs.read_jsonl(self.out_dir / "decisions.jsonl")
        self.assertEqual(len(decs), 1)
        self.assertTrue(decs[0]["late"])
        self.assertFalse(decs[0]["official"])
        gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
        self.assertEqual(gaps[-1]["reason"], "late")

    def test_4_books_overnight_overlay_open_gap_skip_empty_quote_and_matched_summary(self):
        ch.main(["--write-spec"])
        df = _synth_scores_df(120)
        codes = df["ts_code"].tolist()
        avoid_target = codes[1]  # high-ranked GARP & profit stock -> blocked in avoid & hybrid books

        # Run 8 official sessions (20261116 .. 20261125) + settle through 20261126
        sig_days = self.cal[:8]
        for idx, d in enumerate(sig_days):
            _write_v2_day(self.v2_dir, d, df, official=True)
            _write_daily_and_crosscheck(self.ws, self.bc_dir, d, codes, exdiv_valid=True)
            # Provide official overnight_v1 signal on even idx days, omit on odd idx days (tests optional overlay!)
            if idx % 2 == 0:
                (self.ovn_dir / f"{d}.json").write_text(json.dumps({
                    "signal_date": d,
                    "official": True,
                    "test": False,
                    "written_at": f"{d[:4]}-{d[4:6]}-{d[6:8]}T14:47:30+08:00",
                    "avoid": {"q05": [avoid_target], "q02": []},
                }), encoding="utf-8")

        # Prepare quotes for execution days cal[1..8]:
        # Make top stock codes[0] open with +4.5% gap (> +3.0% cap) so HYBRID_BOOK skips it & keeps cash sleeve!
        # Also make cal[3] ("20261119") an empty-quote day on a dedicated check, first test clean quotes:
        quotes = {}
        for d in self.cal[1:9]:
            quotes[d] = {
                c: ((0.045 if c == codes[0] else 0.005), 0.01, (1.045 if c == codes[0] else 1.005) * 1.01 - 1.0, True, True)
                for c in codes
            }

        with mock.patch.object(ch.kq, "check_day", return_value={"ok": True}), \
             mock.patch.object(ch.fsm, "day_quotes", side_effect=lambda d, _st: quotes.get(d, {})):
            for idx, d in enumerate(sig_days):
                dt_now = datetime.strptime(d, "%Y%m%d").replace(hour=23, minute=55, tzinfo=fs.TZ)
                with mock.patch.object(ch, "_now", return_value=dt_now):
                    r = ch.run(d, test=False)
                self.assertEqual(r["status"], "decided")
                self.assertTrue(r["official"])
                self.assertEqual(r["overnight_signal_used"], idx % 2 == 0)

            decs = fs.read_jsonl(self.out_dir / "decisions.jsonl")
            self.assertEqual(len(decs), 8)
            # On day 0 (even -> overnight_signal_used=True), avoid_target excluded from AVOID & HYBRID, present in BASELINE & GARP
            b0 = decs[0]["books"]
            self.assertIn(avoid_target, b0[ch.BASELINE_BOOK]["entry"])
            self.assertNotIn(avoid_target, b0[ch.AVOID_BOOK]["entry"])
            self.assertIn(avoid_target, b0[ch.GARP_BOOK]["entry"])
            self.assertNotIn(avoid_target, b0[ch.HYBRID_BOOK]["entry"])

            # Test idempotent re-run & self-heal on last decided date, then settle through cal[8]
            (self.out_dir / "state.json").unlink()
            (self.out_dir / "runs" / f"run_{sig_days[-1]}.json").unlink()
            with mock.patch.object(ch, "_now", return_value=datetime(2026, 11, 26, 12, 0, tzinfo=fs.TZ)):
                r_idem = ch.run(sig_days[-1], test=False)
            ch.settle(ch.paths(False), self.cal, self.cal[8])
            self.assertEqual(r_idem["status"], "already_decided")
            self.assertTrue((self.out_dir / "state.json").exists())
            self.assertTrue((self.out_dir / "runs" / f"run_{sig_days[-1]}.json").exists())

            # Before first look date -> counts only!
            sum_pre = ch.summary(test=False, today="2026-12-08")
            self.assertEqual(sum_pre["judgement"], "before the first look date: counts only")
            self.assertNotIn("paired", sum_pre)
            self.assertEqual(sum_pre["overnight_signal_used_decisions"], 4)

            # At first look date -> matched-window paired stats + subbook cohorts unlocked!
            sum_look = ch.summary(test=False, today="2027-06-01")
            self.assertIn("paired", sum_look)
            self.assertIn("matched_window_all_5subbooks", sum_look)
            self.assertIn("subbook_cohorts", sum_look)
            # bench_ew has 8 days (cal[1..8]), whereas all-5-subbooks-live has 4 days (cal[5..8]) -> matched window MUST be 4 days!
            self.assertEqual(sum_look["settled_days_matched_5subbook"], 4)
            self.assertEqual(sum_look["matched_window_all_5subbooks"]["n_matched_days"], 4)
            self.assertEqual(len(sum_look["subbook_cohorts"]), 5)
            self.assertTrue(all(sum_look["subbook_cohorts"][f"subbook_{k}"]["live"] for k in range(5)))

            # Empty-quote guard check in replay (after all 5 subbooks are live on cal[5]):
            quotes_empty_one = dict(quotes)
            quotes_empty_one[self.cal[6]] = {}
            with mock.patch.object(ch.fsm, "day_quotes", side_effect=lambda d, _st: quotes_empty_one.get(d, {})):
                rep_eq = ch.replay(decs, self.cal, self.cal[8])
            # Empty-quote date cal[6] must be absent from bench_ew and all books, and mark due subbook non-official on cal[7]
            self.assertNotIn(self.cal[6], set(rep_eq["date"]))
            cal7_rows = rep_eq[(rep_eq["date"] == self.cal[7]) & (rep_eq["book"] == ch.HYBRID_BOOK)]
            self.assertEqual(len(cal7_rows), 1)
            self.assertFalse(bool(cal7_rows.iloc[0]["official_day"]))


    def test_wrapper_script_pgrep_error_and_cutoff_fallthrough(self):
        import os
        import subprocess
        wrapper = Path(__file__).resolve().parents[3] / "ops/hermes/stock/forward_shadow_challenger_v1.sh"
        self.assertTrue(wrapper.exists())

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            fake_bin = tdir / "bin"
            fake_bin.mkdir()
            fake_ws = tdir / "ws"
            (fake_ws / "factor_factory/scripts").mkdir(parents=True)

            # Case 1: pgrep exits 2 -> wrapper must exit 2 immediately
            pgrep_err = fake_bin / "pgrep"
            pgrep_err.write_text("#!/bin/sh\nexit 2\n")
            pgrep_err.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "STOCK_SYSTEM_WORKSPACE_FORCE": str(fake_ws),
                "STOCK_SYSTEM_PYTHON_FORCE": sys.executable,
            }
            r1 = subprocess.run(["bash", str(wrapper), "evening"], capture_output=True, text=True, env=env)
            self.assertEqual(r1.returncode, 2)
            self.assertIn("进程探测失败", r1.stdout)
            self.assertIn("进程探测失败", r1.stderr)

            # Case 2: cutoff mode when upstream busy -> wrapper falls through (sleep stubbed to no-op)
            pgrep_busy = fake_bin / "pgrep"
            pgrep_busy.write_text("#!/bin/sh\nexit 0\n")
            pgrep_busy.chmod(0o755)
            sleep_noop = fake_bin / "sleep"
            sleep_noop.write_text("#!/bin/sh\nexit 0\n")
            sleep_noop.chmod(0o755)
            git_noop = fake_bin / "git"
            git_noop.write_text("#!/bin/sh\nexit 0\n")
            git_noop.chmod(0o755)
            stub_py_script = fake_ws / "factor_factory/scripts/forward_shadow_challenger_v1.py"
            stub_py_script.write_text(
                "import json, sys\n"
                "assert '--prev-session' in sys.argv and '--as-of' in sys.argv\n"
                "print(json.dumps({'signal_date': '20261204', 'status': 'gap_logged', 'official_books': {}}))\n"
            )
            r2 = subprocess.run(["bash", str(wrapper), "cutoff"], capture_output=True, text=True, env=env)
            self.assertEqual(r2.returncode, 0, msg=f"stdout={r2.stdout} stderr={r2.stderr}")
            self.assertIn("gap_logged", r2.stdout)

    def test_v2_baseline_book_matches_forward_shadow_v2_replay_exact(self):
        import forward_shadow_v2 as v2
        df = _synth_scores_df(100)
        codes = df["ts_code"].tolist()
        cal = self.cal[:9]
        rng = np.random.default_rng(99)
        quotes = {}
        for d in cal[1:]:
            quotes[d] = {
                c: (
                    float(rng.normal(0.002, 0.015)),
                    float(rng.normal(0.001, 0.015)),
                    float(rng.normal(0.003, 0.02)),
                    (idx != 4),
                    (idx != 7),
                )
                for idx, c in enumerate(codes)
            }
        decs_v2, decs_ch = [], []
        for idx, d in enumerate(cal[:-1]):
            decs_v2.append({
                "signal_date": d,
                "anchor": cal[0],
                "subbook": idx % 5,
                "universe": codes,
                "books": {v2.PRODUCT_BOOK: v2.book_lists(df, v2.PRODUCT_BOOK)},
                "official_books": {v2.PRODUCT_BOOK: True},
                "degraded": False,
            })
            decs_ch.append({
                "signal_date": d,
                "anchor": cal[0],
                "subbook": idx % 5,
                "universe": codes,
                "books": {b: ch.book_lists(df, b) for b in ch.BOOKS},
                "official_books": {b: True for b in ch.BOOKS},
                "degraded": False,
            })
        with mock.patch.object(v2.fsm, "day_quotes", side_effect=lambda d, _st: quotes[d]),              mock.patch.object(v2.fsm, "_st", return_value=set()):
            rv2 = v2.replay(decs_v2, cal, cal[-1])
        with mock.patch.object(ch.fsm, "day_quotes", side_effect=lambda d, _st: quotes[d]),              mock.patch.object(ch.fsm, "_st", return_value=set()):
            rch = ch.replay(decs_ch, cal, cal[-1])
        s1 = rv2[rv2["book"] == v2.PRODUCT_BOOK].set_index("date")
        s2 = rch[rch["book"] == ch.BASELINE_BOOK].set_index("date")
        self.assertEqual(list(s1.index), list(s2.index))
        for col in ("ret_9.6bp", "ret_15.1bp", "ret_20bp", "turnover", "n_hold"):
            np.testing.assert_allclose(s1[col].to_numpy(), s2[col].to_numpy(), rtol=0, atol=1e-14)

    def test_before_inception_skips_without_creating_ledger_dir(self):
        ch.main(["--write-spec"])
        self.assertFalse(self.out_dir.exists())
        with mock.patch.object(ch, "MIN_SIGNAL_DATE", "20261207"):
            res = ch.run("20261204", test=False)
        self.assertEqual(res["status"], "before_inception")
        self.assertEqual(res["min_signal_date"], "20261207")
        self.assertFalse(self.out_dir.exists())

    def test_post_replace_deadline_crossed_demotes_decision_and_excludes_from_official(self):
        ch.main(["--write-spec"])
        d = "20261116"
        df = _synth_scores_df(80)
        _write_v2_day(self.v2_dir, d, df, official=True)
        _write_daily_and_crosscheck(self.ws, self.bc_dir, d, df["ts_code"].tolist(), exdiv_valid=True)

        t_before = datetime(2026, 11, 17, 9, 29, 59, tzinfo=ch.TZ)
        t_after = datetime(2026, 11, 17, 9, 30, 1, tzinfo=ch.TZ)
        calls = iter([t_before, t_before, t_before, t_after, t_after, t_after])
        with mock.patch.object(ch, "_now", side_effect=lambda: next(calls, t_after)):
            out = ch.run(d, test=False)

        self.assertEqual(out["status"], "decided")
        self.assertFalse(out["official"])
        self.assertTrue(all(v is False for v in out["official_books"].values()))
        decs = fs.read_jsonl(self.out_dir / "decisions.jsonl")
        self.assertEqual(len(decs), 1)
        self.assertTrue(decs[0]["late"])
        self.assertFalse(decs[0]["official"])
        self.assertIn("post_replace_demoted_at", decs[0])
        gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["reason"], "post_replace_deadline_crossed")
        summ = ch.summary(test=False, today="2028-12-01")
        self.assertEqual(summ["official"], 0)

    def test_crash_between_phase1_and_phase2_stays_non_official_and_heals_gap_on_restart(self):
        ch.main(["--write-spec"])
        d = "20261116"
        df = _synth_scores_df(80)
        _write_v2_day(self.v2_dir, d, df, official=True)
        _write_daily_and_crosscheck(self.ws, self.bc_dir, d, df["ts_code"].tolist(), exdiv_valid=True)

        t_ok = datetime(2026, 11, 16, 23, 55, 0, tzinfo=ch.TZ)
        # Inject crash right when _rewrite_jsonl_atomic is called in Phase 2 (after Phase 1 wrote pending record!)
        with mock.patch.object(ch, "_now", return_value=t_ok),              mock.patch.object(ch, "_rewrite_jsonl_atomic", side_effect=RuntimeError("simulated SIGKILL before Phase 2")):
            with self.assertRaises(RuntimeError):
                ch.run(d, test=False)

        # Verify on-disk Phase-1 record is fail-closed (commit_phase=='pending', official==False)!
        decs_after_crash = fs.read_jsonl(self.out_dir / "decisions.jsonl")
        self.assertEqual(len(decs_after_crash), 1)
        self.assertEqual(decs_after_crash[0]["commit_phase"], "pending")
        self.assertFalse(decs_after_crash[0]["official"])
        self.assertTrue(all(v is False for v in decs_after_crash[0]["official_books"].values()))
        # summary() before restart also treats it as non-official!
        self.assertEqual(ch.summary(test=False, today="2028-12-01")["official"], 0)

        # Now restart/re-run -> _heal_decided finalizes commit_phase='interrupted_demoted', logs gap, keeps official=False!
        with mock.patch.object(ch, "_now", return_value=datetime(2026, 11, 17, 9, 36, 0, tzinfo=ch.TZ)):
            res_restart = ch.run(d, test=False)
        self.assertEqual(res_restart["status"], "already_decided")
        self.assertEqual(res_restart["official_decisions"], 0)
        decs_healed = fs.read_jsonl(self.out_dir / "decisions.jsonl")
        self.assertEqual(decs_healed[0]["commit_phase"], "interrupted_demoted")
        self.assertFalse(decs_healed[0]["official"])
        gaps = fs.read_jsonl(self.out_dir / "gaps.jsonl")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["reason"], "interrupted_before_deadline_confirm")
        st_obj = json.loads((self.out_dir / "state.json").read_text(encoding="utf-8"))
        self.assertFalse(st_obj["official"])

    def test_matched_5subbook_warmup_excludes_exact_first_6_matched_sessions_and_short_ann_guard(self):
        ch.main(["--write-spec"])
        df = _synth_scores_df(80)
        codes = df["ts_code"].tolist()
        # Run 14 signal sessions (self.cal[0..13]) and settle through self.cal[14] ("20261204"):
        # Total execution days = 14 (self.cal[1..14]).
        # First 4 execution days (self.cal[1..4]) have < 5 live subbooks.
        # Matched 5-subbook sessions = 10 days (self.cal[5..14]).
        # Contract warm_up excludes first 6 matched 5-subbook sessions -> post-warmup MUST be 10 - 6 = 4 days!
        sig_days = self.cal[:14]
        for d in sig_days:
            _write_v2_day(self.v2_dir, d, df, official=True)
            _write_daily_and_crosscheck(self.ws, self.bc_dir, d, codes, exdiv_valid=True)
        quotes = {
            d: {c: (0.001, 0.002, 1.001 * 1.002 - 1.0, True, True) for c in codes}
            for d in self.cal[1:15]
        }
        with mock.patch.object(ch.kq, "check_day", return_value={"ok": True}),              mock.patch.object(ch.fsm, "day_quotes", side_effect=lambda d, _st: quotes.get(d, {})):
            for d in sig_days:
                dt_now = datetime.strptime(d, "%Y%m%d").replace(hour=23, minute=55, tzinfo=fs.TZ)
                with mock.patch.object(ch, "_now", return_value=dt_now):
                    r = ch.run(d, test=False)
                    self.assertTrue(r["official"])
            ch.settle(ch.paths(False), self.cal, self.cal[14])

        summ = ch.summary(test=False, today="2027-06-01")
        self.assertEqual(summ["settled_days_matched_5subbook"], 10)
        self.assertEqual(summ["settled_days_post_warmup"], 4)
        p_rec = summ["paired"][f"{ch.GARP_BOOK}-{ch.BASELINE_BOOK}"]["9.6bp"]
        self.assertEqual(p_rec["n_matched"], 4)
        self.assertEqual(p_rec["n_official"], 4)
        # Because n_matched == 4 < MIN_SUMMARY_ANN_DAYS (20), annualized pct and t-stat are suppressed (None) while cum_diff is present!
        self.assertIsNotNone(p_rec["all_cum_diff_pct"])
        self.assertIsNone(p_rec["all_ann_arith_pct"])
        self.assertIsNone(p_rec["official_ann_arith_pct"])


if __name__ == "__main__":
    unittest.main()

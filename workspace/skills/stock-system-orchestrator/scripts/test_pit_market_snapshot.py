#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
import unittest
import unittest.mock
import threading
import time
from pathlib import Path

import pandas as pd


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pit_market_snapshot as pms  # noqa: E402


class FakeClient:
    def __init__(self):
        self.frames = {
            ("stock_basic", "L"): pd.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000002.SZ"],
                    "symbol": ["000001", "000002"],
                    "name": ["平安银行", "ST测试"],
                    "industry": ["银行", "银行"],
                    "market": ["主板", "主板"],
                    "list_date": ["20200101", "20200101"],
                    "delist_date": ["", ""],
                    "list_status": ["L", "L"],
                }
            ),
            ("stock_basic", "D"): pd.DataFrame(
                {
                    "ts_code": ["000003.SZ"],
                    "symbol": ["000003"],
                    "name": ["退市样本"],
                    "industry": ["银行"],
                    "market": ["主板"],
                    "list_date": ["20180101"],
                    "delist_date": ["20260801"],
                    "list_status": ["D"],
                }
            ),
            ("stock_basic", "P"): pd.DataFrame(
                {
                    "ts_code": ["000004.SZ"],
                    "symbol": ["000004"],
                    "name": ["停牌样本"],
                    "industry": ["电子"],
                    "market": ["主板"],
                    "list_date": ["20190101"],
                    "delist_date": [""],
                    "list_status": ["P"],
                }
            ),
            ("stock_st", "20260811"): pd.DataFrame({"ts_code": ["000002.SZ"]}),
            ("suspend_d", "20260811"): pd.DataFrame({"ts_code": ["000004.SZ"]}),
            ("daily_basic", "20260811"): pd.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"],
                    "trade_date": ["20260811"] * 4,
                    "close": [10.2, 9.8, 4.0, 8.5],
                    "turnover_rate": [1.2, 0.8, 0.2, 0.0],
                    "turnover_rate_f": [1.0, 0.7, 0.1, 0.0],
                    "volume_ratio": [1.1, 0.9, 0.5, 0.0],
                    "pe": [8.0, 9.0, 5.0, 7.0],
                    "pe_ttm": [8.5, 9.5, 5.5, 7.5],
                    "pb": [0.8, 0.9, 0.6, 0.7],
                    "ps": [1.1, 1.2, 0.7, 0.8],
                    "ps_ttm": [1.0, 1.1, 0.6, 0.7],
                    "dv_ratio": [2.0, 1.5, 0.0, 0.0],
                    "dv_ttm": [2.1, 1.6, 0.0, 0.0],
                    "total_share": [100.0, 110.0, 90.0, 95.0],
                    "float_share": [80.0, 85.0, 60.0, 65.0],
                    "free_share": [70.0, 75.0, 55.0, 60.0],
                    "total_mv": [1000.0, 950.0, 300.0, 500.0],
                    "circ_mv": [800.0, 760.0, 250.0, 420.0],
                }
            ),
            ("index_classify", "SW2021"): pd.DataFrame(
                {
                    "index_code": ["801780.SI", "801080.SI"],
                    "industry_name": ["银行", "电子"],
                    "level": ["L1", "L1"],
                    "src": ["SW2021", "SW2021"],
                }
            ),
            ("index_member_all", "801780.SI"): pd.DataFrame(
                {
                    "l1_code": ["801780.SI", "801780.SI"],
                    "l1_name": ["银行", "银行"],
                    "ts_code": ["000001.SZ", "000003.SZ"],
                    "in_date": ["20200101", "20180101"],
                    "out_date": ["", "20260801"],
                    "is_new": ["Y", "N"],
                }
            ),
            ("index_member_all", "801080.SI"): pd.DataFrame(
                {
                    "l1_code": ["801080.SI"],
                    "l1_name": ["电子"],
                    "ts_code": ["000004.SZ"],
                    "in_date": ["20190101"],
                    "out_date": [""],
                    "is_new": ["Y"],
                }
            ),
        }

    def stock_basic(self, *, list_status: str, fields: str | None = None):
        return self.frames[("stock_basic", list_status)].copy()

    def stock_st(self, *, trade_date: str):
        return self.frames[("stock_st", trade_date)].copy()

    def suspend_d(self, *, trade_date: str):
        return self.frames[("suspend_d", trade_date)].copy()

    def daily_basic(self, *, trade_date: str, fields: str | None = None):
        return self.frames[("daily_basic", trade_date)].copy()

    def index_classify(self, *, src: str, level: str):
        return self.frames[("index_classify", src)].copy()

    def index_member_all(self, *, l1_code: str):
        return self.frames[("index_member_all", l1_code)].copy()


class PitMarketSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.membership_cache = Path(tmp.name) / "sw2021_membership.parquet"
        patcher = unittest.mock.patch.object(pms, "SW2021_MEMBERSHIP_CACHE", self.membership_cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = unittest.mock.patch.object(pms, "MEMBERSHIP_CACHE_MIN_ROWS", 1)  # fixtures are tiny
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_paged_membership_matches_per_industry_with_fewer_calls(self):
        calls = []

        class Paged(FakeClient):
            def index_member_all(self, *, l1_code=None, limit=None, offset=None):
                calls.append((l1_code, offset))
                if l1_code is not None:
                    return super().index_member_all(l1_code=l1_code)
                table = pd.concat([v for k, v in self.frames.items() if k[0] == "index_member_all"], ignore_index=True)
                return table.iloc[offset:offset + limit].copy()

        with unittest.mock.patch.object(pms, "MEMBERSHIP_PAGE_ROWS", 2):
            paged = pms.collect_pit_market_snapshot(Paged(), "20260811")
        self.assertEqual(calls, [(None, 0), (None, 2)])
        pd.testing.assert_frame_equal(paged["universe"], pms.collect_pit_market_snapshot(FakeClient(), "20260811")["universe"])

    def test_paged_membership_missing_an_industry_falls_back_per_industry(self):
        calls = []

        class Truncated(FakeClient):
            def index_member_all(self, *, l1_code=None, limit=None, offset=None):
                calls.append(l1_code)
                if l1_code is not None:
                    return super().index_member_all(l1_code=l1_code)
                return self.frames[("index_member_all", "801780.SI")].copy()  # one short page, 801080 absent

        pms.collect_pit_market_snapshot(Truncated(), "20260811")
        self.assertEqual(calls, [None, "801080.SI", "801780.SI"])

    def test_membership_falls_back_to_recent_cache_and_records_it(self):
        pms.collect_pit_market_snapshot(FakeClient(), "20260811")  # live fetch fills the cache
        self.assertTrue(self.membership_cache.exists())

        class RateLimited(FakeClient):
            def index_member_all(self, *, l1_code: str):
                raise RuntimeError("rds index_member_all HTTP 429")

        snapshot = pms.collect_pit_market_snapshot(RateLimited(), "20260811")
        membership = snapshot["metadata"]["provenance"]["sw2021_membership"]
        self.assertEqual(membership["source"], "cache")
        self.assertIn("HTTP 429", membership["fetch_error"])
        live = pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        pd.testing.assert_frame_equal(snapshot["universe"], live["universe"])
        self.assertEqual(live["metadata"]["provenance"]["sw2021_membership"], {"source": "live"})

    def test_incomplete_membership_is_never_cached(self):
        with unittest.mock.patch.object(pms, "MEMBERSHIP_CACHE_MIN_ROWS", 4000):
            snapshot = pms.collect_pit_market_snapshot(FakeClient(), "20260811")  # 3 rows: a fake/truncated table
        self.assertFalse(self.membership_cache.exists())
        self.assertEqual(snapshot["metadata"]["provenance"]["sw2021_membership"], {"source": "live", "cached": False})

    def test_membership_failure_without_fresh_cache_fails_closed(self):
        class RateLimited(FakeClient):
            def index_member_all(self, *, l1_code: str):
                raise RuntimeError("rds index_member_all HTTP 429")

        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(RateLimited(), "20260811")  # no cache
        pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        meta = self.membership_cache.with_suffix(".json")
        meta.write_text('{"fetched_at": "2026-01-01T00:00:00"}')  # stale
        with self.assertRaisesRegex(pms.PitSnapshotIncomplete, "days old"):
            pms.collect_pit_market_snapshot(RateLimited(), "20260811")

    def test_membership_cache_between_7_and_45_days_is_served_as_stale(self):
        import json
        from datetime import datetime, timedelta

        class Down(FakeClient):
            def index_member_all(self, *, l1_code: str):
                raise RuntimeError("rds index_member_all HTTP 401")

        with unittest.mock.patch.object(pms, "MEMBERSHIP_CACHE_MIN_ROWS", 1):
            pms.collect_pit_market_snapshot(FakeClient(), "20260811")
            meta = self.membership_cache.with_suffix(".json")
            meta.write_text(json.dumps({"fetched_at": (datetime.now() - timedelta(days=20)).isoformat(timespec="seconds")}))
            snap = pms.collect_pit_market_snapshot(Down(), "20260811")
        prov = snap["metadata"]["provenance"]["sw2021_membership"]
        self.assertEqual(prov["source"], "cache_stale")
        self.assertGreater(prov["age_days"], 19)

    def test_industry_requests_do_not_burst_and_preserve_all_buckets(self):
        active = threading.Lock()
        calls = []
        class SequentialClient(FakeClient):
            def index_member_all(self, *, l1_code):
                if not active.acquire(blocking=False):
                    raise AssertionError("industry requests must not burst")
                try:
                    calls.append(l1_code)
                    time.sleep(0.02)
                    return super().index_member_all(l1_code=l1_code)
                finally:
                    active.release()
        actual = pms.collect_pit_market_snapshot(SequentialClient(), "20260811")
        expected = pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        self.assertEqual(calls, ["801080.SI", "801780.SI"])
        pd.testing.assert_frame_equal(actual["universe"], expected["universe"])
        pd.testing.assert_frame_equal(actual["daily_basic"], expected["daily_basic"])

    def test_blank_numeric_fields_remain_missing_and_can_be_saved(self):
        client = FakeClient()
        client.frames[("daily_basic", "20260811")]["turnover_rate_f"] = ["", "0.7", None, "  "]
        frame = pms.collect_pit_market_snapshot(client, "20260811")["daily_basic"]
        self.assertTrue(pd.api.types.is_numeric_dtype(frame.turnover_rate_f))
        self.assertTrue(pd.isna(frame.iloc[0].turnover_rate_f))
        self.assertEqual(frame.iloc[1].turnover_rate_f, 0.7)
        with tempfile.TemporaryDirectory() as tmp:
            frame.to_parquet(Path(tmp) / "snapshot.parquet")

    def test_nonempty_invalid_numeric_value_is_rejected(self):
        client = FakeClient()
        client.frames[("daily_basic", "20260811")]["turnover_rate_f"] = ["bad", 0.7, 0.1, 0.0]
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_requests_delisting_fields_not_in_provider_default_response(self):
        class ReducedDefaultClient(FakeClient):
            def stock_basic(self, *, list_status, fields=None):
                frame = super().stock_basic(list_status=list_status, fields=fields)
                if not fields or "delist_date" not in fields.split(","):
                    return frame.drop(columns=["delist_date"])
                return frame
        snapshot = pms.collect_pit_market_snapshot(ReducedDefaultClient(), "20260811")
        row = snapshot["universe"].set_index("ts_code").loc["000003.SZ"]
        self.assertEqual(row["list_status_at_date"], "D")

    def test_rejects_delisted_security_without_delisting_evidence(self):
        client = FakeClient()
        client.frames[("stock_basic", "D")]["delist_date"] = ""
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_collect_pit_market_snapshot_builds_compatible_frames(self):
        snapshot = pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        universe = snapshot["universe"]
        daily_basic = snapshot["daily_basic"]

        self.assertEqual(list(universe["ts_code"]), ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"])
        self.assertIn("universe_flag", universe.columns)
        self.assertIn("tradable", universe.columns)
        self.assertIn("listing_days", universe.columns)
        self.assertIn("sw2021_l1_name", universe.columns)
        self.assertEqual(universe.loc[universe["ts_code"] == "000001.SZ", "universe_flag"].iloc[0], 1)
        self.assertEqual(universe.loc[universe["ts_code"] == "000002.SZ", "universe_flag"].iloc[0], 0)
        self.assertEqual(universe.loc[universe["ts_code"] == "000003.SZ", "sw2021_l1_name"].iloc[0], None)
        self.assertEqual(universe.loc[universe["ts_code"] == "000003.SZ", "universe_flag"].iloc[0], 0)
        self.assertTrue((universe["used_proxy"] == False).all())  # noqa: E712
        self.assertTrue((daily_basic["used_proxy"] == False).all())  # noqa: E712
        self.assertEqual(snapshot["metadata"]["completeness"], "complete")

    def test_historical_membership_uses_listing_and_delisting_dates_not_current_status(self):
        client = FakeClient()
        historical_date = "20260731"
        client.frames[("stock_st", historical_date)] = pd.DataFrame({"ts_code": []})
        client.frames[("suspend_d", historical_date)] = pd.DataFrame({"ts_code": []})
        daily = client.frames[("daily_basic", "20260811")].copy()
        daily["trade_date"] = historical_date
        client.frames[("daily_basic", historical_date)] = daily

        snapshot = pms.collect_pit_market_snapshot(client, historical_date)
        universe = snapshot["universe"].set_index("ts_code")

        self.assertEqual(universe.loc["000003.SZ", "current_list_status"], "D")
        self.assertEqual(universe.loc["000003.SZ", "list_status_at_date"], "L")
        self.assertEqual(universe.loc["000003.SZ", "universe_flag"], 1)
        self.assertEqual(universe.loc["000004.SZ", "list_status_at_date"], "L")
        self.assertEqual(universe.loc["000004.SZ", "universe_flag"], 1)
        self.assertEqual(universe.loc["000003.SZ", "sw2021_l1_name"], "银行")

    def test_future_listing_and_wrong_date_payload_fail_closed(self):
        client = FakeClient()
        future = client.frames[("stock_basic", "L")].iloc[[0]].copy()
        future["ts_code"] = "000005.SZ"
        future["name"] = "未来上市"
        future["list_date"] = "20260901"
        client.frames[("stock_basic", "L")] = pd.concat(
            [client.frames[("stock_basic", "L")], future], ignore_index=True
        )
        daily = client.frames[("daily_basic", "20260811")].iloc[[0]].copy()
        daily["ts_code"] = "000005.SZ"
        client.frames[("daily_basic", "20260811")] = pd.concat(
            [client.frames[("daily_basic", "20260811")], daily], ignore_index=True
        )
        snapshot = pms.collect_pit_market_snapshot(client, "20260811")
        future_row = snapshot["universe"].set_index("ts_code").loc["000005.SZ"]
        self.assertEqual(future_row["list_status_at_date"], "not_listed")
        self.assertEqual(future_row["universe_flag"], 0)

        client.frames[("daily_basic", "20260811")]["trade_date"] = "20260810"
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_collect_pit_market_snapshot_fails_closed_on_missing_critical_data(self):
        client = FakeClient()
        client.frames[("daily_basic", "20260811")] = pd.DataFrame()
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_collect_pit_market_snapshot_fails_closed_when_sw_membership_is_empty(self):
        client = FakeClient()
        for key in list(client.frames):
            if key[0] == "index_member_all":
                client.frames[key] = client.frames[key].iloc[0:0]
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_collect_pit_market_snapshot_rejects_proxy_provenance(self):
        client = FakeClient()
        client.frames[("daily_basic", "20260811")]["source_provider"] = "local_same_day_proxy"
        with self.assertRaises(pms.PitSnapshotIncomplete):
            pms.collect_pit_market_snapshot(client, "20260811")

    def test_write_snapshot_outputs_compatible_files(self):
        snapshot = pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        with tempfile.TemporaryDirectory() as tmpdir:
            out = pms.write_pit_market_snapshot(snapshot, Path(tmpdir))
            self.assertTrue((Path(tmpdir) / "universe_20260811.parquet").exists())
            self.assertTrue((Path(tmpdir) / "daily_basic_20260811.parquet").exists())
            self.assertTrue((Path(tmpdir) / "pit_market_snapshot_20260811.json").exists())
            self.assertEqual(out["trade_date"], "20260811")

    def test_immutable_snapshot_replay_accepts_identical_and_rejects_changes(self):
        snapshot = pms.collect_pit_market_snapshot(FakeClient(), "20260811")
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = Path(tmpdir)
            first = pms.write_pit_market_snapshot(
                snapshot, output_dir, immutable=True
            )
            second = pms.write_pit_market_snapshot(
                snapshot, output_dir, immutable=True
            )
            self.assertEqual(first, second)

            changed = dict(snapshot)
            changed["universe"] = snapshot["universe"].copy()
            changed["universe"].loc[0, "universe_flag"] = 0
            with self.assertRaises(pms.PitSnapshotIncomplete):
                pms.write_pit_market_snapshot(changed, output_dir, immutable=True)


    def test_zero_paid_waives_sw2021_cache_expiry_while_paid_fails_closed(self):
        from datetime import datetime, timedelta
        import json

        class Down(FakeClient):
            def index_member_all(self, *, l1_code: str):
                raise RuntimeError("rds index_member_all HTTP 401")

        with unittest.mock.patch.object(pms, "MEMBERSHIP_CACHE_MIN_ROWS", 1):
            pms.collect_pit_market_snapshot(FakeClient(), "20260811")
            meta = self.membership_cache.with_suffix(".json")
            meta.write_text(json.dumps({"fetched_at": (datetime.now() - timedelta(days=60)).isoformat(timespec="seconds")}))

            with self.assertRaises(pms.PitSnapshotIncomplete):
                pms.collect_pit_market_snapshot(Down(), "20260811")

            zp = Down()
            zp._skip_paid_primary = True
            snap = pms.collect_pit_market_snapshot(zp, "20260811")
        prov = snap["metadata"]["provenance"]["sw2021_membership"]
        self.assertEqual(prov["source"], "cache_stale")
        self.assertTrue(prov["zero_paid_waived"])
        self.assertGreater(prov["age_days"], 59)


if __name__ == "__main__":
    unittest.main()

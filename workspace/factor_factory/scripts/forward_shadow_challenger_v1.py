#!/usr/bin/env python3
"""forward_shadow_challenger_v1: Isolated Core7P P1 Challenger forward shadow (passive, paper only).

Reads forward_shadow_v2 scores + decisions, optional causal overnight_v1 signals, and production
backtest_cache prices READ-ONLY. Writes ONLY factor_factory/data/forward_shadow/challenger_v1/
(challenger_v1/test/ for --test), plus contracts/forward_shadow_challenger_v1.json on --write-spec.

Tracks 4 staggered H=5 books + matched-window daily settlement (daily.parquet):
  1. v2_baseline_top25    reference mirror of v2's profit_cap4 rule (dedt_ttm > 0, top 25, hold <= 75, SW1 <= 4)
  2. p1_avoid_q05_top25   Lever 1: causal overnight_v1 avoid.q05 new-BUY gate
  3. p1_garp_top25        Lever 3: PIT GARP quality gate + dedt_ttm > 0 shortfall fallback
  4. p1_garp_hybrid_top25 Combined Lever 1 + Lever 2 (open_gap > +3% skip keeping 1/N sleeve in cash) + Lever 3

CLI:
  --write-spec        freeze contracts/forward_shadow_challenger_v1.json (refuses with --test or non-empty ledger)
  --date YYYYMMDD     explicit signal date
  --today-session     resolve today if today is an official trading session
  --prev-session      resolve previous official session if today is an official session
  --as-of YYYYMMDD    pin calendar reference date for --today-session / --prev-session / --summary
  --test              isolated run under challenger_v1/test/, never official, skips frozen-spec check
  --summary           print matched-window evaluation summary (counts-only before first sequential look)
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.dont_write_bytecode = True

import core7p_p1_enhancements as p1  # noqa: E402
import forward_shadow as fs  # noqa: E402  (frozen, read-only)
import forward_shadow_multi as fsm  # noqa: E402  (frozen, read-only)
import kline_quality_gate as kq  # noqa: E402  (frozen, read-only)
import mandate_guard as mg  # noqa: E402  (frozen, read-only)
from zero_paid_fin_v2 import REAL_DEDT_SOURCES  # noqa: E402  (frozen, read-only)

TZ = fs.TZ
rp = fs.rp
WS = ROOT.parent
SPEC_PATH = ROOT / "contracts/forward_shadow_challenger_v1.json"
FS_V2 = ROOT / "data/forward_shadow/v2"
OVN_SIGNALS = ROOT / "data/forward_shadow/overnight_v1/signals"
OUT = ROOT / "data/forward_shadow/challenger_v1"

H = 5
SIZE = 25
HOLD_RANK = 75
CAP = 4
TOPK_KEEP = 400
MAX_BUY_GAP = 0.03
GARP_ROE_MIN = 0.08
SKIP = 6
ANN_WAIT = timedelta(minutes=60)
SIDES: dict[str, float] = {"9.6bp": 0.00096, "15.1bp": 0.00151, "20bp": 0.0020}
FIN_MIN: dict[str, float] = {"qarp_real_dedt_cov": 0.90, "acc_real_cov": 0.90, "ocf_nonfin_cov": 0.85}

BASELINE_BOOK = "v2_baseline_top25"
AVOID_BOOK = "p1_avoid_q05_top25"
GARP_BOOK = "p1_garp_top25"
MIN_SIGNAL_DATE = "20261207"
MIN_SUMMARY_ANN_DAYS = 20
HYBRID_BOOK = "p1_garp_hybrid_top25"

BOOKS: dict[str, dict[str, Any]] = {
    BASELINE_BOOK: {
        "col": "core7p_native",
        "enter": SIZE,
        "hold": HOLD_RANK,
        "mode": "profit",
        "use_overnight": False,
        "max_buy_gap": None,
        "needs_fin": True,
        "judged": False,
    },
    AVOID_BOOK: {
        "col": "core7p_native",
        "enter": SIZE,
        "hold": HOLD_RANK,
        "mode": "profit",
        "use_overnight": True,
        "max_buy_gap": None,
        "needs_fin": True,
        "judged": True,
    },
    GARP_BOOK: {
        "col": "core7p_native",
        "enter": SIZE,
        "hold": HOLD_RANK,
        "mode": "garp",
        "use_overnight": False,
        "max_buy_gap": None,
        "needs_fin": True,
        "judged": True,
    },
    HYBRID_BOOK: {
        "col": "core7p_native",
        "enter": SIZE,
        "hold": HOLD_RANK,
        "mode": "garp",
        "use_overnight": True,
        "max_buy_gap": MAX_BUY_GAP,
        "needs_fin": True,
        "judged": True,
    },
}

SPEC: dict[str, Any] = {
    "spec_id": "forward_shadow_challenger_v1",
    "inception_min_signal_date": "20261207",
    "relation": (
        "Isolated Core7P P1 Challenger zero-paid forward shadow next to forward_shadow_v2 and "
        "overnight_v1 (both frozen, read-only); writes ONLY factor_factory/data/forward_shadow/challenger_v1/"
    ),
    "universe": (
        "rows of forward_shadow_v2 scores/v2_scores_<D>.parquet minus every code not matching "
        "^(60\\d{4}\\.SH|00\\d{4}\\.SZ|30\\d{4}\\.SZ)$ (scripts/mandate_guard.py), fail-closed"
    ),
    "inputs_read_only": {
        "v2_scores": "factor_factory/data/forward_shadow/v2/scores/v2_scores_<D>.parquet",
        "v2_decisions": "factor_factory/data/forward_shadow/v2/decisions.jsonl (verifies v2 recorded <D>)",
        "overnight_v1": (
            "factor_factory/data/forward_shadow/overnight_v1/signals/<D>.json (optional causal overlay: "
            "used ONLY when signal_date == D, official is True, not test, and written_at < T+1 09:30; "
            "records overnight_signal_used: bool; degrades cleanly to empty avoid set when absent)"
        ),
        "prices": "stock_data/03-working/backtest_cache/{stk_factor_<d>,daily_<d>}.parquet",
    },
    "books": {
        k: {
            "signal": v["col"],
            "enter": v["enter"],
            "hold": v["hold"],
            "mode": v["mode"],
            "uses_overnight_avoid_q05": v["use_overnight"],
            "max_buy_gap": v["max_buy_gap"],
            "needs_fundamentals": v["needs_fin"],
            "judged": v["judged"],
        }
        for k, v in BOOKS.items()
    },
    "book_rules": {
        BASELINE_BOOK: (
            "reference mirror of forward_shadow_v2 core7p_profitable_top25: finite dedt_ttm > 0 & finite "
            "core7p_native, top 25, keep held ranked <= 75 under SW1 <= 4, fill under SW1 <= 4, T+1 open D4"
        ),
        AVOID_BOOK: (
            "Lever 1: v2_baseline_top25 + block new BUY entries appearing in causal overnight_v1 avoid.q05 "
            "(replacing with next highest-ranked eligible stock under SW1 <= 4); held names <= 75 retained"
        ),
        GARP_BOOK: (
            "Lever 3: strictly causal PIT GARP constrained set: dedt_ttm > 0 AND ((dedt_yoy > 0.0) | "
            "(roe_dedt >= 0.08)) AND (~ocf_applicable | (ocf_ttm > 0.0)), ranked by core7p_native, top 25, "
            "hold <= 75 within GARP set, SW1 <= 4; if < 25 slots fill from GARP, fill remainder from "
            "dedt_ttm > 0 under SW1 <= 4 and record garp_shortfall"
        ),
        HYBRID_BOOK: (
            "Combined P1 primary challenger (Lever 1 + Lever 2 + Lever 3): PIT GARP quality gate + causal "
            "overnight_v1 avoid.q05 new-BUY gate + T+1 open execution discipline (skip new BUYs with "
            "open / pre_close - 1 > +3.0%, keeping skipped 1/N sleeves in cash until next rebalance)"
        ),
        "missed_rebalance": (
            "a sub-book whose signal night has no decision keeps its old book and is non-official until "
            "its next decided rebalance"
        ),
        "bench_ew": "equal weight of universe(D-1), daily, suspended = 0; skipped on empty-quote days",
    },
    "rhythm": (
        "5 staggered sub-books; sub-book k rebalances when (sessions since anchor) % 5 == k; "
        "book return = mean of the 5 sub-book daily returns once all 5 sub-books are live"
    ),
    "execution": (
        "T+1 open D4 rules: buy blocked if not traded or open >= limit-up - 0.001; sell blocked if not "
        "traded or open <= limit-down + 0.001 (held, sold at first sellable open, cash until next rebalance); "
        "for p1_garp_hybrid_top25, planned new BUYs opening > +3.0% above pre_close are skipped and kept in "
        "their 1/N cash sleeve until next rebalance"
    ),
    "costs_one_way": SIDES,
    "official": (
        "two-phase fail-closed persistence before T+1 09:30 Asia/Shanghai: Phase 1 writes immutable "
        "holdings/universe to decisions.jsonl with official=false and commit_phase='pending'; Phase 2 "
        "promotes commit_phase='confirmed' ONLY if post-write clock re-read is strictly before T+1 09:30 "
        "(any crash or interruption before Phase 2 leaves commit_phase!='confirmed' and heals/settles as "
        "non-official); deadline not computable, proxy universe, ex-dividend unavailability (exdiv_ok "
        "fail-closed), failed K-line gate, or non-official forward_shadow_v2 record -> non-official; "
        "fundamentals healthy (qarp_real_dedt_cov >= 0.90 AND acc_real_cov >= 0.90 AND ocf_nonfin_cov >= 0.85) "
        "required for official books; every non-official decision logs a row in gaps.jsonl; no decision "
        "written while zero_paid_daily / forward_shadow_v1 / forward_shadow_v2 run"
    ),
    "schedule": (
        "Hermes weekdays 23:55 evening (--today-session) after forward_shadow_v2 (23:40); "
        "08:42 premarket (--prev-session); 09:36 cutoff (forward_shadow_challenger_v1_cutoff.sh -> cutoff); "
        "ops/hermes/stock/forward_shadow_challenger_v1.sh"
    ),
    "evaluation": {
        "primary_hypothesis": (
            "p1_garp_top25 - v2_baseline_top25 daily net (9.6bp) > 0, Newey-West t (lag 5), evaluated "
            "strictly over matched official dates where all 5 sub-books are live (selected as single primary "
            "challenger arm from Part 1 1-year causal backtest: +12.02%/yr, NW t=1.803 vs B0, lower turnover & MaxDD)"
        ),
        "secondary_hybrid_arm": (
            "p1_garp_hybrid_top25 - v2_baseline_top25 daily net (9.6bp) > 0, Newey-West t (lag 5) "
            "(Part 1 1-year causal backtest: +9.75%/yr vs B0, lowest MaxDD -21.67% vs -24.60%)"
        ),
        "secondary": (
            "p1_avoid_q05_top25 - v2_baseline_top25 (tail-risk guardrail arm); each book vs matched "
            "bench_ew; 15.1bp and 20bp cost tiers; subbook_0..4 inception cohort tracker"
        ),
        "sequential_looks": {
            "2027-05-31": 3.46,
            "2027-11-30": 2.45,
            "2028-05-31": 2.00,
            "2028-11-30": 1.73,
        },
        "multiple_testing_guard": (
            "p1_garp_top25 is the single pre-registered primary challenger arm tested at the nominal sequential "
            "boundary; p1_garp_hybrid_top25 and p1_avoid_q05_top25 are pre-registered secondary/ablation arms "
            "interpreted under Holm-Bonferroni step-down if considered for standalone promotion"
        ),
        "futility": "at any look from 2027-11-30: primary t <= -1.0 -> close the challenger arm",
        "before_first_look": "status and structural counts only in non-test summary (no return statistics printed)",
        "warm_up": "the first 6 matched 5-subbook sessions after anchor are excluded in formal sequential tests",
        "matched_window_rule": (
            "paired diffs and bench_ew excess in summary() are computed ONLY over matched dates where all 4 "
            "books (all 5 sub-books live) and bench_ew are simultaneously present; subbook_0..4 cohorts "
            "track matched single-subbook dates from day 1"
        ),
        "honesty": (
            "paired Top-25 sleeves sharing ~60-85% overlap have tracking-diff sd ~5-8%/yr; a true +2-4%/yr "
            "improvement yields expected t ~0.5-1.1 after 1 year, so sequential looks primarily guard against "
            "degradation while accumulating clean out-of-sample evidence"
        ),
    },
    "pre_registration_evidence_2026-12-06": {
        "artifact": "factor_factory/outputs/p1_challenger_eval_20261206.json",
        "zero_parameter_tuning": True,
        "w1a_1y_20251202_20261204_9_6bp": {
            "B0_profitable_top25": {"cum_net_pct": -3.524, "ann_net_pct": 0.76, "cum_excess_bench_pct": 16.483, "nw_t_bench": 1.542, "max_dd_pct": -24.601, "turnover_ann": 16.123},
            "L3_garp_quality_gate": {"cum_net_pct": 8.723, "ann_net_pct": 12.78, "cum_diff_vs_B0_pct": 12.247, "ann_diff_vs_B0_pct": 12.02, "nw_t_vs_B0": 1.803, "max_dd_pct": -22.038, "turnover_ann": 15.185},
            "C_garp_avoid_open3pct": {"cum_net_pct": 6.445, "ann_net_pct": 10.51, "cum_diff_vs_B0_pct": 9.969, "ann_diff_vs_B0_pct": 9.75, "nw_t_vs_B0": 1.324, "max_dd_pct": -21.668, "turnover_ann": 15.235},
            "L2_open_gap_cap_3pct": {"cum_net_pct": -5.969, "ann_net_pct": -1.96, "cum_diff_vs_B0_pct": -2.446, "ann_diff_vs_B0_pct": -2.72, "nw_t_vs_B0": -0.877, "max_dd_pct": -25.825, "turnover_ann": 15.833},
        },
        "w2a_live_overnight_v1_20261116_20261204_note": (
            "Over 14 scorable official overnight_v1 sessions, Core7P top-25 profitable names had near-zero "
            "collision with avoid.q05 (0.00% portfolio diff on H=1, +2.1bp mean stock excess on H=5), confirming "
            "avoid.q05 acts as a low-friction tail-risk guardrail without hurting normal turnover."
        ),
    },
    "writes": "factor_factory/data/forward_shadow/challenger_v1/ only",
}


# ---------------------------------------------------------------------------
# Atomic IO, Locking & Spec Verification
# ---------------------------------------------------------------------------

def _canonical_spec_hash(obj: dict[str, Any]) -> str:
    body = {k: v for k, v in obj.items() if k not in ("spec_hash", "frozen_at")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def spec_hash() -> str:
    return _canonical_spec_hash(SPEC)


def _now() -> datetime:
    return datetime.now(TZ)


def _fsync_dir(dir_path: Path) -> None:
    try:
        dir_fd = os.open(str(dir_path), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=f".{path.stem}.", suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(json.dumps(obj, ensure_ascii=False, indent=1))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _write_parquet_atomic(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=str(path.parent), prefix=f".{path.stem}.", suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
        df.to_parquet(tmp_path, index=False)
        with open(tmp_path, "rb") as rfh:
            os.fsync(rfh.fileno())
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


class _DeadlineCrossed(Exception):
    pass


def _append_jsonl_atomic(path: Path, rec: dict[str, Any], *, before_replace=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    payload = existing + line
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _rewrite_jsonl_atomic(path: Path, recs: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in recs)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        _fsync_dir(path.parent)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _sanitize_late_decisions(decs: list[dict[str, Any]], gaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fail-closed: any decision not in commit_phase=='confirmed', marked late, or gapped as late/interrupted is non-official."""
    bad_gap_dates = {
        str(g.get("signal_date"))
        for g in gaps
        if g.get("reason") in ("post_replace_deadline_crossed", "late", "interrupted_before_deadline_confirm")
    }
    out = []
    for d in decs:
        unconfirmed = d.get("commit_phase") != "confirmed"
        is_bad = unconfirmed or bool(d.get("late")) or (str(d.get("signal_date")) in bad_gap_dates)
        if is_bad:
            d = {
                **d,
                "late": bool(d.get("late")) or (str(d.get("signal_date")) in bad_gap_dates) or (d.get("commit_phase") == "pending"),
                "official": False,
                "official_books": {b: False for b in BOOKS},
            }
        out.append(d)
    return out


def paths(test: bool, *, create: bool = True) -> dict[str, Path]:
    base = OUT / "test" if test else OUT
    if create:
        for sub in ("", "runs"):
            (base / sub).mkdir(parents=True, exist_ok=True)
    return {
        "base": base,
        "decisions": base / "decisions.jsonl",
        "gaps": base / "gaps.jsonl",
        "daily": base / "daily.parquet",
        "subbooks_daily": base / "subbooks_daily.parquet",
        "state": base / "state.json",
        "runs": base / "runs",
    }


@contextmanager
def _challenger_lock(base_dir: Path):
    base_dir.mkdir(parents=True, exist_ok=True)
    lock_path = base_dir / ".challenger.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _verify_frozen_spec() -> None:
    if not SPEC_PATH.exists():
        raise SystemExit("forward_shadow_challenger_v1 spec missing, changed or uncommitted: refusing")
    try:
        saved = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"forward_shadow_challenger_v1 spec unreadable: {exc}: refusing") from exc
    if not isinstance(saved, dict):
        raise SystemExit("forward_shadow_challenger_v1 spec invalid: refusing")
    computed_saved_hash = _canonical_spec_hash(saved)
    if (
        computed_saved_hash != saved.get("spec_hash")
        or computed_saved_hash != spec_hash()
        or not fs.committed_and_clean(SPEC_PATH)
    ):
        raise SystemExit("forward_shadow_challenger_v1 spec missing, changed or uncommitted: refusing")


# ---------------------------------------------------------------------------
# Upstream Read-Only Checks & Gates
# ---------------------------------------------------------------------------

def board_ok(codes) -> np.ndarray:
    return mg.is_allowed_mandate_board(list(codes))


def v2_recorded(d: str) -> dict[str, Any] | None:
    return next((b for b in fs.read_jsonl(FS_V2 / "decisions.jsonl") if b.get("signal_date") == d), None)


def pipelines_running() -> bool:
    for pat in (
        r"zero_paid_daily\.py",
        r"scripts/forward_shadow\.py",
        r"forward_shadow_v2(_cutoff)?\.(sh|py)",
    ):
        try:
            rc = subprocess.run(["pgrep", "-f", pat], capture_output=True).returncode
        except OSError:
            return True
        if rc != 1:
            return True
    return False


def exdiv_ok(d: str) -> bool:
    """Fail-closed Round-4 ex-dividend validation mirroring forward_shadow_v2.exdiv_ok."""
    dp = fsm.rp.BACKTEST_CACHE / f"daily_{d}.parquet"
    if not dp.exists():
        return False
    try:
        cols = pd.read_parquet(dp)
    except Exception:
        return False
    if cols.empty:
        return False
    has_tdx = True if "source_provider" not in cols.columns else bool(
        (cols["source_provider"].astype("string").fillna("") == "tdx_api").any()
    )
    if has_tdx and "pre_close_source" not in cols.columns:
        return False
    if "pre_close_source" in cols.columns:
        pcs = cols["pre_close_source"].astype("string").fillna("")
        if has_tdx:
            if "source_provider" in cols.columns:
                tdx_mask = cols["source_provider"].astype("string").fillna("") == "tdx_api"
                if bool((pcs[tdx_mask].str.strip() == "").any()):
                    return False
            elif bool((pcs.str.strip() == "").any()):
                return False
        if bool(pcs.str.contains("unavailable", regex=False).any()):
            ev_p = WS / f"stock_data/03-working/fundamental_cache/ex_dividend/events_{d}_{d}.parquet"
            if not ev_p.exists():
                return False
            try:
                if len(pd.read_parquet(ev_p)) != 0:
                    return False
            except Exception:
                return False
    cc_p = WS / f"stock_data/03-working/health/price_crosscheck/crosscheck_{d}.json"
    if has_tdx:
        if not cc_p.exists():
            return False
        try:
            cc = json.loads(cc_p.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(cc, dict):
            return False
        if cc.get("pre_close_exdiv_ok") is not True:
            return False
        if str(cc.get("pre_close_exdiv_status") or "") != "ok":
            return False
        unavail = cc.get("pre_close_exdiv_unavailable_rows")
        if unavail is not None:
            if (
                isinstance(unavail, bool)
                or not isinstance(unavail, (int, float))
                or not math.isfinite(unavail)
                or unavail > 0
            ):
                return False
    elif cc_p.exists():
        try:
            cc = json.loads(cc_p.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(cc, dict):
            return False
        ex_val = cc.get("pre_close_exdiv_ok")
        ex_status = str(cc.get("pre_close_exdiv_status") or "")
        if ex_val is False or str(ex_val or "").startswith("error:") or ex_status.startswith("error:") or ex_status == "mismatch":
            return False
    return True


def _compute_coverage_from_scores(df: pd.DataFrame) -> dict[str, Any]:
    tot = int(len(df))
    if tot == 0:
        return {k: None for k in ("qarp_real_dedt_cov", "acc_real_cov", "ocf_nonfin_cov", "rev_ttm_cov", "dedt_ttm_cov")} | {"n_mask": 0}
    real_src = (
        df["dedt_source"].fillna("missing").isin(REAL_DEDT_SOURCES).to_numpy(dtype=bool)
        if "dedt_source" in df.columns
        else np.zeros(tot, dtype=bool)
    )
    dedt_fin = np.isfinite(pd.to_numeric(df["dedt_ttm"], errors="coerce").to_numpy(dtype=np.float64))
    if "qarp_pit_si" in df.columns:
        qarp_ok = np.isfinite(pd.to_numeric(df["qarp_pit_si"], errors="coerce").to_numpy(dtype=np.float64)) & real_src
    else:
        qarp_ok = dedt_fin & real_src
    if "acc_pit_si" in df.columns:
        acc_ok = np.isfinite(pd.to_numeric(df["acc_pit_si"], errors="coerce").to_numpy(dtype=np.float64))
    else:
        acc_ok = np.isfinite(pd.to_numeric(df["core7p_native"], errors="coerce").to_numpy(dtype=np.float64))
    rev_ok = (
        np.isfinite(pd.to_numeric(df["rev_yoy"], errors="coerce").to_numpy(dtype=np.float64))
        if "rev_yoy" in df.columns
        else dedt_fin
    )
    ind_s = p1._clean_ind_series(df)
    app = p1._clean_ocf_applicable(df, ind_s)
    ocf_fin = (
        np.isfinite(pd.to_numeric(df["ocf_ttm"], errors="coerce").to_numpy(dtype=np.float64))
        if "ocf_ttm" in df.columns
        else np.zeros(tot, dtype=bool)
    )
    return {
        "n_mask": tot,
        "qarp_real_dedt_cov": float(qarp_ok.sum() / tot),
        "acc_real_cov": float(acc_ok.sum() / tot),
        "ocf_nonfin_cov": float((app & ocf_fin).sum() / app.sum()) if app.sum() else None,
        "rev_ttm_cov": float(rev_ok.sum() / tot),
        "dedt_ttm_cov": float(dedt_fin.sum() / tot),
    }


def load_v2_scores_day(d: str, v2_dec: dict[str, Any] | None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read stored v2_scores_<D>.parquet READ-ONLY, enforce strict mandate, and extract health metadata."""
    sp = FS_V2 / "scores" / f"v2_scores_{d}.parquet"
    raw = pd.read_parquet(sp)
    if "ts_code" not in raw.columns:
        raise ValueError(f"v2_scores_{d}.parquet missing ts_code column")
    raw["ts_code"] = raw["ts_code"].astype(str)
    df = raw[board_ok(raw["ts_code"])].copy()
    if not df["ts_code"].is_unique:
        raise ValueError(f"v2_scores_{d}.parquet has duplicate ts_code after strict mandate filter")
    mg.assert_strict_mandate(df["ts_code"])
    df["ind_sw1_name"] = p1._clean_ind_series(df)
    df["ocf_applicable"] = p1._clean_ocf_applicable(df, df["ind_sw1_name"])
    df = df.sort_values(["core7p_native", "ts_code"], ascending=[False, True], na_position="last").reset_index(drop=True)

    v2_cov = (v2_dec or {}).get("coverage")
    if isinstance(v2_cov, dict) and all(k in v2_cov for k in FIN_MIN):
        cov = dict(v2_cov)
    else:
        cov = _compute_coverage_from_scores(df)

    v2_scorer = (v2_dec or {}).get("scorer") or {}
    v2_uni = v2_scorer.get("universe") if isinstance(v2_scorer, dict) else {}
    universe_mode = (v2_uni or {}).get("universe_degraded_mode")
    if universe_mode is None:
        universe_mode = "none" if (v2_dec and v2_dec.get("official") is True) else "unknown"

    degraded_pillars = list((v2_dec or {}).get("degraded_pillars") or [])
    scores_sha = hashlib.sha256(
        pd.util.hash_pandas_object(df[["ts_code", "core7p_native"]], index=False).to_numpy().tobytes()
    ).hexdigest()[:16]
    meta = {
        "signal_date": d,
        "coverage": cov,
        "degraded_pillars": degraded_pillars,
        "universe": {
            "size": int(len(df)),
            "universe_degraded_mode": universe_mode,
            "v2_scores_sha256_16": scores_sha,
        },
    }
    return df, meta


def fin_healthy(cov: dict[str, Any] | None) -> tuple[bool, list[str]]:
    bad = []
    for k, thr in FIN_MIN.items():
        v = (cov or {}).get(k)
        if v is None or not (isinstance(v, (int, float)) and math.isfinite(v)) or v < thr:
            bad.append(k)
    return (not bad), bad


def is_late(deadline, now) -> bool:
    return deadline is None or now >= deadline


def official_base(
    test: bool,
    late: bool,
    universe_mode: str | None,
    v2_dec: dict[str, Any] | None,
    kline_ok: bool,
    exdiv_healthy: bool = True,
) -> bool:
    return bool(
        (not test)
        and (not late)
        and universe_mode == "none"
        and v2_dec is not None
        and v2_dec.get("official") is True
        and kline_ok
        and exdiv_healthy
    )


def official_reason(test: bool, late: bool, base: bool, fin_ok: bool, exdiv_healthy: bool = True) -> str | None:
    if test:
        return "test"
    if late:
        return "late"
    if not exdiv_healthy:
        return "exdiv_unavailable"
    if not base:
        return "non_official_inputs"
    if not fin_ok:
        return "fin_coverage_low"
    return None


def should_wait(test: bool, late: bool, running: bool, fin_ok: bool, deadline, now) -> str | None:
    if test or late:
        return None
    if running:
        return "waiting_for_pipelines"
    if (not fin_ok) and deadline is not None and deadline - now > ANN_WAIT:
        return "waiting_for_fundamentals"
    return None


# ---------------------------------------------------------------------------
# Book Lists, Deterministic Replay & Settlement
# ---------------------------------------------------------------------------

def book_lists(df: pd.DataFrame, book: str, *, avoid_q05: set[str] | None = None) -> dict[str, Any]:
    spec = BOOKS[book]
    q05 = avoid_q05 if spec["use_overnight"] else None
    return p1.build_p1_book_list(
        df,
        mode=spec["mode"],
        avoid_q05=q05,
        exit_q02=False,
        max_buy_gap=spec["max_buy_gap"],
        size=spec["enter"],
        hold_rank=spec["hold"],
        cap=CAP,
        topk_keep=TOPK_KEEP,
    )


def replay(
    decisions: list[dict[str, Any]],
    cal: list[str],
    upto: str,
    *,
    return_details: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    return p1.replay_books(
        decisions,
        cal,
        upto,
        BOOKS,
        sides=SIDES,
        h=H,
        cap=CAP,
        return_details=return_details,
    )


def settle(P: dict[str, Path], cal: list[str], upto: str) -> dict[str, Any]:
    raw_decs = fs.read_jsonl(P["decisions"])
    gaps = fs.read_jsonl(P["gaps"])
    decs = _sanitize_late_decisions(raw_decs, gaps)
    df, det = replay(decs, cal, upto, return_details=True)
    if not df.empty:
        _write_parquet_atomic(P["daily"], df)
    sub_df = det["subbook_daily"]
    if not sub_df.empty:
        _write_parquet_atomic(P["subbooks_daily"], sub_df)
    return {
        "settled_days": int(df["date"].nunique()) if (not df.empty and "book" in df.columns and not df[df["book"] != "bench_ew"].empty) else 0,
        "bench_days": int(df[df["book"] == "bench_ew"]["date"].nunique()) if not df.empty else 0,
        "subbook_settled_rows": int(len(sub_df)),
        "decisions": len(decs),
        "official_decisions": sum(1 for x in decs if x.get("official")),
    }


# ---------------------------------------------------------------------------
# Self-Heal & Main Decision Engine
# ---------------------------------------------------------------------------

def _clean(v):
    if isinstance(v, (float, np.floating)):
        fv = float(v)
        return fv if math.isfinite(fv) else None
    return v


def _state_coverage(cov: dict[str, Any] | None) -> dict[str, Any]:
    return {k: _clean((cov or {}).get(k)) for k in ("qarp_real_dedt_cov", "acc_real_cov", "ocf_nonfin_cov")}


def _valid_json_dict(path: Path, required: dict[str, object] | None = None, keys: tuple[str, ...] = ()) -> dict | None:
    if not path.exists():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    for k, v in (required or {}).items():
        if obj.get(k) != v:
            return None
    if any(k not in obj for k in keys):
        return None
    return obj


def _heal_decided(
    d: str,
    dec: dict[str, Any],
    P: dict[str, Path],
    st: dict[str, Any],
    now: datetime,
    *,
    test: bool = False,
    is_latest: bool = True,
    gaps: list[dict[str, Any]] | None = None,
) -> None:
    was_pending = (not test) and (dec.get("commit_phase") == "pending")
    if was_pending:
        dec = {
            **dec,
            "commit_phase": "interrupted_demoted",
            "late": True,
            "official": False,
            "official_books": {b: False for b in BOOKS},
            "interrupted_healed_at": now.isoformat(),
        }
        cur_decs = [dec if x.get("signal_date") == d else x for x in fs.read_jsonl(P["decisions"])]
        _rewrite_jsonl_atomic(P["decisions"], cur_decs)
    elif dec.get("commit_phase") != "confirmed":
        dec = {
            **dec,
            "official": False,
            "official_books": {b: False for b in BOOKS},
        }
    run_p = P["runs"] / f"run_{d}.json"
    run_old = _valid_json_dict(
        run_p,
        {"signal_date": d, "status": "decided"},
        keys=("official", "official_books", "overnight_signal_used", "coverage"),
    )
    need_run = run_old is None
    if is_latest:
        st_old = _valid_json_dict(
            P["state"],
            {"last_signal_date": d, "signal_date": d, "status": "decided"},
            keys=("official", "official_books", "overnight_signal_used", "coverage"),
        )
        need_state = st_old is None
    else:
        need_state = False

    official_books = dict(dec.get("official_books") or {})
    gaps_list = gaps if gaps is not None else fs.read_jsonl(P["gaps"])
    need_gap = (not test) and (not official_books or not all(official_books.values())) and (
        not any(g.get("signal_date") == d for g in gaps_list)
    )
    if was_pending:
        need_run = True
        need_state = is_latest
    if not (need_run or need_state or need_gap):
        return

    fin_ok = bool(dec.get("fin_healthy", False))
    late_dec = bool(dec.get("late", False))
    base_dec = bool(dec.get("official", False))
    ex_ok_dec = bool(dec.get("exdiv_ok", True))

    if need_gap:
        gap_rec = {
            "signal_date": d,
            "reason": ("interrupted_before_deadline_confirm" if was_pending else official_reason(test, late_dec, base_dec, fin_ok, exdiv_healthy=ex_ok_dec)),
            "official_books": official_books,
            "fin_failing": list(dec.get("fin_failing") or []),
            "exdiv_ok": ex_ok_dec,
            "at": dec.get("recorded_at") or now.isoformat(),
            "spec_hash": dec.get("spec_hash") or spec_hash(),
        }
        _append_jsonl_atomic(P["gaps"], gap_rec)

    out = {
        "signal_date": d,
        "status": "decided",
        "subbook": dec.get("subbook"),
        "official": bool(dec.get("official")),
        "official_books": official_books,
        "degraded": bool(dec.get("degraded")),
        "fin_healthy": fin_ok,
        "overnight_signal_used": bool(dec.get("overnight_signal_used", False)),
        "garp_shortfall": int(((dec.get("books") or {}).get(GARP_BOOK) or {}).get("garp_shortfall", 0)),
        "coverage": _state_coverage(dec.get("coverage")),
        "degraded_pillars": list(dec.get("degraded_pillars") or []),
        **st,
    }
    if need_run:
        _write_json_atomic(run_p, {**out, "at": dec.get("recorded_at") or now.isoformat()})
    if need_state:
        _write_json_atomic(P["state"], {"last_signal_date": d, "updated_at": now.isoformat(), **out})


def run(d: str | None, test: bool) -> dict[str, Any]:
    if not test:
        _verify_frozen_spec()
    cal = fs.official_sessions("99999999")
    if d is None:
        raise SystemExit("--date, --today-session or --prev-session is required")
    if d not in cal:
        raise SystemExit(f"{d} is not an official session")
    if not test and d < MIN_SIGNAL_DATE:
        return {"signal_date": d, "status": "before_inception", "min_signal_date": MIN_SIGNAL_DATE}
    P = paths(test, create=True)
    with _challenger_lock(P["base"]):
        return _run_locked(d, test, P, cal)


def _run_locked(d: str, test: bool, P: dict[str, Path], cal: list[str]) -> dict[str, Any]:
    decisions = fs.read_jsonl(P["decisions"])
    gaps = fs.read_jsonl(P["gaps"])
    now = _now()
    after = [x for x in cal if x > d]
    deadline = fs.entry_deadline(after)
    late = is_late(deadline, now)

    existing = next((x for x in decisions if x["signal_date"] == d), None)
    if existing is not None:
        latest_d = max(x["signal_date"] for x in decisions)
        st = settle(P, cal, max(d, latest_d))
        _heal_decided(d, existing, P, st, now, test=test, is_latest=(d == latest_d), gaps=gaps)
        return {"signal_date": d, "status": "already_decided", **st}

    v2_dec = v2_recorded(d)
    v2_scores_path = FS_V2 / "scores" / f"v2_scores_{d}.parquet"
    ready = v2_dec is not None and v2_scores_path.exists()
    if not ready:
        if late and not test and not any(g.get("signal_date") == d for g in gaps):
            _append_jsonl_atomic(P["gaps"], {
                "signal_date": d,
                "reason": "forward_shadow_v2 not recorded by T+1 09:30",
                "at": now.isoformat(),
                "spec_hash": spec_hash(),
            })
            return {"signal_date": d, "status": "gap_logged"}
        return {"signal_date": d, "status": "waiting_for_forward_shadow_v2"}

    if not test and pipelines_running():
        if late:
            if not any(g.get("signal_date") == d for g in gaps):
                _append_jsonl_atomic(P["gaps"], {
                    "signal_date": d,
                    "reason": "pipelines_running_at_cutoff",
                    "at": now.isoformat(),
                    "spec_hash": spec_hash(),
                })
            return {"signal_date": d, "status": "gap_logged"}
        return {"signal_date": d, "status": "waiting_for_pipelines"}

    df, meta = load_v2_scores_day(d, v2_dec)
    px = fsm.day_prices(d)
    gate = kq.check_day(px, df["ts_code"].astype(str))
    if not gate["ok"]:
        if late and not test and not any(g.get("signal_date") == d for g in gaps):
            _append_jsonl_atomic(P["gaps"], {
                "signal_date": d,
                "reason": "kline_gate_failed",
                "gate": gate,
                "at": now.isoformat(),
                "spec_hash": spec_hash(),
            })
        return {"signal_date": d, "status": "kline_gate_failed", "gate": gate}

    ex_ok = exdiv_ok(d)
    fin_ok, fin_bad = fin_healthy(meta["coverage"])
    wait = should_wait(test, late, False, fin_ok, deadline, now)
    if wait:
        return {"signal_date": d, "status": wait, "fin_failing": fin_bad, "coverage": meta["coverage"]}

    # Optional causal overnight_v1 tail-risk overlay (written ~14:47 CST on D)
    ovn = p1.load_overnight_avoid_signal(d, signals_dir=OVN_SIGNALS, entry_deadline=deadline)
    avoid_q05 = ovn["q05"] if ovn["used"] else set()

    anchor = decisions[0]["anchor"] if decisions else d
    k = (len([x for x in cal if anchor <= x <= d]) - 1) % H
    books = {b: book_lists(df, b, avoid_q05=avoid_q05) for b in BOOKS}
    garp_shortfall = int(books[GARP_BOOK].get("garp_shortfall", 0))
    code_commit = rp.git_commit()

    def _build_dec(
        rec_now: datetime,
        rec_late: bool,
        *,
        commit_phase: str,
        confirmed_at: str | None = None,
    ) -> dict[str, Any]:
        allow_official = (commit_phase == "confirmed") and (not rec_late) and (not test)
        rec_base = (
            official_base(
                test,
                rec_late,
                meta["universe"].get("universe_degraded_mode"),
                v2_dec,
                bool(gate["ok"]),
                exdiv_healthy=ex_ok,
            )
            if allow_official
            else False
        )
        rec_off_books = (
            {b: bool(rec_base and (fin_ok or not spec["needs_fin"])) for b, spec in BOOKS.items()}
            if allow_official
            else {b: False for b in BOOKS}
        )
        rec_obj: dict[str, Any] = {
            "signal_date": d,
            "anchor": anchor,
            "subbook": k,
            "recorded_at": rec_now.isoformat(),
            "entry_deadline": deadline.isoformat() if deadline else None,
            "commit_phase": commit_phase,
            "confirmed_at": confirmed_at,
            "late": bool(rec_late),
            "spec_hash": spec_hash(),
            "code_commit": code_commit,
            "universe": df["ts_code"].tolist(),
            "kline_gate": gate,
            "exdiv_ok": bool(ex_ok),
            "degraded": bool((not fin_ok) or meta["degraded_pillars"]),
            "fin_healthy": bool(fin_ok),
            "fin_failing": fin_bad,
            "coverage": meta["coverage"],
            "degraded_pillars": meta["degraded_pillars"],
            "v2_upstream": {
                "v2_official": bool(v2_dec.get("official")) if v2_dec else False,
                "v2_spec_hash": v2_dec.get("spec_hash") if v2_dec else None,
                "universe": meta["universe"],
            },
            "overnight_signal_used": bool(ovn["used"]),
            "overnight_signal": {
                "used": bool(ovn["used"]),
                "reason": ovn["reason"],
                "written_at": ovn["written_at"],
                "n_q05": int(ovn["n_q05"]),
                "n_q02": int(ovn["n_q02"]),
            },
            "garp_diag": {
                "n_garp_eligible": int(books[GARP_BOOK].get("n_garp_eligible", 0)),
                "garp_shortfall": garp_shortfall,
            },
            "books": books,
            "official_books": rec_off_books,
            "official": bool(rec_base),
        }
        return rec_obj

    now = _now()
    late = is_late(deadline, now)

    if test:
        rec = _build_dec(now, late, commit_phase="test")
        _append_jsonl_atomic(P["decisions"], rec)
    elif late or deadline is None:
        rec = _build_dec(now, True, commit_phase="late")
        _append_jsonl_atomic(P["decisions"], rec)
    else:
        # Phase 1 (Fail-Closed): persist immutable holdings & universe with official=False, commit_phase='pending'.
        # Any crash during or after Phase 1 before Phase 2 completes leaves official=False on disk!
        def _guard_deadline() -> None:
            if is_late(deadline, _now()):
                raise _DeadlineCrossed()

        try:
            rec_pending = _build_dec(now, False, commit_phase="pending")
            _append_jsonl_atomic(P["decisions"], rec_pending, before_replace=_guard_deadline)
        except _DeadlineCrossed:
            now = _now()
            late = True
            rec = _build_dec(now, True, commit_phase="late")
            _append_jsonl_atomic(P["decisions"], rec)
        else:
            # Phase 1 holdings are now provably durable on disk; re-read clock to verify Phase 1 finished < T+1 09:30!
            confirm_now = _now()
            if is_late(deadline, confirm_now):
                now = confirm_now
                late = True
                rec = _build_dec(confirm_now, True, commit_phase="late_post_write")
                rec["post_replace_demoted_at"] = confirm_now.isoformat()
                cur_decs = [rec if x.get("signal_date") == d else x for x in fs.read_jsonl(P["decisions"])]
                _rewrite_jsonl_atomic(P["decisions"], cur_decs)
                _append_jsonl_atomic(P["gaps"], {
                    "signal_date": d,
                    "reason": "post_replace_deadline_crossed",
                    "official_books": rec["official_books"],
                    "fin_failing": fin_bad,
                    "exdiv_ok": bool(ex_ok),
                    "at": confirm_now.isoformat(),
                    "spec_hash": spec_hash(),
                })
            else:
                # Phase 2: Phase 1 completed strictly before T+1 09:30 -> promote commit_phase='confirmed'!
                rec = _build_dec(now, False, commit_phase="confirmed", confirmed_at=confirm_now.isoformat())
                cur_decs = [rec if x.get("signal_date") == d else x for x in fs.read_jsonl(P["decisions"])]
                _rewrite_jsonl_atomic(P["decisions"], cur_decs)

    base = rec["official"]
    official_books = rec["official_books"]
    already_gapped = any(g.get("signal_date") == d for g in fs.read_jsonl(P["gaps"])) if not test else False
    if not all(official_books.values()) and not test and not already_gapped:
        _append_jsonl_atomic(P["gaps"], {
            "signal_date": d,
            "reason": official_reason(test, late, base, fin_ok, exdiv_healthy=ex_ok),
            "official_books": official_books,
            "fin_failing": fin_bad,
            "exdiv_ok": bool(ex_ok),
            "at": now.isoformat(),
            "spec_hash": spec_hash(),
        })

    st = settle(P, cal, d)
    out = {
        "signal_date": d,
        "status": "decided",
        "subbook": k,
        "official": rec["official"],
        "official_books": rec["official_books"],
        "degraded": rec["degraded"],
        "fin_healthy": fin_ok,
        "overnight_signal_used": bool(ovn["used"]),
        "garp_shortfall": garp_shortfall,
        "coverage": _state_coverage(meta["coverage"]),
        "degraded_pillars": list(meta.get("degraded_pillars", [])),
        **st,
    }
    _write_json_atomic(P["runs"] / f"run_{d}.json", {**out, "at": now.isoformat()})
    _write_json_atomic(P["state"], {"last_signal_date": d, "updated_at": now.isoformat(), **out})
    return out


# ---------------------------------------------------------------------------
# Matched-Window Evaluation Summary & Subbook Cohort Tracker
# ---------------------------------------------------------------------------

def nw_t(x, lag: int = 5) -> float | None:
    arr = np.asarray(x, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 3:
        return None
    eff_lag = min(lag, max(1, len(arr) - 2))
    val = float(fsm.nw_t(arr, eff_lag))
    return round(val, 2) if np.isfinite(val) else None


def _ann(x: pd.Series) -> float | None:
    return round(float(x.mean()) * 244.0 * 100.0, 2) if len(x) >= MIN_SUMMARY_ANN_DAYS else None


def _cum_pct(x: pd.Series) -> float | None:
    return round(float((1.0 + x).prod() - 1.0) * 100.0, 3) if len(x) else None


def _paired_block(df: pd.DataFrame, matched_dates: pd.Index) -> dict[str, Any]:
    if len(matched_dates) == 0:
        return {}
    sub = df[df["date"].isin(set(matched_dates))].copy()
    offp = sub.pivot(index="date", columns="book", values="official_day").reindex(matched_dates).fillna(False).astype(bool)
    degp = sub.pivot(index="date", columns="book", values="degraded_day").reindex(matched_dates).fillna(False).astype(bool)
    pairs = (
        (HYBRID_BOOK, BASELINE_BOOK),
        (GARP_BOOK, BASELINE_BOOK),
        (AVOID_BOOK, BASELINE_BOOK),
        (HYBRID_BOOK, "bench_ew"),
        (GARP_BOOK, "bench_ew"),
        (AVOID_BOOK, "bench_ew"),
        (BASELINE_BOOK, "bench_ew"),
    )
    res: dict[str, Any] = {}
    for a, b in pairs:
        r_pair: dict[str, Any] = {}
        for tag in SIDES:
            piv = sub.pivot(index="date", columns="book", values=f"ret_{tag}").reindex(matched_dates)
            if a not in piv or b not in piv:
                continue
            dd = (piv[a] - piv[b]).dropna()
            om = (offp[a] & offp[b]).reindex(dd.index).fillna(False).astype(bool)
            nd = ~(degp[a] | degp[b]).reindex(dd.index).fillna(False).astype(bool)
            o = dd[om]
            r_pair[tag] = {
                "n_matched": int(len(dd)),
                "all_cum_diff_pct": round((float((1.0 + piv.loc[dd.index, a]).prod() - (1.0 + piv.loc[dd.index, b]).prod())) * 100.0, 3) if len(dd) else None,
                "all_ann_arith_pct": _ann(dd),
                "all_t": nw_t(dd.values) if len(dd) >= MIN_SUMMARY_ANN_DAYS else None,
                "official_cum_diff_pct": round((float((1.0 + piv.loc[o.index, a]).prod() - (1.0 + piv.loc[o.index, b]).prod())) * 100.0, 3) if len(o) else None,
                "official_ann_arith_pct": _ann(o),
                "official_t": nw_t(o.values) if len(o) >= MIN_SUMMARY_ANN_DAYS else None,
                "n_official": int(o.notna().sum()),
                "official_ex_degraded_ann_arith_pct": _ann(dd[om & nd]),
                "n_degraded": int((~nd).sum()),
                "ann_min_days": MIN_SUMMARY_ANN_DAYS,
            }
        res[f"{a}-{b}"] = r_pair
    return res


def _subbook_cohort_tracker(sub_df: pd.DataFrame, bench_s: pd.Series) -> dict[str, Any]:
    """Track each subbook k in 0..H-1 strictly over matched dates where subbook k is live across all 4 books + bench_ew."""
    if sub_df is None or sub_df.empty or bench_s.empty:
        return {}
    cohorts: dict[str, Any] = {}
    all_books = list(BOOKS.keys())
    for k in range(H):
        sk = sub_df[sub_df["subbook"] == k]
        if sk.empty:
            cohorts[f"subbook_{k}"] = {"live": False, "n_matched_days": 0}
            continue
        piv = sk.pivot(index="date", columns="book", values="ret_9.6bp")
        if any(b not in piv.columns for b in all_books):
            cohorts[f"subbook_{k}"] = {"live": False, "n_matched_days": 0}
            continue
        common_d = piv[all_books].dropna().index.intersection(bench_s.dropna().index).sort_values()
        if len(common_d) == 0:
            cohorts[f"subbook_{k}"] = {"live": False, "n_matched_days": 0}
            continue
        b_slice = bench_s.reindex(common_d)
        base_slice = piv.loc[common_d, BASELINE_BOOK]
        books_k: dict[str, Any] = {}
        for b in all_books:
            s = piv.loc[common_d, b]
            books_k[b] = {
                "cum_net_9.6bp_pct": _cum_pct(s),
                "cum_excess_vs_bench_pct": round((_cum_pct(s) or 0.0) - (_cum_pct(b_slice) or 0.0), 3),
                "cum_diff_vs_baseline_pct": round((_cum_pct(s) or 0.0) - (_cum_pct(base_slice) or 0.0), 3),
            }
        cohorts[f"subbook_{k}"] = {
            "live": True,
            "n_matched_days": int(len(common_d)),
            "date_range": [str(common_d[0]), str(common_d[-1])],
            "bench_cum_pct": _cum_pct(b_slice),
            "books": books_k,
        }
    return cohorts


def summary(test: bool, today: str | None = None) -> dict[str, Any]:
    P = paths(test, create=False)
    raw_decs = fs.read_jsonl(P["decisions"])
    gaps = fs.read_jsonl(P["gaps"])
    decs = _sanitize_late_decisions(raw_decs, gaps)
    live_subbooks = sorted({int(x["subbook"]) for x in decs if "subbook" in x})
    out: dict[str, Any] = {
        "spec_hash": spec_hash(),
        "decisions": len(decs),
        "official": sum(1 for x in decs if x.get("official")),
        "gaps": len(gaps),
        "degraded_decisions": sum(1 for x in decs if x.get("degraded")),
        "overnight_signal_used_decisions": sum(1 for x in decs if x.get("overnight_signal_used")),
        "garp_shortfall_decisions": sum(
            1 for x in decs if int(((x.get("garp_diag") or {}).get("garp_shortfall") or 0)) > 0
        ),
        "decided_subbooks": live_subbooks,
    }
    today = today or _now().strftime("%Y-%m-%d")
    looks = SPEC["evaluation"]["sequential_looks"]
    due = [k for k in looks if k <= today]
    if not P["daily"].exists() or not decs:
        out["settled_days_matched_5subbook"] = 0
        if not due and not test:
            out["judgement"] = "before the first look date: counts only"
        return out

    df = pd.read_parquet(P["daily"])
    req_cols = [*BOOKS.keys(), "bench_ew"]
    piv_all = df.pivot(index="date", columns="book", values="ret_9.6bp") if not df.empty else pd.DataFrame()
    if all(c in piv_all.columns for c in req_cols):
        matched_all_idx = piv_all[req_cols].dropna().sort_index().index
    else:
        matched_all_idx = pd.Index([])

    matched_post_skip = matched_all_idx[SKIP:] if len(matched_all_idx) > SKIP else pd.Index([])

    out["settled_days_matched_5subbook"] = int(len(matched_all_idx))
    out["settled_days_post_warmup"] = int(len(matched_post_skip))
    if not due and not test:
        out["judgement"] = "before the first look date: counts only"
        return out

    out["matched_window_all_5subbooks"] = {
        "date_range": [str(matched_all_idx[0]), str(matched_all_idx[-1])] if len(matched_all_idx) else None,
        "n_matched_days": int(len(matched_all_idx)),
        "paired": _paired_block(df, matched_all_idx),
    }
    out["paired"] = _paired_block(df, matched_post_skip)
    if len(matched_all_idx):
        df_m = df[df["date"].isin(set(matched_all_idx))]
        to = df_m.groupby("book")["turnover"].mean() * 244.0
        out["turnover_ann_one_way"] = {k: round(float(v), 2) for k, v in to.items() if k != "bench_ew"}
    else:
        out["turnover_ann_one_way"] = {}

    bench_s = (
        df[df["book"] == "bench_ew"].set_index("date")["ret_9.6bp"]
        if not df.empty and (df["book"] == "bench_ew").any()
        else pd.Series(dtype=float)
    )
    sub_df = pd.read_parquet(P["subbooks_daily"]) if P["subbooks_daily"].exists() else pd.DataFrame()
    out["subbook_cohorts"] = _subbook_cohort_tracker(sub_df, bench_s)
    if due:
        out["look"] = {"date": due[-1], "boundary_t": looks[due[-1]]}
    return out


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def resolve_session(today: str, which: str, cal: list[str] | None = None) -> str | None:
    return fsm.resolve_session(today, which, cal)


def _parse_ymd(val: str, flag: str) -> str:
    s = str(val).strip().replace("-", "")
    if len(s) != 8 or not s.isdigit():
        raise SystemExit(f"invalid {flag}: {val!r} (expected YYYYMMDD)")
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError as exc:
        raise SystemExit(f"invalid {flag}: {val!r}: {exc}") from exc
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write-spec", action="store_true")
    ap.add_argument("--date")
    ap.add_argument("--as-of")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--today-session", action="store_true")
    ap.add_argument("--prev-session", action="store_true")
    a = ap.parse_args(argv)
    if a.write_spec and a.test:
        raise SystemExit("--write-spec cannot be combined with --test")
    as_of = _parse_ymd(a.as_of, "--as-of") if a.as_of else None
    if a.date:
        a.date = _parse_ymd(a.date, "--date")
    if a.today_session or a.prev_session:
        ref_day = as_of or _now().strftime("%Y%m%d")
        d = resolve_session(ref_day, "today" if a.today_session else "prev")
        if d is None:
            print(json.dumps({"status": "not_a_session_today"}))
            return 0
        a.date = d
    if a.write_spec:
        existed_before = OUT.exists()
        with _challenger_lock(OUT):
            dec_path = OUT / "decisions.jsonl"
            if dec_path.exists() and dec_path.read_text(encoding="utf-8").strip():
                raise SystemExit(f"refusing --write-spec: official decisions ledger already exists ({dec_path})")
            _write_json_atomic(SPEC_PATH, {**SPEC, "spec_hash": spec_hash(), "frozen_at": _now().isoformat()})
        if not existed_before:
            # Clean up lock file & empty dir when freezing spec before first live run
            lp = OUT / ".challenger.lock"
            if lp.exists():
                try:
                    lp.unlink()
                except OSError:
                    pass
            try:
                if OUT.exists() and not any(OUT.iterdir()):
                    OUT.rmdir()
            except OSError:
                pass
        print(f"wrote {SPEC_PATH} hash {spec_hash()}")
        return 0
    if a.summary:
        today_iso = f"{as_of[:4]}-{as_of[4:6]}-{as_of[6:8]}" if as_of else None
        print(json.dumps(summary(a.test, today=today_iso), ensure_ascii=False, indent=1))
        return 0
    print(json.dumps(run(a.date, a.test), ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

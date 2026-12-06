#!/usr/bin/env python3
"""Core7P-native P1 Causal Enhancements & Empirical Backtest Engine (2026-12-06).

Implements strictly causal (zero-lookahead), zero-parameter-tuned P1 levers on top of
``core7p_native_scorer`` and ``ZeroPaidFinStoreV2`` under ``mandate_guard`` (60/00/30 only):

  * B0_profitable_top25:
      Exact v2 product rule (dedt_ttm > 0, finite core7p_native, top 25, hold <= 75,
      SW1 <= 4, T+1 open D4 execution).
  * L1_avoid_q05_gate (and optional L1b_avoid_q05_exit_q02):
      Causal overnight_v1 tail-risk gate reading overnight_v1/signals/<D>.json ONLY when
      signal_date == D, official is True, and not test (written ~14:47 CST on D, 9h before
      evening shadow). Blocks new BUY entries in avoid.q05 (replacing with next highest-ranked
      eligible stock under SW1 <= 4). Optional exit_q02 variant exits held names in avoid.q02.
      Also provides a strictly causal daily-bar tail-risk proxy (daily_tail_q05: bottom 5%
      direction-aligned cross-sectional composite of -clv_d and abn_turn_d on day D) ONLY for
      separate historical proxy evaluation prior to 2026-11-16 (never conflated with live 5m).
  * L2_open_gap_cap_3pct:
      Pre-fixed T+1 open execution discipline (MAX_BUY_GAP = 0.03): on execution day D+1, if a
      planned new BUY (not already held) opens with open / pre_close - 1 > 0.03 (or limit-up),
      skip chasing that gap-up open and keep its 1/N sleeve in cash until the next rebalance.
  * L3_garp_quality_gate:
      Upgrades bare dedt_ttm > 0 to strictly causal PIT GARP quality:
      dedt_ttm > 0 AND ((dedt_yoy > 0.0) | (roe_dedt >= 0.08)) AND (~ocf_applicable | (ocf_ttm > 0.0)),
      ranked by core7p_native, top 25, hold <= 75 within GARP set, SW1 <= 4; if < 25 slots can
      be filled from GARP, fills remaining slots from dedt_ttm > 0 under SW1 <= 4 and records
      garp_shortfall.
  * C_garp_avoid_open3pct:
      Combined L3 + L1 (when causal overnight_v1 signal exists) + L2 (MAX_BUY_GAP = 0.03).

Read-only with respect to all production/v1/v2/overnight ledgers.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.dont_write_bytecode = True

import aegis_scorer as ag  # noqa: E402  (frozen, read-only pure helpers)
import core7p_native_scorer as cn  # noqa: E402  (frozen, read-only)
import forward_shadow as fs  # noqa: E402  (frozen, read-only)
import forward_shadow_multi as fsm  # noqa: E402  (frozen, read-only)
import mandate_guard as mg  # noqa: E402  (frozen, read-only)
from zero_paid_fin_v2 import (  # noqa: E402  (frozen, read-only)
    REAL_DEDT_SOURCES,
    ZeroPaidFinStoreV2,
    _eff_ann_two,
    _map_avail_date,
    _num as _zp_num,
)

TZ = fs.TZ
SIZE = 25
HOLD_RANK = 75
CAP = 4
TOPK_KEEP = 400
H = 5
MAX_BUY_GAP = 0.03
GARP_ROE_MIN = 0.08
DAILY_TAIL_QUANTILE = 0.05
DAILY_TAIL_EXIT_QUANTILE = 0.02
NONFIN_EXCLUDED_SW1 = ("银行", "非银金融")
SIDES: dict[str, float] = {"9.6bp": 0.00096, "15.1bp": 0.00151, "20bp": 0.0020}

P1_STRATEGY_SPECS: dict[str, dict[str, Any]] = {
    "B0_profitable_top25": {
        "mode": "profit",
        "avoid_source": "none",
        "exit_q02": False,
        "max_buy_gap": None,
        "description": "Exact v2 product rule: dedt_ttm > 0, top 25, hold <= 75, SW1 <= 4, T+1 open D4",
    },
    "L1_avoid_q05_gate": {
        "mode": "profit",
        "avoid_source": "overnight_v1",
        "exit_q02": False,
        "max_buy_gap": None,
        "description": "Lever 1: causal overnight_v1 avoid.q05 new-BUY gate (replace next eligible under SW1 <= 4)",
    },
    "L1b_avoid_q05_exit_q02": {
        "mode": "profit",
        "avoid_source": "overnight_v1",
        "exit_q02": True,
        "max_buy_gap": None,
        "description": "Lever 1 optional variant: avoid.q05 new-BUY gate + exit held names in avoid.q02",
    },
    "L1_daily_tail_proxy_q05": {
        "mode": "profit",
        "avoid_source": "daily_proxy",
        "exit_q02": False,
        "max_buy_gap": None,
        "description": "Lever 1 historical daily-bar proxy: bottom 5% composite of -clv_d and -abn_turn_d on day D",
    },
    "L2_open_gap_cap_3pct": {
        "mode": "profit",
        "avoid_source": "none",
        "exit_q02": False,
        "max_buy_gap": MAX_BUY_GAP,
        "description": "Lever 2: skip new BUY if T+1 open gap > +3.0%, keeping 1/N sleeve in cash until next rebalance",
    },
    "L3_garp_quality_gate": {
        "mode": "garp",
        "avoid_source": "none",
        "exit_q02": False,
        "max_buy_gap": None,
        "description": "Lever 3: PIT GARP gate (dedt_ttm>0 & (dedt_yoy>0 | roe_dedt>=8%) & (~ocf_app | ocf_ttm>0)), SW1<=4",
    },
    "C_garp_avoid_open3pct": {
        "mode": "garp",
        "avoid_source": "overnight_v1",
        "exit_q02": False,
        "max_buy_gap": MAX_BUY_GAP,
        "description": "Combined P1 challenger: L3 GARP quality + L1 causal overnight_v1 avoid.q05 + L2 +3% open-gap cap",
    },
}


# ---------------------------------------------------------------------------
# Strict Mandate & Ranking Core
# ---------------------------------------------------------------------------

def filter_strict_mandate_df(df: pd.DataFrame) -> pd.DataFrame:
    """Filter DataFrame to strict 60/00/30 mandate codes and assert uniqueness + zero leakage."""
    if df.empty:
        return df.copy()
    out = df.copy()
    out["ts_code"] = out["ts_code"].astype(str)
    mask = mg.is_allowed_mandate_board(out["ts_code"])
    out = out.loc[mask].reset_index(drop=True)
    mg.assert_strict_mandate(out["ts_code"])
    if not out["ts_code"].is_unique:
        raise ValueError("Duplicate ts_code detected after strict mandate filter")
    return out


def _clean_ind_series(df: pd.DataFrame) -> pd.Series:
    if "ind_sw1_name" not in df.columns:
        return pd.Series("UNKNOWN", index=df.index, dtype=object)
    s = df["ind_sw1_name"].fillna("UNKNOWN").astype(str).str.strip()
    return s.where((s != "") & (s != "nan") & (s != "None"), "UNKNOWN")


def _clean_ocf_applicable(df: pd.DataFrame, ind_s: pd.Series) -> np.ndarray:
    nonfin = ~ind_s.isin(NONFIN_EXCLUDED_SW1)
    if "ocf_applicable" not in df.columns:
        return nonfin.to_numpy(dtype=bool)
    raw = df["ocf_applicable"]
    return np.where(pd.isna(raw), nonfin, raw.astype(bool)).astype(bool)


def profit_mask(df: pd.DataFrame, col: str = "core7p_native") -> np.ndarray:
    """Boolean mask for Baseline B0 constrained set: strict mandate, finite score, finite dedt_ttm > 0."""
    board = mg.is_allowed_mandate_board(df["ts_code"].astype(str))
    sc = pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=np.float64)
    dd = pd.to_numeric(df["dedt_ttm"], errors="coerce").to_numpy(dtype=np.float64)
    return board & np.isfinite(sc) & np.isfinite(dd) & (dd > 0.0)


def garp_mask(df: pd.DataFrame, col: str = "core7p_native", roe_min: float = GARP_ROE_MIN) -> np.ndarray:
    """Boolean mask for Lever 3 PIT GARP quality gate:
    dedt_ttm > 0 AND ((dedt_yoy > 0.0) | (roe_dedt >= 0.08)) AND (~ocf_applicable | (ocf_ttm > 0.0))."""
    p_ok = profit_mask(df, col=col)
    dyoy = (
        pd.to_numeric(df["dedt_yoy"], errors="coerce").to_numpy(dtype=np.float64)
        if "dedt_yoy" in df.columns
        else np.full(len(df), np.nan)
    )
    roe = (
        pd.to_numeric(df["roe_dedt"], errors="coerce").to_numpy(dtype=np.float64)
        if "roe_dedt" in df.columns
        else np.full(len(df), np.nan)
    )
    ocf = (
        pd.to_numeric(df["ocf_ttm"], errors="coerce").to_numpy(dtype=np.float64)
        if "ocf_ttm" in df.columns
        else np.full(len(df), np.nan)
    )
    ind_s = _clean_ind_series(df)
    ocf_app = _clean_ocf_applicable(df, ind_s)
    growth_or_roe = (np.isfinite(dyoy) & (dyoy > 0.0)) | (np.isfinite(roe) & (roe >= roe_min))
    ocf_ok = (~ocf_app) | (np.isfinite(ocf) & (ocf > 0.0))
    return p_ok & growth_or_roe & ocf_ok


def _rank_codes_desc(df: pd.DataFrame, mask: np.ndarray, col: str = "core7p_native") -> list[str]:
    sub = df.loc[mask, ["ts_code", col]].copy()
    if sub.empty:
        return []
    sub["ts_code"] = sub["ts_code"].astype(str)
    sub[col] = pd.to_numeric(sub[col], errors="coerce").astype(float)
    s = sub.set_index("ts_code")[col]
    return s.sort_index().sort_values(ascending=False, kind="mergesort").index.tolist()


def profit_order(df: pd.DataFrame, col: str = "core7p_native") -> list[str]:
    """Exact v2 profit_order: strict mandate, finite dedt_ttm > 0 & finite score, sorted by (-score, ts_code)."""
    df_clean = filter_strict_mandate_df(df)
    return _rank_codes_desc(df_clean, profit_mask(df_clean, col=col), col=col)


def garp_order_with_fallback(
    df: pd.DataFrame,
    col: str = "core7p_native",
    size: int = SIZE,
    hold_rank: int = HOLD_RANK,
    roe_min: float = GARP_ROE_MIN,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Return (entry_order, hold_order, diag) for Lever 3 GARP quality gate.

    * Primary pool = strict GARP set ranked by (-core7p_native, ts_code).
    * Hold zone = top ``hold_rank`` (75) strictly within the GARP set.
    * Fallback pool = remaining dedt_ttm > 0 stocks ranked by (-core7p_native, ts_code), placed
      strictly AFTER all GARP names so fallback names are used ONLY when GARP names cannot fill
      ``size`` slots under SW1 <= 4.
    """
    df_clean = filter_strict_mandate_df(df)
    p_m = profit_mask(df_clean, col=col)
    g_m = garp_mask(df_clean, col=col, roe_min=roe_min)
    garp_ranked = _rank_codes_desc(df_clean, g_m, col=col)
    fallback_ranked = _rank_codes_desc(df_clean, p_m & (~g_m), col=col)
    entry_order = garp_ranked + fallback_ranked
    hold_order = garp_ranked[:hold_rank]
    diag = {
        "n_profit_eligible": int(p_m.sum()),
        "n_garp_eligible": int(len(garp_ranked)),
        "raw_garp_shortfall": int(max(0, size - len(garp_ranked))),
        "garp_set": set(garp_ranked),
    }
    return entry_order, hold_order, diag


# ---------------------------------------------------------------------------
# Lever 1: Causal overnight_v1 Gate & Historical Daily Tail-Risk Proxy
# ---------------------------------------------------------------------------

def load_overnight_avoid_signal(
    signal_date: str,
    signals_dir: Path | None = None,
    entry_deadline: datetime | None = None,
) -> dict[str, Any]:
    """Load causal overnight_v1 tail-risk avoid lists for ``signal_date``.

    Fail-closed to ``used=False`` (empty avoid sets) unless:
      1. ``<signals_dir>/<D>.json`` exists and is a valid JSON object,
      2. ``sig['signal_date'] == D``,
      3. ``sig['official'] is True``,
      4. ``not sig['test']`` (specifically ``sig.get('test') is False`` or falsy non-test),
      5. if ``entry_deadline`` and ``written_at`` are present, ``written_at < entry_deadline``.
    """
    d = str(signal_date).replace("-", "").strip()
    sdir = Path(signals_dir) if signals_dir is not None else (ROOT / "data/forward_shadow/overnight_v1/signals")
    base_empty = {
        "used": False,
        "reason": "missing",
        "signal_date": d,
        "written_at": None,
        "q05": set(),
        "q02": set(),
        "n_q05": 0,
        "n_q02": 0,
    }
    fp = sdir / f"{d}.json"
    if not fp.exists():
        return base_empty
    try:
        sig = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {**base_empty, "reason": "unreadable_json"}
    if not isinstance(sig, dict):
        return {**base_empty, "reason": "invalid_json_type"}
    if str(sig.get("signal_date") or "") != d:
        return {**base_empty, "reason": "signal_date_mismatch"}
    if bool(sig.get("test", False)):
        return {**base_empty, "reason": "test_signal"}
    if sig.get("official") is not True:
        return {**base_empty, "reason": "non_official"}
    written_at = sig.get("written_at")
    if entry_deadline is not None:
        if not isinstance(written_at, str) or not written_at.strip():
            return {**base_empty, "reason": "missing_written_at"}
        try:
            w_dt = datetime.fromisoformat(written_at)
            if w_dt.tzinfo is None:
                w_dt = w_dt.replace(tzinfo=TZ)
            if w_dt >= entry_deadline:
                return {**base_empty, "reason": "written_after_deadline", "written_at": written_at}
        except ValueError:
            return {**base_empty, "reason": "invalid_written_at", "written_at": written_at}
    avoid = sig.get("avoid")
    if not isinstance(avoid, dict):
        return {**base_empty, "reason": "missing_avoid_dict", "written_at": written_at}
    raw_q05 = avoid.get("q05")
    raw_q02 = avoid.get("q02")
    if not isinstance(raw_q05, list) or not isinstance(raw_q02, list):
        return {**base_empty, "reason": "invalid_avoid_lists", "written_at": written_at}
    code_pat = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
    if any(not isinstance(c, str) or not code_pat.fullmatch(c) for c in raw_q05) or any(
        not isinstance(c, str) or not code_pat.fullmatch(c) for c in raw_q02
    ):
        return {**base_empty, "reason": "corrupt_avoid_element", "written_at": written_at}
    q05 = {c for c in raw_q05 if mg.is_allowed_mandate_code(c)}
    q02 = {c for c in raw_q02 if mg.is_allowed_mandate_code(c)}
    return {
        "used": True,
        "reason": "ok",
        "signal_date": d,
        "written_at": written_at,
        "q05": q05,
        "q02": q02,
        "n_q05": len(q05),
        "n_q02": len(q02),
    }


def compute_daily_tail_proxy(
    px_hist: pd.DataFrame,
    signal_date: str,
    universe_codes: Iterable[str] | None = None,
    q05_cut: float = DAILY_TAIL_QUANTILE,
    q02_cut: float = DAILY_TAIL_EXIT_QUANTILE,
) -> dict[str, Any]:
    """Strictly causal daily-bar tail-risk proxy on ``signal_date`` (zero lookahead).

    Filters ``px_hist`` to ``trade_date <= signal_date`` unconditionally before any rolling or
    cross-sectional operation. On day ``D``:
      * ``clv_d = (close - low) / (high - low)`` when ``high > low`` (flat limit-down -> 0.0,
        flat limit-up -> 1.0, flat unchanged -> 0.5), ``neg_clv_d = -clv_d``.
      * ``abn_turn_d = amount_D / median(amount_{D-20..D-1})`` (falls back to ``vol`` if
        ``amount`` is absent), requiring >= 10 lagged sessions.
      * Direction-aligned expected-overnight composite:
        ``comp = 0.5 * pct_rank(neg_clv_d) + 0.5 * pct_rank(-abn_turn_d)``.
        Bottom 5% (``pct_rank(comp) <= 0.05``) flags intraday blow-off + abnormal-turnover surge
        stocks with worst expected T+1 overnight return (empirically 25.1% overlap with G1 q05).
    """
    d = str(signal_date).replace("-", "").strip()
    empty = {"signal_date": d, "proxy": "daily_tail_q05", "q05": set(), "q02": set(), "n_scored": 0, "n_q05": 0, "n_q02": 0}
    if px_hist is None or px_hist.empty:
        return empty
    req = {"ts_code", "trade_date", "high", "low", "close", "pre_close", "vol"}
    if not req.issubset(px_hist.columns):
        return empty

    df = px_hist.copy()
    df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "", regex=False)
    # Hard causal truncation: drop any row strictly after signal_date
    df = df[df["trade_date"] <= d]
    if df.empty or not (df["trade_date"] == d).any():
        return empty
    df["ts_code"] = df["ts_code"].astype(str)
    df = df[mg.is_allowed_mandate_board(df["ts_code"])]
    if df.empty:
        return empty

    amt_col = "amount" if "amount" in df.columns else "vol"
    df = df.sort_values(["ts_code", "trade_date"], kind="mergesort").drop_duplicates(["ts_code", "trade_date"], keep="last")
    df["_amt"] = pd.to_numeric(df[amt_col], errors="coerce")
    df["_vol"] = pd.to_numeric(df["vol"], errors="coerce")
    df["_trd_amt"] = np.where(df["_vol"] > 0, df["_amt"], np.nan)
    df["_med20_lag1"] = (
        df.groupby("ts_code", sort=False)["_trd_amt"]
        .transform(lambda s: s.shift(1).rolling(20, min_periods=10).median())
    )

    day = df[df["trade_date"] == d].copy()
    if universe_codes is not None:
        allow_u = {str(c) for c in universe_codes if mg.is_allowed_mandate_code(str(c))}
        day = day[day["ts_code"].isin(allow_u)].copy()
    if day.empty:
        return empty

    hi = pd.to_numeric(day["high"], errors="coerce").to_numpy(dtype=np.float64)
    lo = pd.to_numeric(day["low"], errors="coerce").to_numpy(dtype=np.float64)
    cl = pd.to_numeric(day["close"], errors="coerce").to_numpy(dtype=np.float64)
    pc = pd.to_numeric(day["pre_close"], errors="coerce").to_numpy(dtype=np.float64)
    vl = day["_vol"].to_numpy(dtype=np.float64)
    am = day["_trd_amt"].to_numpy(dtype=np.float64)
    m20 = day["_med20_lag1"].to_numpy(dtype=np.float64)

    ok_trd = np.isfinite(vl) & (vl > 0) & np.isfinite(cl) & (cl > 0) & np.isfinite(hi) & np.isfinite(lo) & (hi >= lo)
    rng = hi - lo
    with np.errstate(divide="ignore", invalid="ignore"):
        flat_clv = np.where(cl < pc, 0.0, np.where(cl > pc, 1.0, 0.5))
        clv = np.where(ok_trd, np.where(rng > 1e-12, (cl - lo) / rng, flat_clv), np.nan)
        neg_clv = -clv
        abn_turn = np.where(ok_trd & np.isfinite(am) & (am > 0) & np.isfinite(m20) & (m20 > 0), am / m20, np.nan)

    s_nclv = pd.Series(neg_clv, index=day["ts_code"])
    s_nabn = pd.Series(-abn_turn, index=day["ts_code"])
    valid = s_nclv.notna() & s_nabn.notna()
    if int(valid.sum()) < 20:
        return empty
    comp = 0.5 * s_nclv[valid].rank(pct=True) + 0.5 * s_nabn[valid].rank(pct=True)
    pr = comp.rank(pct=True)
    q05 = set(pr.index[pr <= q05_cut + 1e-12])
    q02 = set(pr.index[pr <= q02_cut + 1e-12])
    return {
        "signal_date": d,
        "proxy": "daily_tail_q05",
        "q05": q05,
        "q02": q02,
        "n_scored": int(len(comp)),
        "n_q05": len(q05),
        "n_q02": len(q02),
    }


# ---------------------------------------------------------------------------
# Book Lists, Display Target & D4 + Open-Gap-Cap Paper Replay
# ---------------------------------------------------------------------------

def select_constrained_target(
    entry_order: list[str],
    industry: dict[str, str],
    prev: set[str] | list[str] | None = None,
    *,
    hold_order: list[str] | None = None,
    size: int = SIZE,
    hold_rank: int = HOLD_RANK,
    cap: int = CAP,
) -> list[str]:
    """Model display target: keep previous names in ``hold_order`` (default ``entry_order[:hold_rank]``)
    under SW1 ``cap``, then fill from ``entry_order`` under SW1 ``cap``."""
    prev_set = set(prev or ())
    h_ord = list(hold_order) if hold_order is not None else list(entry_order[:hold_rank])
    cnt: dict[str, int] = {}
    new: list[str] = []
    chosen: set[str] = set()
    for c in h_ord:
        if c not in prev_set:
            continue
        if len(new) >= size:
            break
        g = industry.get(c, "UNKNOWN")
        if cnt.get(g, 0) >= cap:
            continue
        new.append(c)
        chosen.add(c)
        cnt[g] = cnt.get(g, 0) + 1
    for c in entry_order:
        if len(new) >= size:
            break
        g = industry.get(c, "UNKNOWN")
        if c in chosen or cnt.get(g, 0) >= cap:
            continue
        new.append(c)
        chosen.add(c)
        cnt[g] = cnt.get(g, 0) + 1
    rank_map = {c: i for i, c in enumerate(entry_order)}
    for extra_i, c in enumerate(h_ord):
        rank_map.setdefault(c, len(entry_order) + extra_i)
    return sorted(new, key=lambda c: rank_map.get(c, 10**9))


def build_p1_book_list(
    df: pd.DataFrame,
    *,
    mode: str = "profit",
    avoid_q05: set[str] | None = None,
    avoid_q02: set[str] | None = None,
    exit_q02: bool = False,
    max_buy_gap: float | None = None,
    size: int = SIZE,
    hold_rank: int = HOLD_RANK,
    cap: int = CAP,
    topk_keep: int = TOPK_KEEP,
) -> dict[str, Any]:
    """Build deterministic decision book payload for a signal night D."""
    df_clean = filter_strict_mandate_df(df)
    ind_s = pd.Series(_clean_ind_series(df_clean).to_numpy(), index=df_clean["ts_code"].astype(str))
    q05 = set(avoid_q05 or ())
    q02 = set(avoid_q02 or ())

    if mode == "profit":
        raw_entry = profit_order(df_clean)
        raw_hold = raw_entry[:hold_rank]
        garp_diag = None
    elif mode == "garp":
        raw_entry, raw_hold, garp_diag = garp_order_with_fallback(df_clean, size=size, hold_rank=hold_rank)
    else:
        raise ValueError(f"Unknown book mode: {mode!r}")

    blocked_top50 = sorted(c for c in raw_entry[: max(size * 2, 50)] if c in q05)
    entry = [c for c in raw_entry if c not in q05][:topk_keep]
    hold_order = [c for c in raw_hold if c not in q02] if exit_q02 else list(raw_hold)
    hold = sorted(hold_order)
    ind_dict = {c: str(ind_s.get(c, "UNKNOWN")) for c in sorted(set(entry) | set(hold))}

    out: dict[str, Any] = {
        "entry": entry,
        "hold": hold,
        "hold_order": hold_order,
        "size": int(size),
        "industry": ind_dict,
        "n_avoid_q05_blocked_top50": len(blocked_top50),
    }
    if max_buy_gap is not None:
        out["max_buy_gap"] = float(max_buy_gap)
    if garp_diag is not None:
        fresh_target = select_constrained_target(entry, ind_dict, set(), hold_order=hold_order, size=size, hold_rank=hold_rank, cap=cap)
        garp_set = garp_diag["garp_set"]
        n_from_garp = sum(1 for c in fresh_target if c in garp_set)
        out["n_garp_eligible"] = int(garp_diag["n_garp_eligible"])
        out["raw_garp_shortfall"] = int(garp_diag["raw_garp_shortfall"])
        out["garp_shortfall"] = int(max(0, size - n_from_garp))
    return out


def solve_eq_net(
    avail: float,
    flex_w: list[float],
    sell_exited: float,
    side: float,
    extra_cash_slots: int = 0,
) -> float:
    """Solve (len(flex_w) + extra_cash_slots) * eq + side * (sell_exited + sum(|eq - w_c|)) = avail.

    When ``extra_cash_slots == 0``, matches ``forward_shadow_v2._solve_eq_net`` identically.
    When ``extra_cash_slots > 0`` (e.g. skipped >+3% open-gap new BUYs), leaves ``extra_cash_slots * eq``
    in cash so each skipped buy retains its exact 1/N cash sleeve until the next rebalance.
    """
    n_flex = len(flex_w)
    n_slots = n_flex + max(0, int(extra_cash_slots))
    if n_flex == 0 or n_slots <= 0 or avail <= 0.0:
        return 0.0
    eq = avail / n_slots
    if side <= 0.0:
        return eq
    for _ in range(12):
        amt = sell_exited + sum(abs(eq - wc) for wc in flex_w)
        nxt = max(0.0, (avail - side * amt) / n_slots)
        if abs(nxt - eq) <= 1e-15:
            return nxt
        eq = nxt
    return eq


def select_exec_targets(
    L: dict[str, Any],
    held_keep: set[str],
    q: dict[str, tuple],
    *,
    pre_blocked: set[str] | None = None,
    cap: int = CAP,
    require_can_buy: bool = True,
) -> list[str]:
    """Select rebalance execution target list under SW1 cap ``cap`` and D4 unsellable accounting.

    When ``require_can_buy=True``, matches ``forward_shadow_v2._targets`` identically.
    When ``require_can_buy=False`` (used prior to Lever 2 open-gap check), selects planned names
    that are traded on execution day ``d`` (``c in q``) without peeking at open-auction gap/limit-up,
    so any planned new BUY opening > +3% (including limit-up) keeps its 1/N sleeve in cash.
    """
    pre = set(pre_blocked or ()) - set(held_keep)
    ind = L["industry"]
    entry_list = list(L["entry"])
    rank_source = list(L.get("hold_order") or entry_list)
    rank_set = set(rank_source)
    entry_only = [c for c in entry_list if c in held_keep and c not in rank_set]
    ranked_kept = (
        [c for c in rank_source if c in held_keep]
        + entry_only
        + [c for c in sorted(held_keep) if c not in rank_set and c not in set(entry_only)]
    )
    unsellable_kept = [c for c in ranked_kept if not (c in q and q[c][4])]
    sellable_kept = [c for c in ranked_kept if c in q and q[c][4]]
    new: list[str] = []
    cnt: dict[str, int] = {}
    chosen: set[str] = set()
    for c in sorted(pre):
        g = ind.get(c, "UNKNOWN")
        cnt[g] = cnt.get(g, 0) + 1
    cap_slots = max(int(L["size"]) - len(pre), 0)
    for c in unsellable_kept:
        g = ind.get(c, "UNKNOWN")
        new.append(c)
        chosen.add(c)
        cnt[g] = cnt.get(g, 0) + 1
    for c in sellable_kept:
        if len(new) >= cap_slots:
            break
        g = ind.get(c, "UNKNOWN")
        if cnt.get(g, 0) >= cap:
            continue
        new.append(c)
        chosen.add(c)
        cnt[g] = cnt.get(g, 0) + 1
    for c in entry_list:
        if len(new) >= cap_slots:
            break
        g = ind.get(c, "UNKNOWN")
        if c in chosen or c in pre or cnt.get(g, 0) >= cap:
            continue
        if require_can_buy:
            if not (c in q and q[c][3]):
                continue
        else:
            if c not in q:
                continue
        new.append(c)
        chosen.add(c)
        cnt[g] = cnt.get(g, 0) + 1
    return new


def replay_books(
    decisions: list[dict[str, Any]],
    cal: list[str],
    upto: str,
    books_cfg: dict[str, dict[str, Any]],
    *,
    sides: dict[str, float] = SIDES,
    h: int = H,
    cap: int = CAP,
    quotes_override: dict[str, dict[str, tuple]] | None = None,
    return_details: bool = False,
) -> pd.DataFrame | tuple[pd.DataFrame, dict[str, Any]]:
    """Deterministic paper replay of staggered ``h``-subbook books + ``bench_ew``.

    * Enforces empty-quote guard (``not q`` skips ``bench_ew`` and marks due/decided subbooks non-official).
    * When a book has ``max_buy_gap=None``, matches ``forward_shadow_v2.replay`` to machine precision.
    * When a book has ``max_buy_gap=0.03``, skips new BUYs (not already held in ``w``) whose T+1 open
      has ``open / pre_close - 1 > 0.03`` or limit-up, keeping each skipped 1/N sleeve in cash until
      that subbook's next rebalance.
    """
    empty_det = {
        "subbook_daily": pd.DataFrame(),
        "completed_roundtrips": {},
        "active_stock_legs": {},
        "unclosed_lots": {},
    }
    if not decisions:
        return (pd.DataFrame(), empty_det) if return_details else pd.DataFrame()
    anchor = decisions[0]["anchor"]
    sess = [d for d in cal if anchor <= d <= upto]
    if len(sess) < 2:
        return (pd.DataFrame(), empty_det) if return_details else pd.DataFrame()
    ix = {d: i for i, d in enumerate(sess)}
    Q = quotes_override if quotes_override is not None else {d: fsm.day_quotes(d, fsm._st(d)) for d in sess[1:]}
    uni = {dec["signal_date"]: dec.get("universe", []) for dec in decisions}
    by_exec: dict[int, dict[int, dict]] = {}
    for dec in decisions:
        i = ix.get(dec["signal_date"])
        if i is not None and i + 1 < len(sess):
            by_exec.setdefault(i + 1, {})[int(dec["subbook"])] = dec

    rows: list[dict[str, Any]] = []
    bench_by_day: dict[str, float] = {}
    bench_po_by_day: dict[str, float] = {}
    bench_oc_by_day: dict[str, float] = {}
    last_u: list[str] = []
    for i in range(1, len(sess)):
        d, prev = sess[i], sess[i - 1]
        u = uni.get(prev) or last_u
        if uni.get(prev):
            last_u = uni[prev]
        q = Q.get(d) or {}
        if u and q:
            r = float(np.mean([q[c][2] if c in q else 0.0 for c in u]))
            bench_by_day[d] = r
            bench_po_by_day[d] = float(np.mean([q[c][0] if c in q else 0.0 for c in u]))
            bench_oc_by_day[d] = float(np.mean([q[c][1] if c in q else 0.0 for c in u]))
            rows.append({
                "book": "bench_ew",
                "date": d,
                **{f"ret_{t}": r for t in sides},
                "turnover": 0.0,
                "n_hold": float(len(u)),
                "official_day": prev in uni,
                "degraded_day": False,
            })

    subbook_acc: dict[tuple[str, int, str], dict[str, Any]] = {}
    primary_tag = next(iter(sides))
    completed_roundtrips: dict[str, list[dict[str, Any]]] = {b: [] for b in books_cfg}
    active_stock_legs: dict[str, list[dict[str, Any]]] = {b: [] for b in books_cfg}
    unclosed_lots_out: dict[str, int] = {b: 0 for b in books_cfg}

    for book, bspec in books_cfg.items():
        acc: dict[str, dict[str, Any]] = {}
        book_gap_cap = bspec.get("max_buy_gap")
        for tag, side in sides.items():
            sub = {
                k: {
                    "w": {},
                    "cash": 1.0,
                    "pend": set(),
                    "official": False,
                    "degraded": False,
                    "live": False,
                    "open_lots": {},
                }
                for k in range(h)
            }
            ind_known: dict[str, str] = {}
            for i in range(1, len(sess)):
                d = sess[i]
                q = Q.get(d) or {}
                todays = by_exec.get(i, {})
                for dec_i in todays.values():
                    L_i = (dec_i.get("books") or {}).get(book) or {}
                    if "industry" in L_i:
                        ind_known.update(L_i["industry"] or {})
                due_k = (i - 1) % h
                if not q:
                    for k, sb in sub.items():
                        if k == due_k or k in todays:
                            sb["official"] = False
                    continue

                rets, to, nh, offi, degr = [], 0.0, 0.0, True, False
                cash_sh_sum, skip_gap_sum = 0.0, 0
                b_po_d = bench_po_by_day.get(d, 0.0)
                b_oc_d = bench_oc_by_day.get(d, 0.0)
                b_cc_d = bench_by_day.get(d, 0.0)

                for k, sb in sub.items():
                    V0 = sum(sb["w"].values()) + sb["cash"]
                    dec = todays.get(k)
                    n_skipped_today = 0
                    if dec is not None and book in (dec.get("books") or {}):
                        L = dec["books"][book]
                        if "industry" in L:
                            L = {**L, "industry": {**ind_known, **L["industry"]}}
                        hold = set(L["hold"])
                        prev_held_codes = set(sb["w"].keys())
                        w = fsm._grow(sb["w"], q, 0)
                        V = sum(w.values()) + sb["cash"]
                        held_keep = {c for c in w if c in hold and c not in sb["pend"]}
                        pre_blocked = {c for c in w if c not in held_keep and not (c in q and q[c][4])}

                        eff_gap_cap = L.get("max_buy_gap", book_gap_cap)
                        if eff_gap_cap is None:
                            planned = select_exec_targets(L, held_keep, q, pre_blocked=pre_blocked, cap=cap, require_can_buy=True)
                            newset = {c for c in planned if (c in w) or (c in q and q[c][3])}
                            extra_cash_slots = 0
                        else:
                            planned = select_exec_targets(L, held_keep, q, pre_blocked=pre_blocked, cap=cap, require_can_buy=False)
                            skipped_buys = {
                                c for c in planned
                                if (c not in w) and ((not (c in q and q[c][3])) or (float(q[c][0]) > float(eff_gap_cap)))
                            }
                            newset = {c for c in planned if c not in skipped_buys and ((c in w) or (c in q and q[c][3]))}
                            extra_cash_slots = len(skipped_buys)
                            n_skipped_today = extra_cash_slots

                        blocked = {c for c in w if c not in newset and not (c in q and q[c][4])}
                        frozen = {c: w[c] for c in blocked}
                        flex_set = set(newset)
                        while flex_set:
                            avail = V - sum(frozen.values())
                            sell_exited = sum(w[c] for c in set(w) - set(frozen) - flex_set)
                            eq_net = solve_eq_net(
                                avail,
                                [w.get(c, 0.0) for c in flex_set],
                                sell_exited,
                                side,
                                extra_cash_slots=extra_cash_slots,
                            )
                            newly_frozen = {}
                            for c in flex_set:
                                if c not in w:
                                    continue
                                wc = w[c]
                                if c not in q:
                                    newly_frozen[c] = wc
                                elif eq_net > wc + 1e-12 and not q[c][3]:
                                    newly_frozen[c] = wc
                                elif eq_net < wc - 1e-12 and not q[c][4]:
                                    newly_frozen[c] = wc
                            if not newly_frozen:
                                break
                            frozen.update(newly_frozen)
                            flex_set -= set(newly_frozen)

                        avail = V - sum(frozen.values())
                        sell_exited = sum(w[c] for c in set(w) - set(frozen) - flex_set)
                        tgt = dict(frozen)
                        if flex_set:
                            eq_net = solve_eq_net(
                                avail,
                                [w.get(c, 0.0) for c in flex_set],
                                sell_exited,
                                side,
                                extra_cash_slots=extra_cash_slots,
                            )
                            for c in flex_set:
                                tgt[c] = eq_net
                        amt = sum(abs(tgt.get(c, 0.0) - w.get(c, 0.0)) for c in set(tgt) | set(w))
                        cost = side * amt
                        sb["cash"] = max(0.0, avail - sum(tgt.get(c, 0.0) for c in flex_set) - cost)
                        sb["w"] = {c: v for c, v in fsm._grow(tgt, q, 1).items() if v > 0}
                        sb["pend"] = blocked & set(sb["w"])
                        sb["official"] = bool((dec.get("official_books") or {}).get(book, False))
                        sb["degraded"] = bool(dec.get("degraded", False))
                        sb["live"] = True
                        to += (amt / 2.0) / V if V > 0 else 0.0

                        if return_details and tag == primary_tag:
                            now_held = set(sb["w"].keys())
                            for c_old in sorted(prev_held_codes - now_held):
                                lot = sb["open_lots"].pop(c_old, None)
                                r_po = float(q[c_old][0]) if c_old in q else 0.0
                                if lot is not None:
                                    s_ret = lot["s_cum"] * (1.0 + r_po) - 1.0
                                    b_ret = lot["b_cum"] * (1.0 + b_po_d) - 1.0
                                    completed_roundtrips[book].append({
                                        "entry_date": lot["entry_date"],
                                        "exit_date": d,
                                        "subbook": k,
                                        "ts_code": c_old,
                                        "stock_ret": float(s_ret),
                                        "bench_ret": float(b_ret),
                                        "delayed_unfreeze": False,
                                    })
                                    active_stock_legs[book].append({
                                        "date": d,
                                        "subbook": k,
                                        "ts_code": c_old,
                                        "leg": "exit_po",
                                        "stock_ret": r_po,
                                        "bench_ret": b_po_d,
                                    })
                            for c_keep in sorted(prev_held_codes & now_held):
                                lot = sb["open_lots"].get(c_keep)
                                r_cc = float(q[c_keep][2]) if c_keep in q else 0.0
                                if lot is not None:
                                    lot["s_cum"] *= 1.0 + r_cc
                                    lot["b_cum"] *= 1.0 + b_cc_d
                                active_stock_legs[book].append({
                                    "date": d,
                                    "subbook": k,
                                    "ts_code": c_keep,
                                    "leg": "hold_cc",
                                    "stock_ret": r_cc,
                                    "bench_ret": b_cc_d,
                                })
                            for c_new in sorted(now_held - prev_held_codes):
                                r_oc = float(q[c_new][1]) if c_new in q else 0.0
                                sb["open_lots"][c_new] = {
                                    "entry_date": d,
                                    "s_cum": 1.0 + r_oc,
                                    "b_cum": 1.0 + b_oc_d,
                                }
                                active_stock_legs[book].append({
                                    "date": d,
                                    "subbook": k,
                                    "ts_code": c_new,
                                    "leg": "entry_oc",
                                    "stock_ret": r_oc,
                                    "bench_ret": b_oc_d,
                                })
                    elif sb["live"]:
                        if k == due_k:
                            sb["official"] = False
                        ex = {c for c in sb["pend"] if c in q and q[c][4]}
                        if ex:
                            w = fsm._grow(sb["w"], q, 0)
                            v_open = sum(w.values()) + sb["cash"]
                            proceeds = sum(w[c] for c in ex)
                            sb["cash"] += proceeds * (1.0 - side)
                            to += (proceeds / 2.0) / v_open if v_open > 0 else 0.0
                            for c in ex:
                                del w[c]
                            sb["pend"] = sb["pend"] - ex
                            sb["w"] = {c: v for c, v in fsm._grow(w, q, 1).items() if v > 0}
                            sb["pend"] &= set(sb["w"])
                        else:
                            sb["w"] = {c: v for c, v in fsm._grow(sb["w"], q, 2).items() if v > 0}
                            sb["pend"] &= set(sb["w"])

                        if return_details and tag == primary_tag:
                            for c_ex in sorted(ex):
                                lot = sb["open_lots"].pop(c_ex, None)
                                r_po = float(q[c_ex][0]) if c_ex in q else 0.0
                                if lot is not None:
                                    s_ret = lot["s_cum"] * (1.0 + r_po) - 1.0
                                    b_ret = lot["b_cum"] * (1.0 + b_po_d) - 1.0
                                    completed_roundtrips[book].append({
                                        "entry_date": lot["entry_date"],
                                        "exit_date": d,
                                        "subbook": k,
                                        "ts_code": c_ex,
                                        "stock_ret": float(s_ret),
                                        "bench_ret": float(b_ret),
                                        "delayed_unfreeze": True,
                                    })
                                    active_stock_legs[book].append({
                                        "date": d,
                                        "subbook": k,
                                        "ts_code": c_ex,
                                        "leg": "unfreeze_exit_po",
                                        "stock_ret": r_po,
                                        "bench_ret": b_po_d,
                                    })
                            for c_hold in sorted(sb["w"].keys()):
                                lot = sb["open_lots"].get(c_hold)
                                r_cc = float(q[c_hold][2]) if c_hold in q else 0.0
                                if lot is not None:
                                    lot["s_cum"] *= 1.0 + r_cc
                                    lot["b_cum"] *= 1.0 + b_cc_d
                                active_stock_legs[book].append({
                                    "date": d,
                                    "subbook": k,
                                    "ts_code": c_hold,
                                    "leg": "hold_cc",
                                    "stock_ret": r_cc,
                                    "bench_ret": b_cc_d,
                                })
                    if sb["live"]:
                        V1 = sum(sb["w"].values()) + sb["cash"]
                        sb_ret = V1 / V0 - 1.0 if V0 > 0 else 0.0
                        rets.append(sb_ret)
                        nh += len(sb["w"])
                        offi &= sb["official"]
                        degr |= sb["degraded"]
                        c_sh = sb["cash"] / V1 if V1 > 0 else 0.0
                        cash_sh_sum += c_sh
                        skip_gap_sum += n_skipped_today
                        if return_details:
                            srec = subbook_acc.setdefault(
                                (book, k, d),
                                {
                                    "book": book,
                                    "subbook": k,
                                    "date": d,
                                    "n_hold": len(sb["w"]),
                                    "cash_share": round(float(c_sh), 6),
                                    "n_skipped_gap": int(n_skipped_today),
                                    "official": bool(sb["official"]),
                                    "degraded": bool(sb["degraded"]),
                                },
                            )
                            srec[f"ret_{tag}"] = float(sb_ret)

                if len(rets) == h:
                    a = acc.setdefault(
                        d,
                        {
                            "book": book,
                            "date": d,
                            "turnover": to / h,
                            "n_hold": nh / h,
                            "official_day": bool(offi),
                            "degraded_day": bool(degr),
                            **({"cash_share": round(cash_sh_sum / h, 6), "n_skipped_gap": int(skip_gap_sum)} if return_details else {}),
                        },
                    )
                    a[f"ret_{tag}"] = float(np.mean(rets))
            if return_details and tag == primary_tag:
                unclosed_lots_out[book] = sum(len(sb_x["open_lots"]) for sb_x in sub.values())
        rows.extend(acc.values())

    daily_df = pd.DataFrame(rows).sort_values(["book", "date"]).reset_index(drop=True) if rows else pd.DataFrame()
    if not return_details:
        return daily_df
    sub_df = (
        pd.DataFrame(list(subbook_acc.values())).sort_values(["book", "subbook", "date"]).reset_index(drop=True)
        if subbook_acc
        else pd.DataFrame()
    )
    return daily_df, {
        "subbook_daily": sub_df,
        "completed_roundtrips": completed_roundtrips,
        "active_stock_legs": active_stock_legs,
        "unclosed_lots": unclosed_lots_out,
    }

# ---------------------------------------------------------------------------
# Fast Zero-Lookahead Panel Scorer (100% Parity with core7p_native_scorer)
# ---------------------------------------------------------------------------

class PreIndexedZeroPaidFinStoreV2(ZeroPaidFinStoreV2):
    """Subclass of ZeroPaidFinStoreV2 that pre-sorts immutable seed tables ONCE in memory.

    Preserves 100% bit-exact output of ``ZeroPaidFinStoreV2.pit_fundamentals`` while avoiding
    redundant 350k-row string mergesorts across multi-date causal backtests.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._prep_seed_tables()

    def _prep_seed_tables(self) -> None:
        for sub_k, tbl_prop in (
            ("seed_income_vip", "inc_raw"),
            ("seed_fina_indicator_vip", "fi_raw"),
            ("seed_forecast_vip", "fc_raw"),
            ("seed_express", "ex_raw"),
            ("seed_cf_v2", "cf_raw"),
        ):
            raw_t = getattr(self, tbl_prop)
            if not raw_t.empty and "end_date" in raw_t.columns:
                self._cache[sub_k] = raw_t[raw_t["end_date"].astype(str) >= "20190101"].reset_index(drop=True)
        inc = self.inc_raw.copy()
        if not inc.empty:
            if "report_type" in inc.columns:
                rt = inc["report_type"].astype("string").fillna("")
                inc = inc[(rt == "1") | (rt == "")].copy()
            inc["eff_ann"] = _eff_ann_two(inc["ann_date"], inc["f_ann_date"])
            inc = inc[inc["end_date"].str.len() == 8].copy()
            inc = inc.sort_values(["ts_code", "end_date", "update_flag", "eff_ann"], kind="mergesort").reset_index(drop=True)
        self._inc_sorted = inc

        fi = self.fi_raw.dropna(subset=["profit_dedt"]).copy()
        if not fi.empty:
            fi = fi[(fi["ann_date"].str.len() == 8) & (fi["end_date"].str.len() == 8)].copy()
            fi = fi.sort_values(["ts_code", "end_date", "update_flag", "ann_date"], kind="mergesort").reset_index(drop=True)
        self._fi_sorted = fi

        fc = self.fc_raw.dropna(subset=["net_profit_min", "net_profit_max", "ann_date"]).copy()
        if not fc.empty:
            fc = fc[(fc["ann_date"].str.len() == 8) & (fc["ann_date"] >= "20170101") & (fc["end_date"].str.len() == 8)].copy()
            fc = fc.sort_values(["ts_code", "end_date", "ann_date", "update_flag"], kind="mergesort").reset_index(drop=True)
        self._fc_sorted = fc

        ex = self.ex_raw.dropna(subset=["n_income", "ann_date"]).copy()
        if not ex.empty:
            ex = ex[(ex["ann_date"].str.len() == 8) & (ex["ann_date"] >= "20170101") & (ex["end_date"].str.len() == 8)].copy()
            ex = ex.sort_values(["ts_code", "end_date", "ann_date", "update_flag"], kind="mergesort").reset_index(drop=True)
        self._ex_sorted = ex

        # Warm EM caches once (causal filtering still applied per d_target inside pit_fundamentals)
        for tbl in ("report", "income", "cashflow", "forecast", "express"):
            self._em_raw(tbl)

    def _seed_R(self, d_target: str, cal_pit: np.ndarray, codes_set: set[str]) -> pd.DataFrame:
        inc = self._inc_sorted
        inc = inc[inc["ts_code"].isin(codes_set) & (inc["eff_ann"] < d_target) & (inc["end_date"] <= d_target)]
        inc = inc.drop_duplicates(["ts_code", "end_date"], keep="first").copy()
        inc["avail"] = _map_avail_date(inc["eff_ann"].to_numpy(), cal_pit)
        inc = inc[inc["avail"] <= d_target].copy()

        fi = self._fi_sorted
        fi = fi[fi["ts_code"].isin(codes_set) & (fi["ann_date"] < d_target) & (fi["end_date"] <= d_target)]
        fi = fi.drop_duplicates(["ts_code", "end_date"], keep="first").copy()
        fi["avail_dt"] = _map_avail_date(fi["ann_date"].to_numpy(), cal_pit)
        fi = fi[fi["avail_dt"] <= d_target]

        R = inc.merge(fi[["ts_code", "end_date", "profit_dedt", "avail_dt"]], on=["ts_code", "end_date"], how="left")
        R["profit_dedt"] = _zp_num(R["profit_dedt"])
        R["n_income_attr_p"] = _zp_num(R["n_income_attr_p"])
        R["total_revenue"] = _zp_num(R["total_revenue"])
        okd = R["avail_dt"].notna() & (R["avail_dt"].fillna("99999999") <= d_target) & np.isfinite(R["profit_dedt"])
        av_inc = R["avail"].astype(str).to_numpy(dtype=object)
        av_fi = R["avail_dt"].fillna("").astype(str).to_numpy(dtype=object)
        R["dedt_avail"] = np.where(okd, np.where(av_inc >= av_fi, av_inc, av_fi), "99999999").astype(object)
        R["dedt_cum"] = np.where(okd, R["profit_dedt"], np.nan)
        R["dedt_label"] = np.where(np.isfinite(R["dedt_cum"]), "seed_profit_dedt", "")
        return R[["ts_code", "end_date", "eff_ann", "avail", "total_revenue", "n_income_attr_p",
                  "dedt_cum", "dedt_label", "dedt_avail"]]


class FastCausalScorer:
    """In-memory price/universe/valuation cache for fast, strictly causal multi-date Core7P scoring."""

    def __init__(self, ws: Path, min_signal_date: str = "20251201", max_signal_date: str = "20261204"):
        self.ws = Path(ws)
        self.cfg = ag.ScorerConfig(workspace=self.ws, prefer_panel_exact_inputs=False)
        self.cal_all = ag.get_official_calendar(self.cfg, max_signal_date)
        self.store = PreIndexedZeroPaidFinStoreV2(workspace=self.ws)
        first_sig_idx = next(i for i, d in enumerate(self.cal_all) if d >= min_signal_date)
        self.lo_session = self.cal_all[max(0, first_sig_idx - 180)]
        self.hi_session = max_signal_date
        self._load_caches()

    def _load_caches(self) -> None:
        need_sessions = [d for d in self.cal_all if self.lo_session <= d <= self.hi_session]
        need_set = set(need_sessions)

        # 1. Canonical backtest_cache daily + stk_factor
        bc_frames: list[pd.DataFrame] = []
        bc_covered: set[str] = set()
        for d in need_sessions:
            one = ag._load_canonical_daily_one(self.cfg, d)
            if one is not None and not one.empty:
                bc_frames.append(one)
                bc_covered.add(d)

        # 2. Research panel prices + universe + mv/pb for <= RESEARCH_PANEL_END
        panel_uni = pd.DataFrame(columns=["ts_code", "trade_date", "name"])
        panel_mv_pb = pd.DataFrame(columns=["ts_code", "trade_date", "total_mv", "pb"])
        panel_px = pd.DataFrame()
        if self.cfg.panel_path.exists():
            pan = pd.read_parquet(
                self.cfg.panel_path,
                columns=["ts_code", "trade_date", "name", "open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount", "total_mv", "pb"],
                filters=[("trade_date", ">=", self.lo_session), ("trade_date", "<=", ag.RESEARCH_PANEL_END)],
            )
            pan["trade_date"] = pan["trade_date"].astype(str)
            pan["ts_code"] = pan["ts_code"].astype(str)
            pan = pan[mg.is_allowed_mandate_board(pan["ts_code"])].copy()
            panel_uni = pan[["ts_code", "trade_date", "name"]].drop_duplicates(["ts_code", "trade_date"])
            panel_mv_pb = pan[["ts_code", "trade_date", "total_mv", "pb"]].drop_duplicates(["ts_code", "trade_date"])
            miss_dates = need_set - bc_covered
            if miss_dates:
                panel_px = pan[pan["trade_date"].isin(miss_dates)][
                    ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount"]
                ].copy()

        all_px = pd.concat(bc_frames + ([panel_px] if not panel_px.empty else []), ignore_index=True)
        all_px = all_px[mg.is_allowed_mandate_board(all_px["ts_code"])].drop_duplicates(["ts_code", "trade_date"], keep="first")
        self.all_px = all_px.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)

        # 3. Forward universes after RESEARCH_PANEL_END (v1 scores_<d> first, else PIT snapshot + liquidity rule)
        uni_covered = set(panel_uni["trade_date"].unique())
        ff_uni_frames = [panel_uni]
        still_need = []
        self.uni_degraded_by_day: dict[str, str] = {d: "none" for d in uni_covered}
        for d in need_sessions:
            if d in uni_covered:
                continue
            up = self.cfg.ff_root / f"data/forward_shadow/scores/scores_{d}.parquet"
            if not up.exists():
                up = self.cfg.ff_root / f"data/universe/universe_{d}.parquet"
            if up.exists():
                uf = pd.read_parquet(up)
                if "name" not in uf.columns:
                    uf["name"] = uf["ts_code"]
                uf = uf[["ts_code", "name"]].copy()
                uf["ts_code"] = uf["ts_code"].astype(str)
                uf = uf[mg.is_allowed_mandate_board(uf["ts_code"])].copy()
                uf["trade_date"] = d
                ff_uni_frames.append(uf[["ts_code", "trade_date", "name"]])
                self.uni_degraded_by_day[d] = "none"
            else:
                still_need.append(d)
                self.uni_degraded_by_day[d] = "no_official_universe"

        if still_need:
            px_s = self.all_px.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
            px_s["amount_f"] = pd.to_numeric(px_s["amount"], errors="coerce").fillna(0.0)
            px_s["vol_f"] = pd.to_numeric(px_s["vol"], errors="coerce").fillna(0.0)
            px_s["close_f"] = pd.to_numeric(px_s["close"], errors="coerce")
            px_s["is_trd"] = ((px_s["amount_f"] > 0) & (px_s["vol_f"] > 0)).astype(float)
            grp = px_s.groupby("ts_code", group_keys=False)
            px_s["avg_amt_60"] = grp["amount_f"].transform(lambda s: s.rolling(60, min_periods=20).mean())
            px_s["trd_ratio_60"] = grp["is_trd"].transform(lambda s: s.rolling(60, min_periods=20).mean())
            by_day_px = {d: g for d, g in px_s[px_s["trade_date"].isin(set(still_need))].groupby("trade_date")}
            static_idx, st_sets, static_names = ag._load_static_and_st_fallback(self.cfg)
            st_pat_re = re.compile(r"ST|\*ST|退", flags=re.IGNORECASE)
            for d in still_need:
                day_px = by_day_px.get(d)
                if day_px is None or day_px.empty:
                    continue
                snap, _, _ = ag._load_pit_snapshot_flexible(self.cfg, d, allow_proxy=True)
                if snap is not None:
                    m = day_px.merge(snap, on=["trade_date", "ts_code"], how="inner")
                    st_name = m["name"].fillna("").astype(str).map(lambda x: bool(st_pat_re.search(x)))
                    cond = (
                        (m["list_status_at_date"].astype(str) == "L")
                        & (pd.to_numeric(m["listing_days"], errors="coerce").fillna(-1) >= 252)
                        & (m["close_f"].fillna(0.0) >= 2.0)
                        & (~m["is_st"].fillna(False).astype(bool))
                        & (~st_name)
                        & (~m["is_suspended"].fillna(False).astype(bool))
                        & (m["is_trd"] > 0)
                        & (m["trd_ratio_60"].fillna(0.0) >= 0.90)
                    )
                    pre = m.loc[cond]
                    if not pre.empty:
                        thr = float(pre["avg_amt_60"].quantile(0.50))
                        ff_uni_frames.append(pre.loc[pre["avg_amt_60"] >= thr, ["ts_code", "trade_date", "name"]].copy())
                        continue
                m = day_px.copy()
                m["list_date"] = m["ts_code"].map(static_idx["list_date"]) if "list_date" in static_idx.columns else None
                m["delist_date"] = m["ts_code"].map(static_idx["delist_date"]) if "delist_date" in static_idx.columns else None
                m["listing_days"] = (pd.to_datetime(d) - pd.to_datetime(m["list_date"], errors="coerce")).dt.days
                m["name"] = m["ts_code"].map(static_names).fillna(m["ts_code"])
                st_set_d = st_sets.get(d, set())
                is_st = m["ts_code"].isin(st_set_d) | m["name"].map(lambda x: bool(st_pat_re.search(str(x))))
                not_del = m["delist_date"].isna() | m["delist_date"].astype(str).isin(("", "None")) | (m["delist_date"].astype(str) > d)
                cond = not_del & (m["listing_days"].fillna(-1) >= 252) & (m["close_f"].fillna(0.0) >= 2.0) & (~is_st) & (m["is_trd"] > 0) & (m["trd_ratio_60"].fillna(0.0) >= 0.90)
                pre = m.loc[cond]
                if not pre.empty:
                    thr = float(pre["avg_amt_60"].quantile(0.50))
                    ff_uni_frames.append(pre.loc[pre["avg_amt_60"] >= thr, ["ts_code", "trade_date", "name"]].copy())

        self.uni_all = pd.concat(ff_uni_frames, ignore_index=True).drop_duplicates(["ts_code", "trade_date"], keep="first")

        # 4. Daily basic cache
        self.db_by_day: dict[str, pd.DataFrame] = {}
        fwd_mv_frames = [panel_mv_pb]
        for d in need_sessions:
            one = ag.load_daily_basic_one(self.cfg, d)
            if one is not None:
                self.db_by_day[d] = one.set_index("ts_code")
                if d > ag.RESEARCH_PANEL_END:
                    fwd_mv_frames.append(one[["ts_code", "trade_date", "total_mv", "pb"]])
        self.mv_pb_all = pd.concat(fwd_mv_frames, ignore_index=True).drop_duplicates(["ts_code", "trade_date"], keep="first")

        # 5. Pre-pivoted full-period matrices for O(1) causal window slicing
        self.codes_all = sorted(set(self.uni_all["ts_code"].unique()) | set(self.all_px["ts_code"].unique()))
        self.codes_all = [c for c in self.codes_all if mg.is_allowed_mandate_code(c)]
        self.sess_idx = pd.Index(need_sessions)
        self.sess_pos = {d: i for i, d in enumerate(need_sessions)}

        def _piv(col: str) -> np.ndarray:
            return (
                self.all_px.pivot(index="trade_date", columns="ts_code", values=col)
                .reindex(index=self.sess_idx, columns=self.codes_all)
                .to_numpy(dtype=np.float64)
            )

        self.O_all = _piv("open")
        self.C_all = _piv("close")
        self.PC_all = _piv("pre_close")
        self.V_all = _piv("vol")
        self.U_all = (
            self.uni_all.assign(_u=1)
            .pivot(index="trade_date", columns="ts_code", values="_u")
            .reindex(index=self.sess_idx, columns=self.codes_all)
            .notna()
            .to_numpy(dtype=bool)
        )
        # Name map fallback
        self.static_names: dict[str, str] = {}
        slist = self.ws / "stock_data/01-root/stock_list.csv"
        if slist.exists():
            sdf = pd.read_csv(slist)
            for c, n in zip(sdf.get("ts_code", []), sdf.get("name", [])):
                if pd.notna(c) and pd.notna(n):
                    self.static_names[str(c)] = str(n)

    def score_date_causal(self, signal_date: str, use_stored_v2: bool = True) -> tuple[pd.DataFrame, dict[str, Any]]:
        """Score ``signal_date`` strictly causally (using ONLY rows <= signal_date)."""
        d = str(signal_date).replace("-", "")
        if use_stored_v2:
            v2_p = ROOT / f"data/forward_shadow/v2/scores/v2_scores_{d}.parquet"
            if v2_p.exists():
                sc = filter_strict_mandate_df(pd.read_parquet(v2_p))
                return sc, {"signal_date": d, "source": "stored_v2_scores", "universe_degraded_mode": "none"}

        pos = self.sess_pos[d]
        w_len = self.cfg.window_sessions
        s0 = max(0, pos - w_len + 1)
        sessions = list(self.sess_idx[s0 : pos + 1])
        cal_upto = [x for x in self.cal_all if x <= d]
        cal_pit = np.array(cal_upto, dtype="U8")

        O = self.O_all[s0 : pos + 1]
        C = self.C_all[s0 : pos + 1]
        PC = self.PC_all[s0 : pos + 1]
        V = self.V_all[s0 : pos + 1]
        U = self.U_all[s0 : pos + 1]

        # Restrict to codes present in U or traded in this window (exact match to aegis_scorer)
        present_px = np.isfinite(O) | np.isfinite(C) | np.isfinite(V)
        col_keep = U.any(axis=0) | present_px.any(axis=0)
        keep_idx = np.where(col_keep)[0]
        codes = [self.codes_all[j] for j in keep_idx]
        O, C, PC, V, U = O[:, keep_idx], C[:, keep_idx], PC[:, keep_idx], V[:, keep_idx], U[:, keep_idx]

        traded = np.isfinite(C) & (C > 0) & np.isfinite(V) & (V > 0)
        with np.errstate(divide="ignore", invalid="ignore"):
            r = np.where(traded & np.isfinite(PC) & (PC > 0), C / PC - 1.0, np.nan)
        cal_idx = pd.Index(sessions)
        r_df_adj = pd.DataFrame(r, index=cal_idx, columns=codes)
        adj = (1.0 + r_df_adj.fillna(0.0)).cumprod()
        aC = adj.where(pd.DataFrame(traded, index=cal_idx, columns=codes)).ffill().to_numpy(dtype=np.float64)

        cidx = pd.Index(codes)
        db_d = self.db_by_day[d]
        circ_mv = db_d["circ_mv"].reindex(cidx).to_numpy(dtype=np.float64)
        total_mv = db_d["total_mv"].reindex(cidx).to_numpy(dtype=np.float64)
        pb_d = db_d["pb"].reindex(cidx).to_numpy(dtype=np.float64)
        pe_d = db_d["pe_ttm"].reindex(cidx).to_numpy(dtype=np.float64)
        d_prev = sessions[-2] if len(sessions) >= 2 else None
        dv_lag1 = (
            self.db_by_day[d_prev]["dv_ttm"].reindex(cidx).to_numpy(dtype=np.float64)
            if (d_prev and d_prev in self.db_by_day)
            else np.full(len(codes), np.nan, dtype=np.float64)
        )

        ind_map = self.store.industry_map(d)
        ind_list = [("" if str(ind_map.get(c) or "").strip() == "UNKNOWN" else str(ind_map.get(c) or "").strip()) for c in codes]
        ind_names = sorted({v for v in ind_list if v})
        nid = {name: i for i, name in enumerate(ind_names)}
        ind_vec = np.array([nid[v] if v else -1 for v in ind_list], dtype=np.int16)

        lo_mv = cal_upto[-140] if len(cal_upto) >= 140 else cal_upto[0]
        mv_hist = self.mv_pb_all[(self.mv_pb_all["trade_date"] >= lo_mv) & (self.mv_pb_all["trade_date"] <= d)]
        pit_f = self.store.pit_fundamentals(d, codes, cal_pit, total_mv, pb_d, ind_names=ind_list, mv_pb_hist=mv_hist)

        ok_px = traded & (O > 0) & (C > 0) & (PC > 0)
        with np.errstate(divide="ignore", invalid="ignore"):
            r_arr = np.where(traded, r, np.nan)
            r_oc_arr = np.where(ok_px, C / O - 1.0, np.nan)
            r_po_arr = np.where(ok_px, O / PC - 1.0, np.nan)
            vol_arr = np.where(traded & (V > 0), V, np.nan)
            ac_arr = np.where(traded, aC, np.nan)

        r_df = pd.DataFrame(r_arr, index=cal_idx, columns=codes)
        roc_df = pd.DataFrame(r_oc_arr, index=cal_idx, columns=codes)
        rpo_clip_df = pd.DataFrame(np.clip(r_po_arr, -0.02, 0.02), index=cal_idx, columns=codes)
        v_df = pd.DataFrame(vol_arr, index=cal_idx, columns=codes)
        ac_df = pd.DataFrame(ac_arr, index=cal_idx, columns=codes)
        m_ret = r_df.where(pd.DataFrame(U, index=cal_idx, columns=codes)).mean(axis=1)
        beta = r_df.rolling(60, min_periods=45).cov(m_ret).div(m_ret.rolling(60, min_periods=45).var(), axis=0)

        raw_p = {
            "neg_roc_60": -roc_df.rolling(60, min_periods=45).mean().iloc[-1].to_numpy(dtype=np.float64),
            "neg_roc_20": -roc_df.rolling(20, min_periods=15).mean().iloc[-1].to_numpy(dtype=np.float64),
            "rpo_clip_60": rpo_clip_df.rolling(60, min_periods=45).mean().iloc[-1].to_numpy(dtype=np.float64),
            "vpd_20": -ac_df.rolling(20, min_periods=15).corr(v_df).iloc[-1].to_numpy(dtype=np.float64),
            "ivol_60": -(r_df - beta.mul(m_ret, axis=0)).rolling(20, min_periods=15).std().iloc[-1].to_numpy(dtype=np.float64),
        }
        rank_mask = np.asarray(U[-1], dtype=bool)
        with np.errstate(divide="ignore", invalid="ignore"):
            lnmv = np.log(np.where(circ_mv > 0, circ_mv, np.nan))
            R_si = {k: ag.size_ind_neutralize_1d(raw_p[k], lnmv, ind_vec, rank_mask) for k in raw_p}
            bp = ag.ind_pct_rank_1d(np.where(pb_d > 0, 1.0 / pb_d, np.nan), ind_vec, rank_mask)
            dy = ag.ind_pct_rank_1d(np.where(pb_d > 0, np.nan_to_num(dv_lag1, nan=0.0), np.nan), ind_vec, rank_mask)
        ep_d = ag.ind_pct_rank_1d(pit_f["ep_dedt"], ind_vec, rank_mask)
        roe_d = ag.ind_pct_rank_1d(pit_f["roe_dedt"], ind_vec, rank_mask)
        qarp = ag.ew_combine_1d({"ep": ep_d, "bp": bp, "dy": dy, "roe": roe_d}, ["ep", "bp", "dy", "roe"], min_valid=2)
        R_si["qarp_pit"] = ag.size_ind_neutralize_1d(qarp, lnmv, ind_vec, rank_mask)

        age = np.clip(pit_f["ev_age"], 0.0, 130.0)
        dec = np.where(np.isfinite(age), np.exp(-age / 60.0), 0.0)
        acc_parts = {}
        for col in ("jump", "rev_jump", "sue", "sue_mv"):
            rk = ag.ind_pct_rank_1d(pit_f[col], ind_vec, rank_mask)
            acc_parts[col] = np.where(np.isfinite(rk), 0.5 + (rk - 0.5) * dec, np.nan)
        acc_raw = ag.ew_combine_1d(acc_parts, ["jump", "rev_jump", "sue", "sue_mv"], min_valid=1)
        R_si["acc_pit"] = ag.size_ind_neutralize_1d(acc_raw, lnmv, ind_vec, rank_mask)

        primary = ag.ew_combine_1d(R_si, cn.CORE_7P_NOCGO_KEYS, min_valid=cn.MIN_VALID)
        u_idx = np.where(rank_mask)[0]
        u_codes = [codes[j] for j in u_idx]
        mg.assert_strict_mandate(u_codes)

        df = pd.DataFrame({
            "ts_code": u_codes,
            "name": [self.static_names.get(c, c) for c in u_codes],
            "ind_sw1_name": [ind_list[j] if ind_list[j] else "UNKNOWN" for j in u_idx],
            "close": C[-1, u_idx],
            "circ_mv": circ_mv[u_idx],
            "pe_ttm": pe_d[u_idx],
            "pb": pb_d[u_idx],
            "core7p_native": primary[u_idx],
            "dedt_ttm": pit_f["dedt_ttm"][u_idx],
            "dedt_yoy": pit_f["dedt_yoy"][u_idx],
            "rev_yoy": pit_f["rev_yoy"][u_idx],
            "roe_dedt": pit_f["roe_dedt"][u_idx],
            "ocf_ttm": pit_f["ocf_ttm"][u_idx],
            "ocf_applicable": np.asarray(pit_f["ocf_applicable"], dtype=bool)[u_idx],
            "dedt_source": np.asarray(pit_f["dedt_source"], dtype=object)[u_idx],
            "latest_report_date": np.asarray(pit_f["latest_report_date"], dtype=object)[u_idx],
            "latest_ann_date": np.asarray(pit_f["latest_ann_date"], dtype=object)[u_idx],
            "ev_age": pit_f["ev_age"][u_idx],
        })
        df["core7p_native_pct"] = df["core7p_native"].rank(pct=True)
        df = df.sort_values(["core7p_native", "ts_code"], ascending=[False, True]).reset_index(drop=True)
        cov = ZeroPaidFinStoreV2.coverage(pit_f, rank_mask)
        return df, {
            "signal_date": d,
            "source": "fast_causal_panel",
            "universe_degraded_mode": self.uni_degraded_by_day.get(d, "none"),
            "coverage": cov,
        }


# ---------------------------------------------------------------------------
# Performance & Statistical Evaluation Metrics
# ---------------------------------------------------------------------------

def _max_drawdown(rets: np.ndarray) -> float:
    if len(rets) == 0:
        return 0.0
    eq = np.cumprod(1.0 + rets)
    peak = np.maximum.accumulate(eq)
    dd = eq / np.where(peak > 0, peak, 1.0) - 1.0
    return float(np.min(dd))


def _sharpe(rets: np.ndarray, ann_factor: float = 244.0) -> float | None:
    if len(rets) < 2:
        return None
    sd = float(np.std(rets, ddof=1))
    if not np.isfinite(sd) or sd <= 1e-15:
        return None
    return round(float(np.mean(rets)) / sd * math.sqrt(ann_factor), 3)


def _nw_t_safe(x: np.ndarray, lag: int = 5) -> float | None:
    arr = np.asarray(x, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 3:
        return None
    eff_lag = min(lag, max(1, len(arr) - 2))
    val = float(fsm.nw_t(arr, eff_lag))
    return round(val, 3) if np.isfinite(val) else None


MIN_DAYS_FOR_ANNUALIZATION = 20


def summarize_window_metrics(
    daily_df: pd.DataFrame,
    books: list[str],
    *,
    baseline_book: str = "B0_profitable_top25",
    replay_details: dict[str, Any] | None = None,
    date_min: str | None = None,
    date_max: str | None = None,
    nw_lag: int = 5,
) -> dict[str, Any]:
    """Compute matched-date portfolio & exact window-filtered stock-level metrics over ``[date_min, date_max]``."""
    if daily_df is None or daily_df.empty:
        return {"n_matched_days": 0, "books": {}}
    sub = daily_df.copy()
    if date_min is not None:
        sub = sub[sub["date"] >= date_min]
    if date_max is not None:
        sub = sub[sub["date"] <= date_max]
    if sub.empty:
        return {"n_matched_days": 0, "books": {}}

    present_books = [b for b in books if b in set(sub["book"])]
    req_books = [*present_books, "bench_ew"]
    piv_check = sub.pivot(index="date", columns="book", values="ret_9.6bp")
    if any(b not in piv_check.columns for b in req_books):
        return {"n_matched_days": 0, "books": {}}
    matched_idx = piv_check[req_books].dropna().sort_index().index
    if len(matched_idx) == 0:
        return {"n_matched_days": 0, "books": {}}

    matched_set = set(matched_idx)
    win_start, win_end = str(matched_idx[0]), str(matched_idx[-1])
    n_days = int(len(matched_idx))
    can_ann = n_days >= MIN_DAYS_FOR_ANNUALIZATION

    sub_m = sub[sub["date"].isin(matched_set)].copy()
    out_books: dict[str, Any] = {}
    for b in present_books:
        b_rows = sub_m[sub_m["book"] == b].set_index("date").reindex(matched_idx)
        b_info: dict[str, Any] = {
            "n_days": n_days,
            "avg_n_hold": round(float(b_rows["n_hold"].mean()), 2),
            "mean_daily_one_way_turnover_pct": round(float(b_rows["turnover"].mean() * 100.0), 3),
            "turnover_ann_one_way": round(float(b_rows["turnover"].mean() * 244.0), 3) if can_ann else None,
            "avg_cash_share": round(float(b_rows["cash_share"].mean()), 4) if "cash_share" in b_rows else None,
            "total_skipped_gap_buys": int(b_rows["n_skipped_gap"].sum()) if "n_skipped_gap" in b_rows else 0,
            "annualization_policy": (
                "both geometric ((1+cum)^(244/n)-1) and arithmetic (mean*244) reported"
                if can_ann
                else f"suppressed (n_days={n_days} < {MIN_DAYS_FOR_ANNUALIZATION}; short window reports cumulative returns only)"
            ),
            "costs": {},
        }
        for tag in ("9.6bp", "15.1bp", "20bp"):
            col = f"ret_{tag}"
            if col not in sub_m.columns:
                continue
            piv = sub_m.pivot(index="date", columns="book", values=col).reindex(matched_idx)
            rb = piv[b].to_numpy(dtype=np.float64)
            r_bench = piv["bench_ew"].to_numpy(dtype=np.float64)
            ex_bench = rb - r_bench
            cum_net = float(np.prod(1.0 + rb) - 1.0)
            cum_bench = float(np.prod(1.0 + r_bench) - 1.0)
            ann_geom = round(float((1.0 + cum_net) ** (244.0 / n_days) - 1.0) * 100.0, 2) if (can_ann and cum_net > -1.0) else None
            c_rec: dict[str, Any] = {
                "cum_net_pct": round(cum_net * 100.0, 3),
                "ann_geom_net_pct": ann_geom,
                "ann_arith_net_pct": round(float(np.mean(rb)) * 244.0 * 100.0, 2) if can_ann else None,
                "cum_bench_pct": round(cum_bench * 100.0, 3),
                "cum_excess_vs_bench_pct": round((cum_net - cum_bench) * 100.0, 3),
                "ann_arith_excess_vs_bench_pct": round(float(np.mean(ex_bench)) * 244.0 * 100.0, 2) if can_ann else None,
                "nw_t_vs_bench": _nw_t_safe(ex_bench, lag=nw_lag) if can_ann else None,
                "sharpe_net": _sharpe(rb) if can_ann else None,
                "ir_vs_bench": _sharpe(ex_bench) if can_ann else None,
                "max_drawdown_pct": round(_max_drawdown(rb) * 100.0, 3),
                "daily_beat_bench_rate": round(float(np.mean(ex_bench > 0.0)), 4),
                "daily_win_rate": round(float(np.mean(rb > 0.0)), 4),
            }
            if baseline_book in piv.columns and b != baseline_book:
                r0 = piv[baseline_book].to_numpy(dtype=np.float64)
                diff_b0 = rb - r0
                cum_b0 = float(np.prod(1.0 + r0) - 1.0)
                c_rec["cum_diff_vs_B0_pct"] = round((cum_net - cum_b0) * 100.0, 3)
                c_rec["ann_arith_diff_vs_B0_pct"] = round(float(np.mean(diff_b0)) * 244.0 * 100.0, 2) if can_ann else None
                c_rec["nw_t_vs_B0"] = _nw_t_safe(diff_b0, lag=nw_lag) if can_ann else None
                c_rec["daily_beat_B0_rate"] = round(float(np.mean(diff_b0 > 0.0)), 4)
            b_info["costs"][tag] = c_rec

        if replay_details is not None:
            all_rt = (replay_details.get("completed_roundtrips") or {}).get(b) or []
            win_rt = [
                r for r in all_rt
                if str(r["entry_date"]) >= win_start and str(r["exit_date"]) <= win_end
            ]
            all_legs = (replay_details.get("active_stock_legs") or {}).get(b) or []
            win_legs = [r for r in all_legs if str(r["date"]) in matched_set]
            rt_summary: dict[str, Any] = {
                "n_completed_roundtrips_in_window": int(len(win_rt)),
                "n_delayed_unfreeze_exits_in_window": int(sum(1 for r in win_rt if r.get("delayed_unfreeze"))),
                "benchmark_alignment": "exact universe equal-weight open-to-open over identical [entry_date open, exit_date open]",
            }
            if win_rt:
                s_rets = np.array([r["stock_ret"] for r in win_rt], dtype=np.float64)
                b_rets = np.array([r["bench_ret"] for r in win_rt], dtype=np.float64)
                rt_summary.update({
                    "roundtrip_win_rate": round(float(np.mean(s_rets > 0.0)), 4),
                    "roundtrip_beat_bench_rate": round(float(np.mean(s_rets > b_rets)), 4),
                    "mean_roundtrip_ret_pct": round(float(np.mean(s_rets)) * 100.0, 3),
                    "mean_roundtrip_excess_pct": round(float(np.mean(s_rets - b_rets)) * 100.0, 3),
                })
            else:
                rt_summary.update({
                    "roundtrip_win_rate": None,
                    "roundtrip_beat_bench_rate": None,
                    "mean_roundtrip_ret_pct": None,
                    "mean_roundtrip_excess_pct": None,
                })

            leg_summary: dict[str, Any] = {
                "n_active_stock_legs_in_window": int(len(win_legs)),
                "leg_alignment": "exact same-session leg (entry_oc vs bench_oc, hold_cc vs bench_cc, exit_po vs bench_po)",
            }
            if win_legs:
                ls = np.array([r["stock_ret"] for r in win_legs], dtype=np.float64)
                lb = np.array([r["bench_ret"] for r in win_legs], dtype=np.float64)
                leg_summary.update({
                    "leg_win_rate": round(float(np.mean(ls > 0.0)), 4),
                    "leg_beat_bench_rate": round(float(np.mean(ls > lb)), 4),
                    "mean_leg_excess_bps": round(float(np.mean(ls - lb)) * 10000.0, 2),
                })
            else:
                leg_summary.update({
                    "leg_win_rate": None,
                    "leg_beat_bench_rate": None,
                    "mean_leg_excess_bps": None,
                })
            b_info["stock_level"] = {
                "completed_roundtrips_in_window": rt_summary,
                "matched_window_stock_legs": leg_summary,
            }
        out_books[b] = b_info

    return {
        "date_range": [win_start, win_end],
        "n_matched_days": n_days,
        "books": out_books,
    }

def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=f".{path.stem}.", suffix=".tmp", delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


# ---------------------------------------------------------------------------
# Full Empirical Backtest Runner on Real VPS Data
# ---------------------------------------------------------------------------

def run_empirical_eval(ws: Path, out_path: Path) -> dict[str, Any]:
    t0 = time.time()
    scorer = FastCausalScorer(ws=ws, min_signal_date="20251124", max_signal_date="20261204")
    t_init = time.time()

    # Verify exact parity against core7p_native_scorer.score_date with untouched ZeroPaidFinStoreV2
    raw_ref_store = ZeroPaidFinStoreV2(workspace=ws)
    parity_checks: dict[str, Any] = {}
    for pd_check in ("20260601", "20261204"):
        fast_df, _ = scorer.score_date_causal(pd_check, use_stored_v2=False)
        ref_df, _ = cn.score_date(pd_check, ws=ws, store=raw_ref_store, cfg=scorer.cfg)
        m = fast_df[["ts_code", "core7p_native", "dedt_ttm", "dedt_yoy", "roe_dedt", "ocf_ttm"]].merge(
            ref_df[["ts_code", "core7p_native", "dedt_ttm", "dedt_yoy", "roe_dedt", "ocf_ttm"]],
            on="ts_code",
            suffixes=("_fast", "_ref"),
        )
        sp = float(m[["core7p_native_fast", "core7p_native_ref"]].corr(method="spearman").iloc[0, 1])
        max_diff = float(np.nanmax(np.abs(m["core7p_native_fast"] - m["core7p_native_ref"])))
        top25_ov = len(set(profit_order(fast_df)[:25]) & set(profit_order(ref_df)[:25]))
        parity_checks[pd_check] = {
            "n_fast": int(len(fast_df)),
            "n_ref": int(len(ref_df)),
            "spearman": round(sp, 8),
            "max_abs_diff": float(f"{max_diff:.3e}"),
            "top25_profit_overlap": int(top25_ov),
        }
        if sp < 0.999999 or top25_ov != 25:
            raise RuntimeError(f"FastCausalScorer parity check failed on {pd_check}: {parity_checks[pd_check]}")

    cal = scorer.cal_all
    ovn_dir = ws / "factor_factory/data/forward_shadow/overnight_v1/signals"
    v1_dates = sorted(
        p.stem.split("_")[1]
        for p in (ws / "factor_factory/data/forward_shadow/scores").glob("scores_*.parquet")
        if re.fullmatch(r"\d{8}", p.stem.split("_")[1])
    )
    ovn_dates = sorted(p.stem for p in ovn_dir.glob("*.json") if re.fullmatch(r"\d{8}", p.stem))

    # Pre-cache day_quotes across 2025-11-24..2026-12-04 once so all simulation windows run in < 1s
    sim_sessions = [d for d in cal if "20251124" <= d <= "20261204"]
    quotes_cache = {d: fsm.day_quotes(d, fsm._st(d)) for d in sim_sessions}

    # ------------------------------------------------------------------
    # Window 1A: Full 1-Year Out-of-Sample Weekly (5-session) Rebalance
    # Anchor 2025-12-01 .. 2026-12-04 (50 rebalance periods, 245 daily settled sessions)
    # Historical (< 2026-11-16) vs Live overnight_v1 (>= 2026-11-16) kept strictly separated!
    # ------------------------------------------------------------------
    scorable_set = set(scorer.db_by_day.keys()) | {
        p.stem.split("_")[2] for p in (ws / "factor_factory/data/forward_shadow/v2/scores").glob("v2_scores_*.parquet")
    }
    w1_sessions = [d for d in cal if "20251201" <= d <= "20261204"]
    w1_reb_dates = [d for d in w1_sessions[::H] if d in scorable_set]
    v1_scorable = [d for d in v1_dates if d in scorable_set]
    ovn_scorable = [d for d in ovn_dates if d in scorable_set]
    ovn_skipped = sorted(set(ovn_dates) - set(ovn_scorable))
    all_score_dates = sorted(set(w1_reb_dates) | set(v1_scorable) | set(ovn_scorable))

    scored_dfs: dict[str, pd.DataFrame] = {}
    scored_meta: dict[str, dict[str, Any]] = {}
    for d in all_score_dates:
        scored_dfs[d], scored_meta[d] = scorer.score_date_causal(d, use_stored_v2=True)

    t_scored = time.time()

    def _make_decisions(sig_dates: list[str], rhythm_h: int, strategy_keys: list[str]) -> tuple[list[dict], dict[str, Any]]:
        anchor = sig_dates[0]
        decs = []
        per_book_avoid = {
            sk: {
                "avoid_source": P1_STRATEGY_SPECS[sk]["avoid_source"] or "none",
                "rebalances_with_active_avoid_q05": 0,
                "fresh_top25_slots_changed_by_avoid_q05": 0,
            }
            for sk in strategy_keys
        }
        diag_counts: dict[str, Any] = {
            "available_live_overnight_v1_rebalances": 0,
            "available_pre20261116_daily_proxy_rebalances": 0,
            "garp_shortfall_days": 0,
            "max_garp_shortfall": 0,
            "per_book_avoid_application": per_book_avoid,
        }
        for d in sig_dates:
            df_d = scored_dfs[d]
            after = [x for x in cal if x > d]
            dl = fs.entry_deadline(after)
            ovn = load_overnight_avoid_signal(d, signals_dir=ovn_dir, entry_deadline=dl)
            if ovn["used"]:
                diag_counts["available_live_overnight_v1_rebalances"] += 1
            need_proxy = any(P1_STRATEGY_SPECS[sk]["avoid_source"] == "daily_proxy" for sk in strategy_keys)
            d_proxy = (
                compute_daily_tail_proxy(scorer.all_px, d, universe_codes=df_d["ts_code"].tolist())
                if (need_proxy and d < "20261116")
                else {"q05": set(), "q02": set(), "n_q05": 0, "n_q02": 0}
            )
            if need_proxy and d < "20261116" and d_proxy["n_q05"] > 0:
                diag_counts["available_pre20261116_daily_proxy_rebalances"] += 1

            if rhythm_h == 1:
                k = 0
            else:
                k = (len([x for x in cal if anchor <= x <= d]) - 1) % rhythm_h

            b_payloads = {}
            for sk in strategy_keys:
                sp = P1_STRATEGY_SPECS[sk]
                if sp["avoid_source"] == "overnight_v1":
                    q05, q02 = ovn["q05"], ovn["q02"]
                elif sp["avoid_source"] == "daily_proxy":
                    q05 = d_proxy["q05"] if d < "20261116" else set()
                    q02 = d_proxy["q02"] if d < "20261116" else set()
                else:
                    q05, q02 = set(), set()
                bl = build_p1_book_list(
                    df_d,
                    mode=sp["mode"],
                    avoid_q05=q05,
                    avoid_q02=q02,
                    exit_q02=sp["exit_q02"],
                    max_buy_gap=sp["max_buy_gap"],
                )
                if q05:
                    per_book_avoid[sk]["rebalances_with_active_avoid_q05"] += 1
                    bl_no_av = build_p1_book_list(
                        df_d,
                        mode=sp["mode"],
                        avoid_q05=set(),
                        avoid_q02=set(),
                        exit_q02=False,
                        max_buy_gap=sp["max_buy_gap"],
                    )
                    t_with = set(select_constrained_target(bl["entry"], bl["industry"], set(), hold_order=bl.get("hold_order")))
                    t_no = set(select_constrained_target(bl_no_av["entry"], bl_no_av["industry"], set(), hold_order=bl_no_av.get("hold_order")))
                    per_book_avoid[sk]["fresh_top25_slots_changed_by_avoid_q05"] += int(len(t_with - t_no))
                if bl.get("garp_shortfall", 0) > 0:
                    diag_counts["garp_shortfall_days"] += 1
                    diag_counts["max_garp_shortfall"] = max(diag_counts["max_garp_shortfall"], int(bl["garp_shortfall"]))
                b_payloads[sk] = bl

            decs.append({
                "signal_date": d,
                "anchor": anchor,
                "subbook": k,
                "universe": df_d["ts_code"].tolist(),
                "books": b_payloads,
                "official_books": {sk: True for sk in strategy_keys},
                "degraded": False,
                "overnight_signal_used": ovn["used"],
            })
        return decs, diag_counts

    # 1. Full 1-Year Weekly (H=1 subbook rebalanced every 5th official session: 50 periods, 245 daily settled days)
    w1_keys_core = ["B0_profitable_top25", "L2_open_gap_cap_3pct", "L3_garp_quality_gate", "C_garp_avoid_open3pct"]
    w1_decs, w1_diag = _make_decisions(w1_reb_dates, rhythm_h=1, strategy_keys=w1_keys_core)
    w1_books_cfg = {k: P1_STRATEGY_SPECS[k] for k in w1_keys_core}
    w1_daily, w1_det = replay_books(
        w1_decs, cal, "20261204", w1_books_cfg, h=1, quotes_override=quotes_cache, return_details=True
    )
    res_w1_full_year = summarize_window_metrics(
        w1_daily, w1_keys_core, replay_details=w1_det
    )

    # 1B. Strictly Historical Pre-Overnight Window (2025-12-01 .. 2026-11-13) including daily_tail_q05 proxy
    hist_reb_dates = [d for d in w1_reb_dates if d < "20261116"]
    hist_keys = ["B0_profitable_top25", "L1_daily_tail_proxy_q05", "L2_open_gap_cap_3pct", "L3_garp_quality_gate"]
    hist_decs, hist_diag = _make_decisions(hist_reb_dates, rhythm_h=1, strategy_keys=hist_keys)
    hist_daily, hist_det = replay_books(
        hist_decs, cal, "20261113", {k: P1_STRATEGY_SPECS[k] for k in hist_keys},
        h=1, quotes_override=quotes_cache, return_details=True,
    )
    res_hist_only = summarize_window_metrics(
        hist_daily, hist_keys, replay_details=hist_det, date_max="20261113"
    )

    # 1C. All 24 v1_scores sessions (2026-10-14 .. 2026-12-04), H=5 staggered subbooks
    v1_keys = list(P1_STRATEGY_SPECS.keys())
    v1_decs, v1_diag = _make_decisions(v1_scorable, rhythm_h=H, strategy_keys=v1_keys)
    v1_daily, v1_det = replay_books(
        v1_decs, cal, "20261204", P1_STRATEGY_SPECS, h=H, quotes_override=quotes_cache, return_details=True
    )
    res_v1_window = summarize_window_metrics(
        v1_daily,
        ["B0_profitable_top25", "L1_avoid_q05_gate", "L1b_avoid_q05_exit_q02", "L2_open_gap_cap_3pct", "L3_garp_quality_gate", "C_garp_avoid_open3pct"],
        replay_details=v1_det,
    )

    # ------------------------------------------------------------------
    # Window 2A: Exact Live overnight_v1 Window (2026-11-16 .. 2026-12-04, all 15 official signals)
    # Evaluated both as:
    #   (i) H=5 staggered book (warm-up anchor 2026-11-09 so all 5 subbooks are live on 2026-11-17..2026-12-04,
    #       AND pure anchor 2026-11-16 where all 5 subbooks are live 2026-11-23..2026-12-04),
    #   (ii) Daily-rebalanced signal efficacy check (H=1) isolating single-day T+1 execution of all 15 signals.
    # ------------------------------------------------------------------
    live_keys = ["B0_profitable_top25", "L1_avoid_q05_gate", "L1b_avoid_q05_exit_q02", "L2_open_gap_cap_3pct", "L3_garp_quality_gate", "C_garp_avoid_open3pct"]
    ovn_decs_h5, ovn_diag_h5 = _make_decisions(ovn_scorable, rhythm_h=H, strategy_keys=live_keys)
    ovn_daily_h5, ovn_det_h5 = replay_books(
        ovn_decs_h5, cal, "20261204", {k: P1_STRATEGY_SPECS[k] for k in live_keys},
        h=H, quotes_override=quotes_cache, return_details=True,
    )
    res_w2_ovn_h5 = summarize_window_metrics(
        ovn_daily_h5, live_keys, replay_details=ovn_det_h5, nw_lag=3
    )

    ovn_decs_h1, _ = _make_decisions(ovn_scorable, rhythm_h=1, strategy_keys=live_keys)
    ovn_daily_h1, ovn_det_h1 = replay_books(
        ovn_decs_h1, cal, "20261204", {k: P1_STRATEGY_SPECS[k] for k in live_keys},
        h=1, quotes_override=quotes_cache, return_details=True,
    )
    res_w2_ovn_h1 = summarize_window_metrics(
        ovn_daily_h1, live_keys, replay_details=ovn_det_h1, nw_lag=3
    )

    # ------------------------------------------------------------------
    # Window 2B: Exact Live v2 + overnight_v1 Overlap Window (2026-11-26 .. 2026-12-04, 7 stored v2 sessions)
    # Both H=5 staggered (matched dates 2026-12-03..2026-12-04 + subbook cohorts) and H=1 daily (6 execution days)
    # ------------------------------------------------------------------
    v2_dates = sorted(
        p.stem.split("_")[2]
        for p in (ws / "factor_factory/data/forward_shadow/v2/scores").glob("v2_scores_*.parquet")
    )
    v2_decs_h5, v2_diag_h5 = _make_decisions(v2_dates, rhythm_h=H, strategy_keys=live_keys)
    v2_daily_h5, v2_det_h5 = replay_books(
        v2_decs_h5, cal, "20261204", {k: P1_STRATEGY_SPECS[k] for k in live_keys},
        h=H, quotes_override=quotes_cache, return_details=True,
    )
    res_w2_v2_h5 = summarize_window_metrics(
        v2_daily_h5, live_keys, replay_details=v2_det_h5, nw_lag=1
    )

    v2_decs_h1, _ = _make_decisions(v2_dates, rhythm_h=1, strategy_keys=live_keys)
    v2_daily_h1, v2_det_h1 = replay_books(
        v2_decs_h1, cal, "20261204", {k: P1_STRATEGY_SPECS[k] for k in live_keys},
        h=1, quotes_override=quotes_cache, return_details=True,
    )
    res_w2_v2_h1 = summarize_window_metrics(
        v2_daily_h1, live_keys, replay_details=v2_det_h1, nw_lag=2
    )

    # Verify exact match of B0_profitable_top25 in Window 2B (H=5) against stored v2/daily.parquet!
    v2_prod_daily = pd.read_parquet(ws / "factor_factory/data/forward_shadow/v2/daily.parquet")
    v2_prod_p = v2_prod_daily[v2_prod_daily["book"] == "core7p_profitable_top25"].set_index("date")["ret_9.6bp"]
    b0_w2_p = v2_daily_h5[v2_daily_h5["book"] == "B0_profitable_top25"].set_index("date")["ret_9.6bp"]
    common_v2_d = v2_prod_p.index.intersection(b0_w2_p.index)
    v2_baseline_max_diff = float(np.max(np.abs(v2_prod_p.loc[common_v2_d] - b0_w2_p.loc[common_v2_d]))) if len(common_v2_d) else None

    payload = {
        "schema": "core7p_p1_challenger_eval_v1",
        "generated_at": datetime.now(TZ).isoformat(),
        "mandate": "strict ^(60\\d{4}\\.SH|00\\d{4}\\.SZ|30\\d{4}\\.SZ)$ via mandate_guard.py",
        "zero_parameter_tuning": True,
        "fixed_parameters": {
            "size": SIZE,
            "hold_rank": HOLD_RANK,
            "sw1_cap": CAP,
            "rebalance_h": H,
            "max_buy_gap": MAX_BUY_GAP,
            "garp_roe_min": GARP_ROE_MIN,
            "daily_tail_quantile": DAILY_TAIL_QUANTILE,
            "costs_one_way": SIDES,
        },
        "timings_sec": {
            "cache_init": round(t_init - t0, 2),
            "cross_section_scoring": round(t_scored - t_init, 2),
            "total": round(time.time() - t0, 2),
            "n_unique_cross_sections_scored": len(all_score_dates),
            "skipped_missing_daily_basic_dates": ovn_skipped,
        },
        "parity_vs_core7p_native_scorer": parity_checks,
        "v2_ledger_exact_reproduction_check": {
            "matched_dates": list(common_v2_d),
            "max_abs_ret_diff_9_6bp": v2_baseline_max_diff,
        },
        "reporting_separation_note": (
            "Live 5m overnight_v1 signals (2026-11-16..2026-12-04, 15 official sessions) and Historical "
            "daily-bar tail-risk proxy (< 2026-11-16, bottom 5% direction-aligned -clv_d & -abn_turn_d) "
            "are strictly separated across windows with zero conflation."
        ),
        "windows": {
            "W1A_full_1y_weekly_rebalance_20251201_20261204": {
                "description": "50 weekly (5-session) rebalances across 2025-12-01..2026-12-04 settled daily (245 days); C_garp_avoid_open3pct applies real causal overnight_v1 ONLY on the 3 rebalances >= 2026-11-16 (0 historical proxies used), so full-year C vs L3 reflects L2 open-gap cap across 50 rebalances + L1 on 3 rebalances",
                "n_rebalances": len(w1_reb_dates),
                "diagnostics": w1_diag,
                "metrics": res_w1_full_year,
            },
            "W1B_historical_only_pre_overnight_20251201_20261113": {
                "description": "Strictly historical window prior to overnight_v1 launch (2025-12-01..2026-11-13); evaluates L1_daily_tail_proxy_q05, L2, and L3 separately from live 5m signals",
                "n_rebalances": len(hist_reb_dates),
                "diagnostics": hist_diag,
                "metrics": res_hist_only,
            },
            "W1C_all_24_v1_scores_sessions_staggered_h5_20261014_20261204": {
                "description": "All 24 forward_shadow_v1 score sessions (2026-10-14..2026-12-04) with H=5 staggered subbooks",
                "n_signal_sessions": len(v1_dates),
                "diagnostics": v1_diag,
                "metrics": res_v1_window,
            },
            "W2A_live_overnight_v1_overlap_20261116_20261204_staggered_h5": {
                "description": "Exact Live overnight_v1 Window (2026-11-16..2026-12-04, 15 official 14:47 CST signals), H=5 staggered subbooks (all-5-live matched window)",
                "n_signal_sessions": len(ovn_dates),
                "diagnostics": ovn_diag_h5,
                "metrics": res_w2_ovn_h5,
            },
            "W2A_live_overnight_v1_overlap_20261116_20261204_daily_h1": {
                "description": "Exact Live overnight_v1 Window (2026-11-16..2026-12-04), H=1 daily rebalance isolating direct T+1 impact across all 14 matured execution sessions",
                "n_signal_sessions": len(ovn_dates),
                "metrics": res_w2_ovn_h1,
            },
            "W2B_live_v2_overlap_20261126_20261204_staggered_h5": {
                "description": "Exact Live v2 + overnight_v1 Overlap Window (2026-11-26..2026-12-04, 7 stored v2 score sessions), H=5 staggered subbooks",
                "n_signal_sessions": len(v2_dates),
                "diagnostics": v2_diag_h5,
                "metrics": res_w2_v2_h5,
            },
            "W2B_live_v2_overlap_20261126_20261204_daily_h1": {
                "description": "Exact Live v2 + overnight_v1 Overlap Window (2026-11-26..2026-12-04), H=1 single-book across all 6 execution sessions",
                "n_signal_sessions": len(v2_dates),
                "metrics": res_w2_v2_h1,
            },
        },
    }
    _write_json_atomic(out_path, payload)
    return payload


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Core7P P1 causal backtest & enhancements evaluation")
    ap.add_argument(
        "--out",
        default=str(ROOT / "outputs/p1_challenger_eval_20261206.json"),
        help="Output JSON path (must be inside gitignored factor_factory/outputs/)",
    )
    ap.add_argument("--ws", default=str(ROOT.parent))
    args = ap.parse_args(argv)
    out_p = Path(args.out).resolve()
    # Hard safety guard: never create outputs/offense_v0/raw/
    if "offense_v0/raw" in str(out_p):
        raise SystemExit("Refusing to write under factor_factory/outputs/offense_v0/raw/")
    res = run_empirical_eval(Path(args.ws), out_p)
    print(json.dumps({
        "status": "ok",
        "out": str(out_p),
        "timings_sec": res["timings_sec"],
        "parity": res["parity_vs_core7p_native_scorer"],
        "v2_repro": res["v2_ledger_exact_reproduction_check"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

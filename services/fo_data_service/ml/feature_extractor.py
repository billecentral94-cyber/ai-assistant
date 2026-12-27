"""
Quantitative Feature Extraction Engine for F&O Analytics.
Constructs point-in-time tabular feature vectors for ML regime classification and directional trade setups.
Prevents lookahead bias by strictly anchoring calculations to T <= current_timestamp.
"""

import logging
from datetime import datetime
from typing import Dict, Any, List, Optional
import pandas as pd
import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from db.connection import get_db_session, get_engine
from db.models import (
    AnalyticsPCR,
    AnalyticsFuturesBuildup,
    AnalyticsIV,
    AnalyticsOIWall,
    AnalyticsMaxPain,
    FuturesSnapshot,
)

logger = logging.getLogger(__name__)

FEATURE_NAMES = [
    # 1. PCR & Sentiment dynamics
    "overall_pcr",
    "atm_pcr",
    "pcr_change_prev",
    "sentiment_zone_encoded",     # -1 (overbought/bearish), 0 (neutral), +1 (oversold/bullish)

    # 2. IV & Volatility skew
    "atm_iv",
    "iv_percentile",
    "iv_skew",
    "iv_regime_encoded",          # 0 (cheap), 1 (normal), 2 (elevated)

    # 3. Max Pain & Distance
    "dist_from_max_pain_pct",     # (spot - max_pain) / spot * 100
    "spot_above_max_pain",        # 1.0 if spot >= max_pain else 0.0

    # 4. OI Wall Proximity & Skew
    "dist_to_top_call_wall_pts",  # CE strike - spot
    "dist_to_top_put_wall_pts",   # spot - PE strike
    "call_put_wall_spread",       # CE strike - PE strike
    "oi_wall_bias",               # (top_put_oi - top_call_oi) / (top_put_oi + top_call_oi + 1e-5)

    # 5. Price & Futures Momentum
    "dist_from_vwap_ratio",       # (spot - midpoint) / (rolling_range + 1e-5)
    "rolling_range_pts",          # high - low of last 2 bars
    "is_chop_regime",             # 1.0 if rolling_range < threshold else 0.0
    "buildup_encoded",            # 2 (Long Buildup), 1 (Short Covering), -1 (Long Unwinding), -2 (Short Buildup), 0 (Neutral)
    "buildup_confidence",         # 0.0 to 100.0

    # 6. Intraday Location
    "session_time_norm",          # Minutes from 09:15 divided by 375 (0.0 to 1.0)
]


def encode_sentiment(zone: str) -> float:
    z = str(zone).lower()
    if "oversold" in z or "bullish" in z:
        return 1.0
    elif "overbought" in z or "bearish" in z:
        return -1.0
    return 0.0


def encode_iv_regime(regime: str) -> float:
    r = str(regime).lower()
    if "cheap" in r:
        return 0.0
    elif "elevated" in r:
        return 2.0
    return 1.0


def encode_buildup(b_type: str) -> float:
    b = str(b_type).lower()
    if "long buildup" in b:
        return 2.0
    elif "short covering" in b:
        return 1.0
    elif "long unwinding" in b:
        return -1.0
    elif "short buildup" in b:
        return -2.0
    return 0.0


def extract_features_from_snapshot(
    underlying: str,
    captured_at: datetime,
    analytics_dict: Dict[str, Any],
    market_context: Dict[str, Any],
    prev_pcr: Optional[float] = None
) -> Dict[str, float]:
    """
    Constructs a clean 20-variable feature dictionary for live bar evaluation.
    """
    spot = float(analytics_dict.get("spot_price", 0.0) or market_context.get("spot_price", 0.0))
    pcr_data = analytics_dict.get("pcr_data", {})
    iv_data = analytics_dict.get("iv_data", {})
    mp_data = analytics_dict.get("max_pain_data", {})
    buildup_data = analytics_dict.get("buildup_data", {})
    oi_walls = analytics_dict.get("oi_walls", [])

    # PCR metrics
    overall_pcr = float(pcr_data.get("overall_pcr", 1.0))
    atm_pcr = float(pcr_data.get("atm_pcr", 1.0))
    pcr_change = (overall_pcr - prev_pcr) if prev_pcr is not None else 0.0
    sentiment_zone = pcr_data.get("sentiment_zone", "neutral")

    # IV metrics
    atm_iv = float(iv_data.get("atm_iv", 15.0))
    iv_pctile = float(iv_data.get("iv_percentile", 50.0))
    iv_skew = float(iv_data.get("iv_skew", 0.0))
    iv_regime = iv_data.get("iv_regime", "normal")

    # Max Pain
    max_pain = float(mp_data.get("max_pain_strike", spot))
    dist_mp_pct = ((spot - max_pain) / spot * 100.0) if spot > 0 else 0.0
    spot_above_mp = 1.0 if spot >= max_pain else 0.0

    # OI Walls
    ce_walls = [w for w in oi_walls if w.get("option_type") == "CE"]
    pe_walls = [w for w in oi_walls if w.get("option_type") == "PE"]

    top_ce_strike = float(ce_walls[0]["strike"]) if ce_walls else (spot + 200.0)
    top_pe_strike = float(pe_walls[0]["strike"]) if pe_walls else (spot - 200.0)
    top_ce_oi = float(ce_walls[0].get("oi", 1.0)) if ce_walls else 1.0
    top_pe_oi = float(pe_walls[0].get("oi", 1.0)) if pe_walls else 1.0

    dist_ce = top_ce_strike - spot
    dist_pe = spot - top_pe_strike
    wall_spread = max(top_ce_strike - top_pe_strike, 1.0)
    oi_bias = (top_pe_oi - top_ce_oi) / (top_pe_oi + top_ce_oi + 1e-5)

    # Market Context & Momentum
    rolling_range = float(market_context.get("rolling_range", 0.0))
    session_high = float(market_context.get("session_high", spot))
    session_low = float(market_context.get("session_low", spot))
    session_mid = (session_high + session_low) / 2.0 if (session_high + session_low) > 0 else spot
    dist_vwap_ratio = ((spot - session_mid) / (rolling_range + 1e-5)) if rolling_range > 0 else 0.0

    chop_threshold = 40.0 if underlying.upper() == "NIFTY" else 80.0
    is_chop = 1.0 if (rolling_range > 0 and rolling_range < chop_threshold) else 0.0

    # Buildup
    b_type = buildup_data.get("buildup_type", "Neutral")
    b_conf = float(buildup_data.get("confidence_pct", 50.0))

    # Time normalization (09:15 to 15:30 = 375 minutes)
    c_time = captured_at.time() if hasattr(captured_at, "time") else datetime.now().time()
    mins_from_start = max(0, (c_time.hour * 60 + c_time.minute) - (9 * 60 + 15))
    session_time_norm = min(1.0, mins_from_start / 375.0)

    return {
        "overall_pcr": overall_pcr,
        "atm_pcr": atm_pcr,
        "pcr_change_prev": round(pcr_change, 4),
        "sentiment_zone_encoded": encode_sentiment(sentiment_zone),
        "atm_iv": atm_iv,
        "iv_percentile": iv_pctile,
        "iv_skew": iv_skew,
        "iv_regime_encoded": encode_iv_regime(iv_regime),
        "dist_from_max_pain_pct": round(dist_mp_pct, 4),
        "spot_above_max_pain": spot_above_mp,
        "dist_to_top_call_wall_pts": round(dist_ce, 2),
        "dist_to_top_put_wall_pts": round(dist_pe, 2),
        "call_put_wall_spread": round(wall_spread, 2),
        "oi_wall_bias": round(oi_bias, 4),
        "dist_from_vwap_ratio": round(dist_vwap_ratio, 4),
        "rolling_range_pts": round(rolling_range, 2),
        "is_chop_regime": is_chop,
        "buildup_encoded": encode_buildup(b_type),
        "buildup_confidence": b_conf,
        "session_time_norm": round(session_time_norm, 4),
    }


def build_historical_dataset(underlying: str = "BANKNIFTY", lookahead_bars: int = 2) -> pd.DataFrame:
    """
    Extracts time-aligned 15-minute market-hours historical snapshots and generates
    same-day forward-looking target classes without overnight or duplicate-tick distortion:
      Class 0: CHOP / FLAT (next N bars absolute return < hurdle)
      Class 1: BULLISH_EXPANSION (next N bars spot gain >= hurdle)
      Class 2: BEARISH_EXPANSION (next N bars spot drop <= -hurdle)
    """
    engine = get_engine()
    sym = underlying.upper()
    logger.info(f"Building ML training dataset for {sym} from historical DB records...")

    query = text("""
        SELECT 
            p.captured_at,
            p.overall_pcr,
            p.atm_pcr,
            p.sentiment_zone,
            iv.atm_iv,
            iv.iv_percentile,
            iv.iv_skew,
            iv.iv_regime,
            mp.max_pain_strike,
            mp.spot_price,
            fb.buildup_type,
            fb.confidence_pct AS buildup_confidence
        FROM analytics_pcr p
        JOIN analytics_iv iv
            ON iv.underlying = p.underlying AND iv.captured_at = p.captured_at
        JOIN analytics_max_pain mp
            ON mp.underlying = p.underlying AND mp.captured_at = p.captured_at
        LEFT JOIN analytics_futures_buildup fb
            ON fb.underlying = p.underlying AND fb.captured_at = p.captured_at
        WHERE p.underlying = :sym
        ORDER BY p.captured_at ASC
    """)

    walls_query = text("""
        SELECT captured_at, option_type, strike, oi
        FROM analytics_oi_walls
        WHERE underlying = :sym AND wall_rank = 1
    """)

    with engine.connect() as conn:
        df = pd.read_sql(query, conn, params={"sym": sym})
        walls_df = pd.read_sql(walls_query, conn, params={"sym": sym})

    if df.empty:
        logger.warning(f"No records found for {sym}.")
        return pd.DataFrame()

    df["raw_captured_at"] = df["captured_at"]
    df["captured_at"] = pd.to_datetime(df["captured_at"])
    # Postgres timestamptz returns UTC-aware datetimes; convert to IST before market-hours filtering.
    if df["captured_at"].dt.tz is not None:
        df["captured_at"] = df["captured_at"].dt.tz_convert("Asia/Kolkata")
    df = df.drop_duplicates(subset=["captured_at"]).sort_values("captured_at").reset_index(drop=True)

    # Filter strictly to NSE market hours (09:15 - 15:30 IST) and deduplicate into 15-min bars
    mins_of_day = df["captured_at"].dt.hour * 60 + df["captured_at"].dt.minute
    df = df[(mins_of_day >= 9 * 60 + 15) & (mins_of_day <= 15 * 60 + 30)].copy()
    if df.empty:
        logger.warning(f"No market-hours records found for {sym}.")
        return pd.DataFrame()

    df["bar_bucket"] = df["captured_at"].dt.floor("15min")
    df = df.groupby("bar_bucket", as_index=False).last().sort_values("bar_bucket").reset_index(drop=True)
    df["trade_date"] = df["bar_bucket"].dt.date

    # Merge rank-1 CE and PE OI walls in pandas using raw_captured_at for instant lookup
    if not walls_df.empty:
        ce_df = (
            walls_df[walls_df["option_type"] == "CE"][["captured_at", "strike", "oi"]]
            .drop_duplicates(subset=["captured_at"])
            .rename(columns={"captured_at": "raw_captured_at", "strike": "top_ce_strike", "oi": "top_ce_oi"})
        )
        pe_df = (
            walls_df[walls_df["option_type"] == "PE"][["captured_at", "strike", "oi"]]
            .drop_duplicates(subset=["captured_at"])
            .rename(columns={"captured_at": "raw_captured_at", "strike": "top_pe_strike", "oi": "top_pe_oi"})
        )
        df = df.merge(ce_df, on="raw_captured_at", how="left").merge(pe_df, on="raw_captured_at", how="left")
    else:
        df["top_ce_strike"] = np.nan
        df["top_ce_oi"] = np.nan
        df["top_pe_strike"] = np.nan
        df["top_pe_oi"] = np.nan

    # Compute derived features strictly within each trading day (no cross-day bleeding)
    df["pcr_change_prev"] = df.groupby("trade_date")["overall_pcr"].diff().fillna(0.0)
    df["sentiment_zone_encoded"] = df["sentiment_zone"].apply(encode_sentiment)
    df["iv_regime_encoded"] = df["iv_regime"].apply(encode_iv_regime)
    df["buildup_encoded"] = df["buildup_type"].apply(encode_buildup)
    df["buildup_confidence"] = df["buildup_confidence"].fillna(50.0).astype(float)
    df["dist_from_max_pain_pct"] = (
        (df["spot_price"] - df["max_pain_strike"]) / (df["spot_price"] + 1e-5) * 100.0
    )
    df["spot_above_max_pain"] = (df["spot_price"] >= df["max_pain_strike"]).astype(float)

    # Real OI wall features matching live extract_features_from_snapshot
    top_ce_strike = df["top_ce_strike"].fillna(df["spot_price"] + 200.0).astype(float)
    top_pe_strike = df["top_pe_strike"].fillna(df["spot_price"] - 200.0).astype(float)
    top_ce_oi = df["top_ce_oi"].fillna(1.0).astype(float)
    top_pe_oi = df["top_pe_oi"].fillna(1.0).astype(float)

    df["dist_to_top_call_wall_pts"] = (top_ce_strike - df["spot_price"]).round(2)
    df["dist_to_top_put_wall_pts"] = (df["spot_price"] - top_pe_strike).round(2)
    df["call_put_wall_spread"] = (top_ce_strike - top_pe_strike).clip(lower=1.0).round(2)
    df["oi_wall_bias"] = ((top_pe_oi - top_ce_oi) / (top_pe_oi + top_ce_oi + 1e-5)).round(4)

    # Intraday session midpoint & rolling 30-min range per trading day
    df["session_high"] = df.groupby("trade_date")["spot_price"].cummax()
    df["session_low"] = df.groupby("trade_date")["spot_price"].cummin()
    session_mid = (df["session_high"] + df["session_low"]) / 2.0

    df["rolling_range_pts"] = (
        df.groupby("trade_date")["spot_price"]
        .transform(lambda s: s.rolling(window=2, min_periods=1).max() - s.rolling(window=2, min_periods=1).min())
        .fillna(0.0)
        .round(2)
    )
    chop_thresh = 40.0 if sym == "NIFTY" else 80.0
    df["is_chop_regime"] = ((df["rolling_range_pts"] > 0) & (df["rolling_range_pts"] < chop_thresh)).astype(float)
    df["dist_from_vwap_ratio"] = np.where(
        df["rolling_range_pts"] > 0,
        ((df["spot_price"] - session_mid) / (df["rolling_range_pts"] + 1e-5)).round(4),
        0.0
    )

    # Time normalization (09:15 to 15:30 = 375 minutes)
    df["session_time_norm"] = df["captured_at"].apply(
        lambda dt: round(min(1.0, max(0.0, ((dt.hour * 60 + dt.minute) - (9 * 60 + 15)) / 375.0)), 4)
    )

    # Forward-looking same-day labels (strictly bounded by elapsed wall-clock time)
    step = 50.0 if sym == "NIFTY" else 100.0
    hurdle = step * 0.40  # ~20 pts for NIFTY, ~40 pts for BANKNIFTY over lookahead horizon

    df["future_spot"] = df.groupby("trade_date")["spot_price"].shift(-lookahead_bars)
    df["future_bucket"] = df.groupby("trade_date")["bar_bucket"].shift(-lookahead_bars)
    max_gap = pd.Timedelta(minutes=15 * lookahead_bars + 15)
    valid_horizon = (df["future_bucket"] - df["bar_bucket"]) <= max_gap

    df["spot_change_future"] = np.where(valid_horizon, df["future_spot"] - df["spot_price"], np.nan)

    def assign_label(change):
        if np.isnan(change):
            return np.nan
        if change >= hurdle:
            return 1  # Bullish expansion
        elif change <= -hurdle:
            return 2  # Bearish expansion
        return 0      # Chop / Flat

    df["target_regime"] = df["spot_change_future"].apply(assign_label)
    df = df.dropna(subset=["target_regime"]).reset_index(drop=True)
    df["target_regime"] = df["target_regime"].astype(int)

    logger.info(f"Dataset compiled: {len(df)} 15-min bars for {sym}.")
    logger.info(f"Class distribution: {df['target_regime'].value_counts().to_dict()}")

    return df

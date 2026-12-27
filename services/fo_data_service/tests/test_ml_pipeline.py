"""Tests for ML feature extraction parity, walk-forward training, and quality-gated inference."""

from datetime import datetime
import pytz
import numpy as np
import pandas as pd

from ml.feature_extractor import FEATURE_NAMES, extract_features_from_snapshot
from ml.model_trainer import RegimeModelTrainer
from strategy.risk_manager import RiskManager
from strategy.signal_generator import SignalGenerator

IST = pytz.timezone("Asia/Kolkata")


def test_snapshot_feature_vector_matches_schema():
    ts = datetime(2026, 12, 7, 11, 0, tzinfo=IST)
    analytics = {
        "spot_price": 25800.0,
        "pcr_data": {"overall_pcr": 1.15, "atm_pcr": 1.05, "sentiment_zone": "neutral"},
        "iv_data": {"atm_iv": 13.5, "iv_percentile": 40.0, "iv_skew": 1.2, "iv_regime": "normal"},
        "max_pain_data": {"max_pain_strike": 25750.0},
        "buildup_data": {"buildup_type": "Long Buildup", "confidence_pct": 72.0},
        "oi_walls": [
            {"option_type": "CE", "strike": 26000.0, "oi": 1500000},
            {"option_type": "PE", "strike": 25600.0, "oi": 2200000},
        ],
    }
    ctx = {"rolling_range": 65.0, "session_high": 25840.0, "session_low": 25720.0}
    feats = extract_features_from_snapshot("NIFTY", ts, analytics, ctx, prev_pcr=1.10)
    assert set(feats.keys()) == set(FEATURE_NAMES)
    assert feats["dist_to_top_call_wall_pts"] == 200.0
    assert feats["dist_to_top_put_wall_pts"] == 200.0
    assert feats["oi_wall_bias"] > 0


def test_trainer_walk_forward_selects_and_gates_model(tmp_path):
    rng = np.random.default_rng(42)
    n = 180
    df = pd.DataFrame({f: rng.normal(size=n) for f in FEATURE_NAMES})
    # Create clean signal on first feature so model clears CV gate
    df["target_regime"] = np.where(df["overall_pcr"] > 0.4, 1, np.where(df["overall_pcr"] < -0.4, 2, 0))

    trainer = RegimeModelTrainer("NIFTY")
    trainer.model_path = tmp_path / "nifty_model.joblib"
    trainer.metadata_path = tmp_path / "nifty_meta.joblib"

    metrics = trainer.train_walk_forward(df)
    assert trainer.model_path.exists()
    assert trainer.metadata_path.exists()
    assert metrics["selected_model"] in {"lgbm_shallow", "random_forest_d3", "logreg_l2"}
    assert metrics["quality_passed"] is True
    assert metrics["macro_f1"] > 0.5


def test_signal_generator_respects_advisory_vs_veto():
    risk_mgr = RiskManager()
    sig_gen = SignalGenerator(risk_manager=risk_mgr)

    class StubMLEngine:
        def __init__(self, quality_passed: bool):
            self.quality_passed = quality_passed

        def is_ready(self, underlying: str) -> bool:
            return True

        def predict_regime(self, **kwargs):
            return {
                "regime": "CHOP",
                "confidence": 0.72,
                "quality_passed": self.quality_passed,
                "probabilities": {"p_chop": 0.72, "p_bull": 0.18, "p_bear": 0.10},
                "recommendation": "CASH",
            }

    kwargs = dict(
        underlying="NIFTY",
        spot_price=24500.0,
        oi_walls=[{"strike": 24200.0, "option_type": "PE"}, {"strike": 24800.0, "option_type": "CE"}],
        pcr_data={"overall_pcr": 1.25, "sentiment_zone": "neutral"},
        buildup_data={"buildup_type": "Long Buildup"},
        iv_data={"iv_percentile": 35.0, "iv_regime": "normal"},
        max_pain_data={"max_pain_strike": 24300.0},
        account_capital=500000.0,
        market_context={"chop_detected": False, "session_vwap_bias": "ABOVE", "rolling_range": 90.0},
    )

    sig_gen.ml_engine = StubMLEngine(quality_passed=False)
    advisory_sig = sig_gen.generate_signal(**kwargs)
    assert advisory_sig.is_actionable is True
    assert any("[ML ADVISORY]" in c for c in advisory_sig.confluences_triggered)

    sig_gen.ml_engine = StubMLEngine(quality_passed=True)
    veto_sig = sig_gen.generate_signal(**kwargs)
    assert veto_sig.is_actionable is False
    assert any("[ML VETO]" in c for c in veto_sig.confluences_triggered)

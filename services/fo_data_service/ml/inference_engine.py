"""
Phase 3: Real-Time Machine Learning Inference Engine.
Loads saved LightGBM regime classification models and evaluates live market features.
Outputs probabilistic regime assessment:
  P(Chop), P(Bullish Expansion), P(Bearish Expansion)
Applies high-conviction decision logic for directional spread recommendations.
"""

import logging
from pathlib import Path
from typing import Dict, Any, Optional
import joblib
import pandas as pd
import numpy as np

from .feature_extractor import (
    extract_features_from_snapshot,
    FEATURE_NAMES
)

logger = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).resolve().parent / "saved_models"


class MLInferenceEngine:
    """Provides ultra-fast (<5ms) local ML regime inference on live market bars."""

    def __init__(self):
        self.models: Dict[str, Any] = {}
        self.metadata: Dict[str, Any] = {}
        self._load_models()

    def _load_models(self) -> None:
        """Loads trained LightGBM models into memory."""
        for sym in ["BANKNIFTY", "NIFTY"]:
            model_file = MODEL_DIR / f"{sym.lower()}_regime_lgbm.joblib"
            meta_file = MODEL_DIR / f"{sym.lower()}_metadata.joblib"
            if model_file.exists() and meta_file.exists():
                try:
                    self.models[sym] = joblib.load(model_file)
                    self.metadata[sym] = joblib.load(meta_file)
                    logger.info(f"Loaded ML model for {sym} successfully.")
                except Exception as e:
                    logger.warning(f"Failed to load model for {sym}: {e}")

    def is_ready(self, underlying: str) -> bool:
        return underlying.upper() in self.models

    def predict_regime(
        self,
        underlying: str,
        captured_at: Any,
        analytics_dict: Dict[str, Any],
        market_context: Dict[str, Any],
        prev_pcr: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Runs feature extraction and computes probabilistic regime classification.
        Returns:
            regime: 'CHOP' | 'BULLISH_EXPANSION' | 'BEARISH_EXPANSION'
            confidence: float (0.0 to 1.0)
            probabilities: dict with p_chop, p_bull, p_bear
            recommendation: 'CASH' | 'BULL_CALL_SPREAD' | 'BEAR_PUT_SPREAD' | 'IRON_CONDOR'
            feature_vector: dict
        """
        sym = underlying.upper()
        if sym not in self.models:
            return {
                "regime": "NEUTRAL",
                "confidence": 0.0,
                "probabilities": {"p_chop": 1.0, "p_bull": 0.0, "p_bear": 0.0},
                "recommendation": "CASH",
                "reason": "Model not loaded"
            }

        # 1. Extract live feature vector
        features = extract_features_from_snapshot(
            underlying=sym,
            captured_at=captured_at,
            analytics_dict=analytics_dict,
            market_context=market_context,
            prev_pcr=prev_pcr
        )

        # 2. Align features to model expectations
        feature_order = self.metadata[sym].get("features", FEATURE_NAMES)
        feat_df = pd.DataFrame([[features.get(f, 0.0) for f in feature_order]], columns=feature_order)

        # 3. Model Inference (Probabilities for classes [0, 1, 2])
        model = self.models[sym]
        probs = model.predict_proba(feat_df)[0]
        p_chop = float(probs[0])
        p_bull = float(probs[1]) if len(probs) > 1 else 0.0
        p_bear = float(probs[2]) if len(probs) > 2 else 0.0

        # 4. Probabilistic Regime Verdict
        # Thresholds:
        # Require strong conviction (>60%) to initiate directional debit spreads
        if p_bull >= 0.60 and p_bull > p_chop and p_bull > p_bear:
            regime = "BULLISH_EXPANSION"
            conf = p_bull
            rec = "BULL_CALL_SPREAD"
        elif p_bear >= 0.60 and p_bear > p_chop and p_bear > p_bull:
            regime = "BEARISH_EXPANSION"
            conf = p_bear
            rec = "BEAR_PUT_SPREAD"
        elif p_chop >= 0.50:
            regime = "CHOP"
            conf = p_chop
            # If IV is elevated, credit spread / condor is acceptable; otherwise stay in cash
            iv_regime = analytics_dict.get("iv_data", {}).get("iv_regime", "normal")
            rec = "IRON_CONDOR" if "elevated" in str(iv_regime).lower() else "CASH"
        else:
            regime = "UNCERTAIN"
            conf = max(p_chop, p_bull, p_bear)
            rec = "CASH"

        meta = self.metadata[sym]
        quality_passed = bool(meta.get("quality_passed", meta.get("metrics", {}).get("quality_passed", True)))

        return {
            "regime": regime,
            "confidence": round(conf, 4),
            "quality_passed": quality_passed,
            "probabilities": {
                "p_chop": round(p_chop, 4),
                "p_bull": round(p_bull, 4),
                "p_bear": round(p_bear, 4),
            },
            "recommendation": rec,
            "top_features_sample": {
                "overall_pcr": features.get("overall_pcr"),
                "dist_mp_pct": features.get("dist_from_max_pain_pct"),
                "rolling_range": features.get("rolling_range_pts"),
                "is_chop": features.get("is_chop_regime")
            }
        }

"""
Phase 2: Regularized Walk-Forward Regime Model Trainer.
Trains multi-class market regime classifier:
  Class 0: CHOP / RANGE_BOUND (low directional expectation, favor credit spreads or cash)
  Class 1: BULLISH_EXPANSION (high upward directional probability, favor bull call spreads)
  Class 2: BEARISH_EXPANSION (high downward directional probability, favor bear put spreads)

Enforces strict TimeSeriesSplit cross-validation + chronological holdout evaluation
(no shuffle, no lookahead leakage) and selects the best generalizing regularized model.
"""

import joblib
import logging
from pathlib import Path
from typing import Dict, Any
import pandas as pd
import numpy as np
import lightgbm as lgb
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import classification_report, accuracy_score, f1_score

from .feature_extractor import build_historical_dataset, FEATURE_NAMES

logger = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).resolve().parent / "saved_models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MIN_QUALITY_MACRO_F1 = 0.35


class RegimeModelTrainer:
    """Trains and persists probabilistic regime classification models."""

    def __init__(self, underlying: str = "BANKNIFTY"):
        self.underlying = underlying.upper()
        self.model_path = MODEL_DIR / f"{self.underlying.lower()}_regime_lgbm.joblib"
        self.metadata_path = MODEL_DIR / f"{self.underlying.lower()}_metadata.joblib"

    @staticmethod
    def _candidate_factories():
        return {
            "lgbm_shallow": lambda: lgb.LGBMClassifier(
                n_estimators=70,
                learning_rate=0.03,
                max_depth=2,
                num_leaves=4,
                min_child_samples=15,
                reg_alpha=1.0,
                reg_lambda=2.0,
                subsample=0.8,
                colsample_bytree=0.75,
                class_weight="balanced",
                objective="multiclass",
                num_class=3,
                random_state=42,
                verbosity=-1,
            ),
            "random_forest_d3": lambda: RandomForestClassifier(
                n_estimators=150,
                max_depth=3,
                min_samples_leaf=12,
                class_weight="balanced",
                random_state=42,
            ),
            "logreg_l2": lambda: make_pipeline(
                StandardScaler(),
                LogisticRegression(
                    max_iter=1000,
                    class_weight="balanced",
                    C=0.05,
                    random_state=42,
                ),
            ),
        }

    @staticmethod
    def _extract_feature_importances(model, feature_names) -> list:
        if hasattr(model, "feature_importances_"):
            scores = model.feature_importances_
        elif hasattr(model, "named_steps") and "logisticregression" in model.named_steps:
            coefs = model.named_steps["logisticregression"].coef_
            scores = np.mean(np.abs(coefs), axis=0)
        else:
            scores = np.zeros(len(feature_names))

        imp_df = pd.DataFrame({
            "feature": feature_names,
            "importance": np.round(scores, 4),
        }).sort_values(by="importance", ascending=False)
        return imp_df.head(6).to_dict(orient="records")

    def train_walk_forward(self, df: pd.DataFrame, train_ratio: float = 0.80) -> Dict[str, Any]:
        """
        Executes TimeSeriesSplit model selection on the training partition,
        evaluates strictly on the chronological holdout, and refits on full data.
        """
        available_features = [f for f in FEATURE_NAMES if f in df.columns]
        logger.info(f"Using {len(available_features)} active quantitative features: {available_features}")

        X = df[available_features].fillna(0.0)
        y = df["target_regime"].astype(int)

        split_idx = int(len(df) * train_ratio)
        X_train, X_test = X.iloc[:split_idx], X.iloc[split_idx:]
        y_train, y_test = y.iloc[:split_idx], y.iloc[split_idx:]

        # Expanding TimeSeriesSplit CV inside training partition to pick non-overfitting family
        n_splits = min(4, max(2, len(X_train) // 50))
        tscv = TimeSeriesSplit(n_splits=n_splits)
        factories = self._candidate_factories()

        best_name = "lgbm_shallow"
        best_cv_f1 = -1.0
        cv_scores = {}

        for name, factory in factories.items():
            fold_f1s = []
            for tr_idx, val_idx in tscv.split(X_train):
                y_tr_fold = y_train.iloc[tr_idx]
                if len(np.unique(y_tr_fold)) < 3:
                    continue
                cand = factory()
                cand.fit(X_train.iloc[tr_idx], y_tr_fold)
                pred_val = cand.predict(X_train.iloc[val_idx])
                fold_f1s.append(f1_score(y_train.iloc[val_idx], pred_val, average="macro", zero_division=0))

            mean_f1 = float(np.mean(fold_f1s)) if fold_f1s else 0.0
            cv_scores[name] = round(mean_f1, 4)
            if mean_f1 > best_cv_f1:
                best_cv_f1 = mean_f1
                best_name = name

        # Fit winning family on training split and measure strict out-of-sample holdout
        holdout_model = factories[best_name]()
        holdout_model.fit(X_train, y_train)
        y_pred = holdout_model.predict(X_test)

        acc = accuracy_score(y_test, y_pred)
        report = classification_report(y_test, y_pred, output_dict=True, zero_division=0)
        holdout_macro_f1 = round(report["macro avg"]["f1-score"], 4)
        quality_passed = bool(max(best_cv_f1, holdout_macro_f1) >= MIN_QUALITY_MACRO_F1 and best_cv_f1 >= 0.30)

        # Refit winning model on all clean bars for live inference
        final_model = factories[best_name]()
        final_model.fit(X, y)

        metrics = {
            "selected_model": best_name,
            "cv_macro_f1": round(best_cv_f1, 4),
            "cv_scores": cv_scores,
            "accuracy": round(acc, 4),
            "macro_precision": round(report["macro avg"]["precision"], 4),
            "macro_recall": round(report["macro avg"]["recall"], 4),
            "macro_f1": holdout_macro_f1,
            "quality_passed": quality_passed,
            "training_rows": int(len(df)),
            "top_features": self._extract_feature_importances(final_model, available_features),
        }

        joblib.dump(final_model, self.model_path)
        joblib.dump({
            "underlying": self.underlying,
            "features": available_features,
            "metrics": metrics,
            "quality_passed": quality_passed,
            "trained_at": pd.Timestamp.now().isoformat(),
        }, self.metadata_path)

        logger.info(
            f"Model saved to {self.model_path} ({best_name}, cv_f1={metrics['cv_macro_f1']}, "
            f"holdout_f1={holdout_macro_f1}, quality_passed={quality_passed})"
        )
        return metrics


def train_all_models() -> Dict[str, Any]:
    """Trains models for both Bank Nifty and Nifty."""
    results: Dict[str, Any] = {}
    for sym in ["BANKNIFTY", "NIFTY"]:
        df = build_historical_dataset(sym, lookahead_bars=2)
        if not df.empty and len(df) >= 100:
            trainer = RegimeModelTrainer(sym)
            res = trainer.train_walk_forward(df)
            results[sym] = res
            print(f"\n--- {sym} MODEL PERFORMANCE ({res['selected_model']}) ---")
            print(
                f"Rows: {res['training_rows']} | CV Macro F1: {res['cv_macro_f1']:.3f} | "
                f"Holdout Acc: {res['accuracy']*100:.1f}% | Holdout Macro F1: {res['macro_f1']:.3f} | "
                f"Quality Gate: {'PASS' if res['quality_passed'] else 'ADVISORY_ONLY'}"
            )
            print("Top Driving Features:")
            for feat in res["top_features"]:
                print(f"  - {feat['feature']}: {feat['importance']}")
        else:
            print(f"Insufficient data to train {sym}")
    return results


if __name__ == "__main__":
    train_all_models()

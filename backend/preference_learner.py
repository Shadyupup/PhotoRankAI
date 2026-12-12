"""
PhotoRank AI v2.0 — Local Personal Aesthetic Preference Flywheel
Learns a lightweight L2-regularized Ridge Regression preference head directly on
768-D SigLIP2 embeddings from the photographer's own picks, rejections, and star ratings.
Pure NumPy, zero cloud uploads, sub-millisecond inference, resistant to small-sample overfitting.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

MIN_FEEDBACK_SAMPLES = 4


def _label_from_photo(photo: Dict[str, Any]) -> Optional[float]:
    """
    Convert user curation signals into a supervised target in [-1.0, +1.0].
    Returns None if the photo has no explicit human feedback yet.
    """
    pick = photo.get("pick_status") or "unflagged"
    rating = int(photo.get("rating") or 0)

    if rating >= 1:
        # 1->-1.0, 2->-0.5, 3->0.0, 4->+0.6, 5->+1.0
        mapping = {1: -1.0, 2: -0.5, 3: 0.0, 4: 0.6, 5: 1.0}
        val = mapping.get(rating, 0.0)
        if pick == "picked":
            val = max(val, 0.75)
        elif pick == "rejected":
            val = min(val, -0.75)
        return val

    if pick == "picked":
        return 1.0
    if pick == "rejected":
        return -1.0
    return None


def train_preference_head(
    photos_with_embeddings: List[Dict[str, Any]],
    l2_lambda: float = 2.5,
) -> Dict[str, Any]:
    """
    Fit closed-form dual Ridge Regression on normalized SigLIP2 embeddings:
      alpha = (K + lambda * I)^(-1) * y,  w = X^T * alpha
    Dual form is O(N^3) where N is labeled photos (typically 10-500), far faster & cleaner than D^3.
    """
    X_list: List[np.ndarray] = []
    y_list: List[float] = []
    pos_count = 0
    neg_count = 0

    for p in photos_with_embeddings:
        emb = p.get("embedding")
        if not emb:
            continue
        label = _label_from_photo(p)
        if label is None:
            continue
        vec = np.asarray(emb, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm <= 1e-6:
            continue
        X_list.append(vec / norm)
        y_list.append(float(label))
        if label > 0:
            pos_count += 1
        elif label < 0:
            neg_count += 1

    n = len(X_list)
    if n < MIN_FEEDBACK_SAMPLES:
        return {
            "trained": False,
            "reason": f"Need at least {MIN_FEEDBACK_SAMPLES} labeled photos (picked/rejected/rated); currently have {n}.",
            "sample_count": n,
            "positive_count": pos_count,
            "negative_count": neg_count,
        }

    if pos_count == 0 or neg_count == 0:
        return {
            "trained": False,
            "reason": "Need both positive (picked / 4-5★) and negative (rejected / 1-2★) examples to learn contrast.",
            "sample_count": n,
            "positive_count": pos_count,
            "negative_count": neg_count,
        }

    X = np.vstack(X_list).astype(np.float64)  # [N, D]
    y = np.asarray(y_list, dtype=np.float64)  # [N]

    y_mean = float(np.mean(y))
    y_centered = y - y_mean

    # Dual Ridge Regression
    K = X @ X.T  # [N, N]
    reg = K + float(l2_lambda) * np.eye(n, dtype=np.float64)
    alpha = np.linalg.solve(reg, y_centered)
    weights = (X.T @ alpha).astype(np.float32)  # [D]

    # Measure training fit (directional accuracy on non-neutral samples)
    preds = X @ weights.astype(np.float64) + y_mean
    sign_correct = int(np.sum((preds > 0) == (y > 0)))
    train_acc = round(sign_correct / max(1, n), 3)

    logger.info(
        f"[PreferenceLearner] Trained personal aesthetic head on {n} samples "
        f"(+{pos_count}/-{neg_count}), directional fit={train_acc:.1%}"
    )

    return {
        "trained": True,
        "sample_count": n,
        "positive_count": pos_count,
        "negative_count": neg_count,
        "train_accuracy": train_acc,
        "bias": round(y_mean, 5),
        "weights": weights.tolist(),
        "dim": int(weights.shape[0]),
    }


def apply_preference_rerank(
    photos_with_embeddings: List[Dict[str, Any]],
    weights: List[float],
    bias: float = 0.0,
    max_delta: float = 12.0,
) -> List[Dict[str, Any]]:
    """
    Compute personalized score adjustment for each photo using the trained head.
    Bounded to [-max_delta, +max_delta] so hard technical defects (blinks/blur) stay protected.
    """
    w = np.asarray(weights, dtype=np.float32)
    results: List[Dict[str, Any]] = []

    for p in photos_with_embeddings:
        base_score = float(p.get("score") or 0.0)
        emb = p.get("embedding")
        delta = 0.0
        if emb is not None and len(emb) == w.shape[0]:
            v = np.asarray(emb, dtype=np.float32)
            raw_pred = float(np.dot(v, w) + bias)
            # Smooth tanh compression into [-max_delta, +max_delta]
            delta = float(np.tanh(raw_pred * 1.4) * max_delta)

        # Dampen positive boost if hard technical defects exist
        flags = set(p.get("flags") or [])
        if delta > 0 and (flags & {"eyes_closed", "eye_out_of_focus", "blurry", "utility_image"}):
            delta *= 0.25

        new_score = round(max(0.0, min(100.0, base_score + delta)), 1)
        results.append(
            {
                "id": p["id"],
                "base_score": base_score,
                "preference_delta": round(delta, 1),
                "personalized_score": new_score,
            }
        )

    results.sort(key=lambda r: r["personalized_score"], reverse=True)
    return results

"""
Backward-compatible entry point re-exporting PhotoRank AI v2.0 Scorer.
Keeps legacy `CombinedScorer`, `load_image_from_bytes`, and `get_device` symbols working
while upgrading all internals to SigLIP2 + Apple Vision + MediaPipe FaceLandmarker.
"""
from __future__ import annotations

from image_io import load_image_from_bytes
from scorer_v2 import (
    AppleVisionAestheticScorer,
    FaceQualityAnalyzer,
    PhotoScorerV2,
    SigLIP2Encoder,
    TechnicalQualityAnalyzer,
    cluster_bursts,
    get_device,
    plan_smart_cull,
)

# Alias so existing imports (`from scorer import CombinedScorer`) transparently get v2
CombinedScorer = PhotoScorerV2

__all__ = [
    "CombinedScorer",
    "PhotoScorerV2",
    "SigLIP2Encoder",
    "AppleVisionAestheticScorer",
    "FaceQualityAnalyzer",
    "TechnicalQualityAnalyzer",
    "cluster_bursts",
    "plan_smart_cull",
    "load_image_from_bytes",
    "get_device",
]

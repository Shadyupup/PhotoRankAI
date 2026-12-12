"""
PhotoRank AI v2.0 — Local Visual Culling & Scoring Engine
Upgrades v1 (untrained NIMA + distorted per-batch RRF) to a calibrated, cross-batch comparable stack:
  1. SigLIP2 (google/siglip2-base-patch16-224) on Apple MPS / CUDA / CPU — cached aesthetic prompts + 768-D embeddings + text semantic search
  2. Apple Vision Framework (macOS native VNCalculateImageAestheticsScoresRequest) — zero-footprint native aesthetics + utility detection
  3. MediaPipe FaceLandmarker (Tasks API) — 478 landmarks, eye blink blendshapes, smile score, localized eye sharpness
  4. Technical Quality Analyzer — exposure histogram, dynamic range, sharpness
  5. Three-Stage Explainable Culling: Hard defect flags -> Globally calibrated score -> Scene-quota + MMR diversity selection
"""
from __future__ import annotations

import io
import logging
import math
import os
import platform
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch
from PIL import Image

from image_io import load_image_from_bytes

logger = logging.getLogger(__name__)

# MediaPipe eye contour indices for localized eye-sharpness crops
LEFT_EYE_CROP_IDX = [33, 133, 159, 145, 160, 144, 158, 153]
RIGHT_EYE_CROP_IDX = [362, 263, 386, 374, 387, 373, 385, 380]


def get_device() -> torch.device:
    if torch.backends.mps.is_available():
        logger.info("[ScorerV2] Using Apple MPS (Metal Performance Shaders)")
        return torch.device("mps")
    if torch.cuda.is_available():
        logger.info("[ScorerV2] Using CUDA GPU")
        return torch.device("cuda")
    logger.info("[ScorerV2] Using CPU")
    return torch.device("cpu")


def _extract_feature_tensor(output: Any) -> torch.Tensor:
    """Handle both raw Tensor and transformers v5 BaseModelOutputWithPooling returns."""
    if isinstance(output, torch.Tensor):
        return output
    if hasattr(output, "pooler_output") and output.pooler_output is not None:
        return output.pooler_output
    if hasattr(output, "image_embeds") and output.image_embeds is not None:
        return output.image_embeds
    if hasattr(output, "text_embeds") and output.text_embeds is not None:
        return output.text_embeds
    if hasattr(output, "last_hidden_state") and output.last_hidden_state is not None:
        return output.last_hidden_state.mean(dim=1)
    if isinstance(output, (tuple, list)) and len(output) > 0:
        return output[0]
    raise TypeError(f"Unsupported feature output type: {type(output)}")


# =============================================================================
# 1. SigLIP2 Vision-Language Embedding & Aesthetic Encoder
# =============================================================================

class SigLIP2Encoder:
    """
    Unified semantic embedding & zero-shot aesthetic encoder.
    Defaults to `google/siglip2-base-patch16-224` with cached prompt embeddings.
    Falls back cleanly to cached CLIP ViT-L/14 if offline and SigLIP2 isn't cached yet.
    """

    POSITIVE_PROMPTS = [
        "a stunning award-winning professional photograph with great lighting and composition",
        "a crisp high quality portrait or landscape photograph with beautiful color harmony",
        "a memorable sharp photograph with natural expression and compelling visual storytelling",
        "a clean well-exposed masterpiece photograph",
    ]
    NEGATIVE_PROMPTS = [
        "a blurry out-of-focus poorly lit amateur snapshot",
        "an ugly accidental badly composed photo with harsh noise or motion blur",
        "a dark underexposed or blown-out overexposed unusable photograph",
        "a boring cluttered low quality snapshot",
    ]

    def __init__(self, device: Optional[torch.device] = None, model_name: Optional[str] = None):
        self.device = device or get_device()
        self.model_name = model_name or os.environ.get("PHOTORANK_VISION_MODEL", "google/siglip2-base-patch16-224")
        self._model = None
        self._processor = None
        self._pos_text_features: Optional[torch.Tensor] = None
        self._neg_text_features: Optional[torch.Tensor] = None
        self._loaded = False
        self._is_siglip = True

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        from transformers import AutoModel, AutoProcessor

        candidates = [self.model_name]
        if self.model_name != "openai/clip-vit-large-patch14":
            candidates.append("openai/clip-vit-large-patch14")

        last_err: Optional[Exception] = None
        for cand in candidates:
            try:
                logger.info(f"[ScorerV2] Loading vision encoder: {cand}")
                self._processor = AutoProcessor.from_pretrained(cand)
                self._model = AutoModel.from_pretrained(cand).to(self.device)
                self._model.eval()
                self.model_name = cand
                self._is_siglip = "siglip" in cand.lower()
                self._cache_aesthetic_prompts()
                self._loaded = True
                logger.info(f"[ScorerV2] Vision encoder ready: {cand}")
                return
            except Exception as e:
                logger.warning(f"[ScorerV2] Failed to load {cand}: {e}")
                last_err = e

        raise RuntimeError(f"Could not load any vision encoder: {last_err}")

    @torch.no_grad()
    def _encode_texts_internal(self, texts: List[str]) -> torch.Tensor:
        if self._is_siglip:
            # SigLIP2 expects lowercase + padding="max_length", max_length=64
            clean_texts = [t.lower() for t in texts]
            text_inputs = self._processor(
                text=clean_texts,
                return_tensors="pt",
                padding="max_length",
                truncation=True,
                max_length=64,
            )
        else:
            text_inputs = self._processor(text=texts, return_tensors="pt", padding=True, truncation=True)

        text_inputs = {k: v.to(self.device) for k, v in text_inputs.items()}
        feats = _extract_feature_tensor(self._model.get_text_features(**text_inputs)).float()
        return feats / feats.norm(p=2, dim=-1, keepdim=True).clamp(min=1e-6)

    def _cache_aesthetic_prompts(self) -> None:
        self._pos_text_features = self._encode_texts_internal(self.POSITIVE_PROMPTS)
        self._neg_text_features = self._encode_texts_internal(self.NEGATIVE_PROMPTS)

    @torch.no_grad()
    def encode_text(self, query: str) -> np.ndarray:
        self._ensure_loaded()
        feats = self._encode_texts_internal([query])
        return feats[0].cpu().numpy().astype(np.float32)

    @torch.no_grad()
    def encode_and_score_batch(self, images: List[Image.Image]) -> Tuple[List[float], np.ndarray]:
        """
        Compute globally calibrated zero-shot aesthetic scores (0-100) and normalized embeddings.
        """
        if not images:
            return [], np.zeros((0, 768), dtype=np.float32)

        self._ensure_loaded()
        rgb_images = [img.convert("RGB") for img in images]
        inputs = self._processor(images=rgb_images, return_tensors="pt")
        inputs = {k: v.to(self.device) for k, v in inputs.items()}

        img_feats = _extract_feature_tensor(self._model.get_image_features(**inputs)).float()
        img_feats = img_feats / img_feats.norm(p=2, dim=-1, keepdim=True).clamp(min=1e-6)

        pos_sim = (img_feats @ self._pos_text_features.T).mean(dim=-1)
        neg_sim = (img_feats @ self._neg_text_features.T).mean(dim=-1)
        margin = (pos_sim - neg_sim).cpu().numpy()

        # Global fixed calibration curve (no per-batch min-max!)
        # SigLIP2 cosine margins are typically smaller (~[-0.04, +0.08]) than CLIP (~[-0.08, +0.16])
        scale = 28.0 if self._is_siglip else 15.0
        center = 0.015 if self._is_siglip else 0.03
        scores: List[float] = []
        for m in margin:
            # Smooth sigmoid calibration mapping margin into [5, 98]
            z = float((m - center) * scale)
            s = 100.0 / (1.0 + math.exp(-z))
            scores.append(round(max(2.0, min(98.0, s)), 1))

        return scores, img_feats.cpu().numpy().astype(np.float32)


# =============================================================================
# 2. Apple Vision Native Aesthetics Scorer (macOS 15+ zero-download bonus)
# =============================================================================

class AppleVisionAestheticScorer:
    """
    Calls macOS native `VNCalculateImageAestheticsScoresRequest` via PyObjC.
    Provides fast CoreML/ANE photographic aesthetic scores & utility-image detection
    with zero extra model storage. Gracefully disabled on non-macOS systems.
    """

    def __init__(self):
        self.available = False
        if platform.system() == "Darwin":
            try:
                import Quartz  # noqa: F401
                import Vision
                from Foundation import NSData, NSDictionary  # noqa: F401

                if hasattr(Vision, "VNCalculateImageAestheticsScoresRequest"):
                    self.available = True
                    logger.info("[ScorerV2] Apple Vision native aesthetics enabled")
            except Exception as e:
                logger.info(f"[ScorerV2] Apple Vision unavailable, using SigLIP2 only: {e}")

    def score(self, image: Image.Image) -> Optional[Dict[str, Any]]:
        if not self.available:
            return None
        try:
            import Quartz
            import Vision
            from Foundation import NSData, NSDictionary

            buf = io.BytesIO()
            preview = image.copy()
            preview.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            preview.convert("RGB").save(buf, format="JPEG", quality=88)
            raw_bytes = buf.getvalue()

            ns_data = NSData.dataWithBytes_length_(raw_bytes, len(raw_bytes))
            ci_image = Quartz.CIImage.imageWithData_(ns_data)
            if ci_image is None:
                return None

            handler = Vision.VNImageRequestHandler.alloc().initWithCIImage_options_(
                ci_image, NSDictionary.dictionaryWithDictionary_({})
            )

            observations: list = []

            def _cb(req, err):
                if not err and req.results():
                    observations.extend(req.results())

            req = Vision.VNCalculateImageAestheticsScoresRequest.alloc().initWithCompletionHandler_(_cb)
            ok, err = handler.performRequests_error_([req], None)
            if not ok or not observations:
                return None

            obs = observations[0]
            raw_score = float(obs.overallScore())  # Usually in [-1.0, 1.0]
            is_utility = bool(obs.isUtility())
            # Calibrate [-1, 1] -> [0, 100] with gentle photography curve
            score_100 = max(0.0, min(100.0, 52.0 + raw_score * 48.0))
            return {
                "score": round(score_100, 1),
                "raw_score": round(raw_score, 4),
                "is_utility": is_utility,
            }
        except Exception as e:
            logger.debug(f"[ScorerV2] Apple Vision single-image call failed: {e}")
            return None


# =============================================================================
# 3. MediaPipe FaceLandmarker (Blink, Smile, Eye Sharpness, Face Boxes)
# =============================================================================

class FaceQualityAnalyzer:
    """
    Uses MediaPipe Tasks `FaceLandmarker` (478 landmarks + 52 ARKit blendshapes)
    to detect closed eyes, natural smiles, face boxes, and true eye-region sharpness.
    Model file `face_landmarker.task` (~3.8MB) auto-downloads to `~/.cache/photorank/models/`.
    """

    def __init__(self):
        self._detector = None
        self._attempted = False

    def _get_model_path(self) -> Optional[str]:
        cache_dir = Path.home() / ".cache" / "photorank" / "models"
        cache_dir.mkdir(parents=True, exist_ok=True)
        local_path = cache_dir / "face_landmarker.task"
        if local_path.is_file() and local_path.stat().st_size > 100_000:
            return str(local_path)

        try:
            from huggingface_hub import hf_hub_download

            logger.info("[ScorerV2] Downloading MediaPipe face_landmarker.task (~3.8MB)...")
            downloaded = hf_hub_download(
                repo_id="litert-community/MediaPipe-FaceLandmarker",
                filename="face_landmarker.task",
                local_dir=str(cache_dir),
            )
            if os.path.isfile(downloaded):
                return downloaded
        except Exception as e:
            logger.warning(f"[ScorerV2] HuggingFace MediaPipe model download failed: {e}")

        # Fallback: direct official Google Storage URL
        try:
            import httpx

            url = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
            with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                resp = client.get(url)
                if resp.status_code == 200 and len(resp.content) > 100_000:
                    local_path.write_bytes(resp.content)
                    return str(local_path)
        except Exception as e:
            logger.warning(f"[ScorerV2] Direct MediaPipe model download failed: {e}")

        return None

    def _ensure_loaded(self) -> bool:
        if self._detector is not None:
            return True
        if self._attempted:
            return False
        self._attempted = True

        try:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            model_path = self._get_model_path()
            if not model_path:
                return False

            options = mp_vision.FaceLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=model_path),
                output_face_blendshapes=True,
                num_faces=5,
                min_face_detection_confidence=0.45,
                min_face_presence_confidence=0.45,
            )
            self._detector = mp_vision.FaceLandmarker.create_from_options(options)
            logger.info("[ScorerV2] MediaPipe FaceLandmarker loaded")
            return True
        except Exception as e:
            logger.warning(f"[ScorerV2] MediaPipe FaceLandmarker unavailable: {e}")
            return False

    @staticmethod
    def _eye_region_sharpness(gray: np.ndarray, landmarks: list) -> float:
        """Compute normalized sharpness (0-100) strictly inside both eye bounding boxes."""
        h, w = gray.shape[:2]
        eye_scores: List[float] = []
        for idx_list in (LEFT_EYE_CROP_IDX, RIGHT_EYE_CROP_IDX):
            xs = [int(landmarks[i].x * w) for i in idx_list if i < len(landmarks)]
            ys = [int(landmarks[i].y * h) for i in idx_list if i < len(landmarks)]
            if not xs or not ys:
                continue
            pad_x = max(6, int((max(xs) - min(xs)) * 0.35))
            pad_y = max(6, int((max(ys) - min(ys)) * 0.65))
            x1 = max(0, min(xs) - pad_x)
            y1 = max(0, min(ys) - pad_y)
            x2 = min(w, max(xs) + pad_x)
            y2 = min(h, max(ys) + pad_y)
            crop = gray[y1:y2, x1:x2]
            if crop.size < 64:
                continue
            # Normalize crop width to 64px so Laplacian variance is invariant to photo resolution
            scale = 64.0 / max(1, crop.shape[1])
            norm_crop = cv2.resize(
                crop,
                (64, max(16, int(crop.shape[0] * scale))),
                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC,
            )
            lap_var = float(cv2.Laplacian(norm_crop, cv2.CV_64F).var())
            gx = cv2.Sobel(norm_crop, cv2.CV_64F, 1, 0, ksize=3)
            gy = cv2.Sobel(norm_crop, cv2.CV_64F, 0, 1, ksize=3)
            grad_mag = float(np.mean(np.sqrt(gx * gx + gy * gy)))

            # Log-calibrate into [0, 100]
            s_lap = min(100.0, max(0.0, (math.log1p(lap_var) / math.log1p(1200.0)) * 100.0))
            s_grad = min(100.0, max(0.0, (grad_mag / 55.0) * 100.0))
            eye_scores.append(0.6 * s_lap + 0.4 * s_grad)

        return round(float(np.mean(eye_scores)), 1) if eye_scores else 50.0

    def detect_landmarks(self, image: Image.Image) -> list:
        """Return raw MediaPipe face_landmarks list (reused by Tier 0 retouching & face-lock compositing)."""
        if not self._ensure_loaded():
            return []
        try:
            import mediapipe as mp

            rgb = np.ascontiguousarray(np.array(image.convert("RGB"), dtype=np.uint8))
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = self._detector.detect(mp_img)
            return list(res.face_landmarks) if res and res.face_landmarks else []
        except Exception as e:
            logger.debug(f"[ScorerV2] detect_landmarks failed: {e}")
            return []

    def analyze(self, image: Image.Image) -> Dict[str, Any]:
        """Analyze faces, eye blink state, smile, face bounding boxes, and localized eye focus."""
        empty = {
            "face_count": 0,
            "face_boxes": [],
            "eye_blink_score": 0.0,
            "smile_score": 0.0,
            "eye_sharpness": 0.0,
            "face_score": None,
            "flags": [],
            "landmarks": [],
        }
        if not self._ensure_loaded():
            return empty

        try:
            import mediapipe as mp

            work_img = image.copy()
            work_img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            rgb = np.ascontiguousarray(np.array(work_img.convert("RGB"), dtype=np.uint8))
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = self._detector.detect(mp_img)
            if not res or not res.face_landmarks:
                return empty

            face_boxes: List[Dict[str, float]] = []
            primary_idx = 0
            max_area = -1.0

            for idx, lms in enumerate(res.face_landmarks):
                xs = [lm.x for lm in lms]
                ys = [lm.y for lm in lms]
                x1, x2 = max(0.0, min(xs)), min(1.0, max(xs))
                y1, y2 = max(0.0, min(ys)), min(1.0, max(ys))
                bw, bh = max(0.001, x2 - x1), max(0.001, y2 - y1)
                area = bw * bh
                face_boxes.append(
                    {
                        "x": round(x1, 4),
                        "y": round(y1, 4),
                        "w": round(bw, 4),
                        "h": round(bh, 4),
                    }
                )
                if area > max_area:
                    max_area = area
                    primary_idx = idx

            # Extract ARKit blendshapes for primary face
            blink_score = 0.0
            smile_score = 0.0
            if res.face_blendshapes and primary_idx < len(res.face_blendshapes):
                bs = {c.category_name: float(c.score) for c in res.face_blendshapes[primary_idx]}
                blink_l = bs.get("eyeBlinkLeft", 0.0)
                blink_r = bs.get("eyeBlinkRight", 0.0)
                smile_l = bs.get("mouthSmileLeft", 0.0)
                smile_r = bs.get("mouthSmileRight", 0.0)
                smile_score = round(0.5 * (smile_l + smile_r), 3)
                # Slightly compensate for happy squinting during big genuine smiles
                squint_comp = 0.10 * smile_score
                raw_blink = 0.65 * max(blink_l, blink_r) + 0.35 * min(blink_l, blink_r)
                blink_score = round(max(0.0, raw_blink - squint_comp), 3)

            eye_sharpness = self._eye_region_sharpness(gray, res.face_landmarks[primary_idx])

            flags: List[str] = []
            if blink_score >= 0.52:
                flags.append("eyes_closed")
            if eye_sharpness < 26.0:
                flags.append("eye_out_of_focus")

            # Compute globally calibrated face quality score (0-100)
            open_eye_score = max(0.0, min(100.0, (1.0 - blink_score) * 100.0))
            expression_score = min(100.0, 62.0 + smile_score * 38.0)
            face_score = round(0.45 * eye_sharpness + 0.40 * open_eye_score + 0.15 * expression_score, 1)

            return {
                "face_count": len(res.face_landmarks),
                "face_boxes": face_boxes,
                "eye_blink_score": blink_score,
                "smile_score": smile_score,
                "eye_sharpness": eye_sharpness,
                "face_score": face_score,
                "flags": flags,
                "landmarks": list(res.face_landmarks),
            }
        except Exception as e:
            logger.debug(f"[ScorerV2] Face analysis failed: {e}")
            return empty


# =============================================================================
# 4. Technical Image Quality Analyzer (Sharpness + Exposure + Dynamic Range)
# =============================================================================

class TechnicalQualityAnalyzer:
    """Fast, deterministic OpenCV technical image quality scorer (0-100, globally calibrated)."""

    @staticmethod
    def analyze(image: Image.Image, has_face: bool = False) -> Dict[str, Any]:
        work = image.copy()
        work.thumbnail((768, 768), Image.Resampling.LANCZOS)
        rgb = np.array(work.convert("RGB"), dtype=np.uint8)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

        # 1. Sharpness (Laplacian variance on central 80% + overall)
        h, w = gray.shape
        cy1, cy2 = int(h * 0.1), int(h * 0.9)
        cx1, cx2 = int(w * 0.1), int(w * 0.9)
        center = gray[cy1:cy2, cx1:cx2]
        lap_var = float(cv2.Laplacian(center, cv2.CV_64F).var())
        sharpness = min(100.0, max(0.0, (math.log1p(lap_var) / math.log1p(900.0)) * 100.0))

        # 2. Exposure & Dynamic Range
        p5, p50, p95 = np.percentile(gray, [5, 50, 95])
        dark_ratio = float(np.mean(gray < 8))
        bright_ratio = float(np.mean(gray > 248))
        dyn_range = float(p95 - p5)

        # Ideal median luminance around 70..195, dynamic range >= 140
        exp_penalty = 0.0
        flags: List[str] = []
        if dark_ratio > 0.45 and p50 < 38:
            flags.append("underexposed")
            exp_penalty += 35.0
        elif bright_ratio > 0.35 and p50 > 222:
            flags.append("overexposed")
            exp_penalty += 35.0

        if not has_face and sharpness < 24.0:
            flags.append("blurry")

        dr_score = min(100.0, (dyn_range / 190.0) * 100.0)
        midtone_score = max(0.0, 100.0 - abs(float(p50) - 125.0) * 0.65)
        exposure_score = max(0.0, min(100.0, 0.55 * dr_score + 0.45 * midtone_score - exp_penalty))

        tech_score = round(max(0.0, min(100.0, 0.58 * sharpness + 0.42 * exposure_score)), 1)
        return {
            "tech_score": tech_score,
            "sharpness": round(sharpness, 1),
            "exposure_score": round(exposure_score, 1),
            "flags": flags,
        }


# =============================================================================
# 5. PhotoScorerV2 — Globally Calibrated Engine + Scene-Quota MMR Culling
# =============================================================================

DEFECT_PENALTIES = {
    "eyes_closed": 32.0,
    "eye_out_of_focus": 24.0,
    "blurry": 22.0,
    "utility_image": 35.0,
    "underexposed": 16.0,
    "overexposed": 16.0,
}


class PhotoScorerV2:
    """
    Production PhotoRank AI v2.0 Scorer.
    Every score is globally calibrated in [0, 100] and strictly comparable across batches.
    """

    def __init__(self, device: Optional[torch.device] = None):
        self.device = device or get_device()
        self.vision = SigLIP2Encoder(self.device)
        self.apple_vision = AppleVisionAestheticScorer()
        self.face_analyzer = FaceQualityAnalyzer()
        self.tech_analyzer = TechnicalQualityAnalyzer()
        logger.info("[ScorerV2] Initialized PhotoScorerV2")

    def encode_text(self, query: str) -> np.ndarray:
        return self.vision.encode_text(query)

    def detect_landmarks(self, image: Image.Image) -> list:
        return self.face_analyzer.detect_landmarks(image)

    def score(self, image: Image.Image, lang: str = "en") -> Dict[str, Any]:
        res = self.score_batch([("single", image)], lang=lang)
        return {k: v for k, v in res[0].items() if k != "file_id"}

    def score_batch(
        self,
        images: List[Tuple[str, Image.Image]],
        lang: str = "en",
    ) -> List[Dict[str, Any]]:
        if not images:
            return []

        file_ids = [fid for fid, _ in images]
        pil_images = [img for _, img in images]
        t0 = time.time()

        # Step 1: Batch vision encoding (SigLIP2)
        siglip_aes_scores, embeddings = self.vision.encode_and_score_batch(pil_images)

        results: List[Dict[str, Any]] = []
        for i, (file_id, img) in enumerate(zip(file_ids, pil_images)):
            sig_aes = float(siglip_aes_scores[i])
            emb = embeddings[i]

            # Step 2: Apple Vision native aesthetics (if available on macOS)
            av = self.apple_vision.score(img)
            if av is not None:
                # Blend Apple Vision ANE aesthetics (65%) + SigLIP2 zero-shot aesthetics (35%)
                aes_score = round(0.65 * av["score"] + 0.35 * sig_aes, 1)
                is_utility = av["is_utility"]
            else:
                aes_score = round(sig_aes, 1)
                is_utility = False

            # Step 3: MediaPipe Face / Blink / Eye sharpness
            face_info = self.face_analyzer.analyze(img)
            has_face = face_info["face_count"] > 0

            # Step 4: Technical sharpness + exposure
            tech_info = self.tech_analyzer.analyze(img, has_face=has_face)
            tech_score = float(tech_info["tech_score"])

            # Step 5: Aggregate hard defect flags & calibrated score
            flags: List[str] = []
            if is_utility:
                flags.append("utility_image")
            flags.extend(face_info["flags"])
            flags.extend(tech_info["flags"])
            flags = list(dict.fromkeys(flags))

            if has_face and face_info["face_score"] is not None:
                raw_combined = 0.35 * tech_score + 0.30 * aes_score + 0.35 * float(face_info["face_score"])
            else:
                raw_combined = 0.50 * tech_score + 0.50 * aes_score

            penalty = sum(DEFECT_PENALTIES.get(f, 0.0) for f in flags)
            final_score = round(max(0.0, min(100.0, raw_combined - penalty)), 1)

            reason = self._generate_reason(
                final_score=final_score,
                tech=tech_score,
                aes=aes_score,
                face=face_info["face_score"],
                smile=face_info["smile_score"],
                flags=flags,
                lang=lang,
            )

            # Auto-extract rich lightweight tags for instant offline search
            tags = self._extract_tags(
                has_face=has_face,
                face_count=face_info["face_count"],
                smile_score=face_info["smile_score"],
                final_score=final_score,
                flags=flags,
            )

            results.append(
                {
                    "file_id": file_id,
                    "score": final_score,
                    "reason": reason,
                    "tech_score": tech_score,
                    "aes_score": aes_score,
                    "face_score": face_info["face_score"],
                    "face_count": face_info["face_count"],
                    "face_boxes": face_info["face_boxes"],
                    "eye_blink_score": face_info["eye_blink_score"],
                    "smile_score": face_info["smile_score"],
                    "eye_sharpness": face_info["eye_sharpness"],
                    "is_utility": is_utility,
                    "flags": flags,
                    "tags": tags,
                    # Keep legacy field names for seamless v1 frontend compatibility
                    "nima_score": round(tech_score / 10.0, 2),
                    "clip_score": round(aes_score / 10.0, 2),
                    "clip_embedding": emb.tolist(),
                }
            )

        elapsed = time.time() - t0
        logger.info(
            f"[ScorerV2] Scored {len(images)} photos in {elapsed:.2f}s ({elapsed / max(1, len(images)) * 1000:.0f}ms/photo)"
        )
        return results

    @staticmethod
    def _extract_tags(
        has_face: bool,
        face_count: int,
        smile_score: float,
        final_score: float,
        flags: List[str],
    ) -> List[str]:
        tags: List[str] = []
        if has_face:
            tags.append("portrait")
            tags.append("人像")
            if face_count >= 2:
                tags.extend(["group", "合照"])
            if smile_score >= 0.42:
                tags.extend(["smile", "微笑"])
        else:
            tags.extend(["scene", "风景/静物"])
        if final_score >= 82:
            tags.extend(["keeper", "精选"])
        for f in flags:
            tags.append(f)
        return tags

    @staticmethod
    def _generate_reason(
        final_score: float,
        tech: float,
        aes: float,
        face: Optional[float],
        smile: float,
        flags: List[str],
        lang: str = "en",
    ) -> str:
        zh = (lang or "en").lower().startswith("zh")
        flag_labels_zh = {
            "eyes_closed": "⚠️ 检测到闭眼",
            "eye_out_of_focus": "⚠️ 眼部略虚焦",
            "blurry": "⚠️ 画面模糊",
            "underexposed": "⚠️ 欠曝偏暗",
            "overexposed": "⚠️ 过曝失细节",
            "utility_image": "⚠️ 疑似截图/非摄影作品",
        }
        flag_labels_en = {
            "eyes_closed": "⚠️ Eyes closed",
            "eye_out_of_focus": "⚠️ Eye out of focus",
            "blurry": "⚠️ Blurry",
            "underexposed": "⚠️ Underexposed",
            "overexposed": "⚠️ Overexposed",
            "utility_image": "⚠️ Utility/screenshot",
        }

        parts: List[str] = []
        if flags:
            labels = flag_labels_zh if zh else flag_labels_en
            parts.extend(labels.get(f, f) for f in flags)

        if zh:
            if aes >= 78:
                parts.append("优秀构图与光影美感")
            elif aes >= 60:
                parts.append("美感良好")
            else:
                parts.append("美感一般")

            if tech >= 75:
                parts.append("锐度与曝光扎实")
            elif tech >= 55:
                parts.append("技术画质尚可")
            else:
                parts.append("技术画质偏弱")

            if face is not None:
                if smile >= 0.42 and "eyes_closed" not in flags:
                    parts.append("自然微笑")
                parts.append(f"[综合 {final_score:.0f} · 技术 {tech:.0f} · 美学 {aes:.0f} · 人脸 {face:.0f}]")
            else:
                parts.append(f"[综合 {final_score:.0f} · 技术 {tech:.0f} · 美学 {aes:.0f}]")
            return "，".join(parts)

        if aes >= 78:
            parts.append("Excellent aesthetics & lighting")
        elif aes >= 60:
            parts.append("Good aesthetics")
        else:
            parts.append("Average aesthetics")

        if tech >= 75:
            parts.append("sharp technical quality")
        elif tech >= 55:
            parts.append("decent technical quality")
        else:
            parts.append("soft technical quality")

        if face is not None:
            if smile >= 0.42 and "eyes_closed" not in flags:
                parts.append("natural smile")
            parts.append(f"[Score {final_score:.0f} · Tech {tech:.0f} · Aes {aes:.0f} · Face {face:.0f}]")
        else:
            parts.append(f"[Score {final_score:.0f} · Tech {tech:.0f} · Aes {aes:.0f}]")
        return ", ".join(parts)


# =============================================================================
# 6. Burst Clustering & Scene-Quota + MMR Constraint Culling
# =============================================================================

def cluster_bursts(
    items: List[Dict[str, Any]],
    similarity_threshold: float = 0.91,
    time_window_sec: Optional[float] = None,
) -> List[List[str]]:
    """
    Group visually similar shots (bursts) using L2-normalized SigLIP2/CLIP embeddings
    and optional EXIF capture_time window constraint.
    """
    if not items:
        return []

    vecs = []
    ids = []
    times = []
    for item in items:
        emb = item.get("embedding") or item.get("clip_embedding")
        if not emb:
            continue
        arr = np.asarray(emb, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        if norm > 0:
            arr = arr / norm
        vecs.append(arr)
        ids.append(str(item["id"]))
        times.append(float(item.get("capture_time") or 0.0))

    if not vecs:
        return []

    mat = np.vstack(vecs)
    sim_matrix = mat @ mat.T
    n = len(ids)
    visited = set()
    clusters: List[List[str]] = []

    for i in range(n):
        if i in visited:
            continue
        group = [ids[i]]
        visited.add(i)
        for j in range(i + 1, n):
            if j in visited:
                continue
            if time_window_sec is not None and times[i] > 0 and times[j] > 0:
                if abs(times[i] - times[j]) > time_window_sec:
                    continue
            if float(sim_matrix[i, j]) >= similarity_threshold:
                group.append(ids[j])
                visited.add(j)
        clusters.append(group)
    return clusters


def plan_smart_cull(
    photos: List[Dict[str, Any]],
    target_count: Optional[int] = None,
    target_ratio: Optional[float] = None,
    min_score: float = 0.0,
    exclude_flags: Optional[List[str]] = None,
    dedupe_bursts: bool = True,
    burst_threshold: float = 0.91,
    has_face: Optional[bool] = None,
    min_smile: Optional[float] = None,
    query_embedding: Optional[np.ndarray] = None,
    diversity_lambda: float = 0.72,
) -> Dict[str, Any]:
    """
    Intent-driven, non-destructive culling planner:
      1. Filter hard defects & user constraints (flags, faces, smile, min_score)
      2. Collapse burst duplicates (picking best per cluster, surfacing close-tie review groups)
      3. Apply MMR (Maximal Marginal Relevance) + scene spread to hit exact target_count / target_ratio
    """
    excl = set(exclude_flags if exclude_flags is not None else ["eyes_closed", "eye_out_of_focus", "blurry", "utility_image"])
    rejection_breakdown: Dict[str, int] = {}
    eligible: List[Dict[str, Any]] = []
    rejected_ids: List[str] = []

    q_vec = None
    if query_embedding is not None:
        q = np.asarray(query_embedding, dtype=np.float32)
        qn = float(np.linalg.norm(q))
        q_vec = q / qn if qn > 0 else q

    for p in photos:
        p_flags = set(p.get("flags") or [])
        hit_defects = sorted(p_flags & excl)
        if hit_defects:
            reason_key = hit_defects[0]
            rejection_breakdown[reason_key] = rejection_breakdown.get(reason_key, 0) + 1
            rejected_ids.append(p["id"])
            continue
        if has_face is True and int(p.get("face_count") or 0) <= 0:
            rejection_breakdown["no_face"] = rejection_breakdown.get("no_face", 0) + 1
            rejected_ids.append(p["id"])
            continue
        if has_face is False and int(p.get("face_count") or 0) > 0:
            rejection_breakdown["has_face"] = rejection_breakdown.get("has_face", 0) + 1
            rejected_ids.append(p["id"])
            continue
        if min_smile is not None and float(p.get("smile_score") or 0.0) < min_smile:
            rejection_breakdown["not_smiling"] = rejection_breakdown.get("not_smiling", 0) + 1
            rejected_ids.append(p["id"])
            continue
        if float(p.get("score") or 0.0) < min_score:
            rejection_breakdown["below_min_score"] = rejection_breakdown.get("below_min_score", 0) + 1
            rejected_ids.append(p["id"])
            continue

        item = dict(p)
        base_s = float(p.get("score") or 0.0) / 100.0
        if q_vec is not None and p.get("embedding"):
            v = np.asarray(p["embedding"], dtype=np.float32)
            if v.shape[0] == q_vec.shape[0]:
                sim = float(np.dot(v, q_vec))
                # Normalize typical cosine similarity into [0, 1] and blend 35% intent match
                intent_norm = max(0.0, min(1.0, (sim + 0.05) / 0.25))
                item["_rank_score"] = 0.65 * base_s + 0.35 * intent_norm
            else:
                item["_rank_score"] = base_s
        else:
            item["_rank_score"] = base_s
        eligible.append(item)

    # Burst clustering on eligible shots
    burst_groups: List[Dict[str, Any]] = []
    needs_review_groups: List[Dict[str, Any]] = []
    candidates = eligible

    if dedupe_bursts and len(eligible) > 1:
        clusters = cluster_bursts(eligible, similarity_threshold=burst_threshold)
        by_id = {p["id"]: p for p in eligible}
        deduped: List[Dict[str, Any]] = []
        clustered_ids = set()

        for g_idx, c_ids in enumerate(clusters):
            clustered_ids.update(c_ids)
            members = sorted([by_id[cid] for cid in c_ids], key=lambda x: x["_rank_score"], reverse=True)
            best = members[0]
            deduped.append(best)
            if len(members) > 1:
                gid = f"burst_{g_idx + 1}"
                group_info = {
                    "group_id": gid,
                    "best_id": best["id"],
                    "member_ids": [m["id"] for m in members],
                    "scores": {m["id"]: m.get("score", 0.0) for m in members},
                    "has_faces": any(int(m.get("face_count") or 0) > 0 for m in members),
                }
                burst_groups.append(group_info)
                # Flag close ties (top 2 within 5 points) for human micro-expression review
                if abs(float(members[0].get("score", 0)) - float(members[1].get("score", 0))) <= 5.0:
                    needs_review_groups.append(group_info)
                for loser in members[1:]:
                    rejection_breakdown["burst_duplicate"] = rejection_breakdown.get("burst_duplicate", 0) + 1
                    rejected_ids.append(loser["id"])

        # Keep items without embeddings too
        for p in eligible:
            if p["id"] not in clustered_ids:
                deduped.append(p)
        candidates = deduped

    # Resolve target count
    desired = len(candidates)
    if target_count is not None and target_count > 0:
        desired = min(len(candidates), int(target_count))
    elif target_ratio is not None and 0.0 < target_ratio <= 1.0:
        desired = max(1, min(len(candidates), int(round(len(photos) * target_ratio))))

    # MMR Diversity Selection so top picks cover diverse scenes/angles instead of piling up
    if desired < len(candidates):
        selected: List[Dict[str, Any]] = []
        remaining = sorted(candidates, key=lambda x: x["_rank_score"], reverse=True)
        selected_vecs: List[np.ndarray] = []

        while len(selected) < desired and remaining:
            best_idx = 0
            best_mmr = -1e9
            for idx, cand in enumerate(remaining):
                rel = cand["_rank_score"]
                max_sim = 0.0
                if selected_vecs and cand.get("embedding"):
                    v = np.asarray(cand["embedding"], dtype=np.float32)
                    sims = [float(np.dot(v, sv)) for sv in selected_vecs if sv.shape == v.shape]
                    if sims:
                        max_sim = max(sims)
                mmr = diversity_lambda * rel - (1.0 - diversity_lambda) * max_sim
                if mmr > best_mmr:
                    best_mmr = mmr
                    best_idx = idx
            chosen = remaining.pop(best_idx)
            selected.append(chosen)
            if chosen.get("embedding"):
                selected_vecs.append(np.asarray(chosen["embedding"], dtype=np.float32))

        for leftover in remaining:
            rejection_breakdown["quota_cut"] = rejection_breakdown.get("quota_cut", 0) + 1
            rejected_ids.append(leftover["id"])
        picked = selected
    else:
        picked = sorted(candidates, key=lambda x: x["_rank_score"], reverse=True)

    return {
        "total_input": len(photos),
        "picked_count": len(picked),
        "rejected_count": len(rejected_ids),
        "picked_ids": [p["id"] for p in picked],
        "rejected_ids": rejected_ids,
        "rejection_breakdown": rejection_breakdown,
        "burst_groups": burst_groups,
        "needs_review_groups": needs_review_groups[:12],
    }

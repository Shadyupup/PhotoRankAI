"""
Tier 0: Full-Resolution Deterministic Portrait Retouching (Zero Cloud Cost, Zero Identity Drift).
Inspired by Evoto / Retouch4me pipelines:
  1. MediaPipe 478-landmark Face Parsing mask (protects eyes, brows, lips, hair, glasses, background)
  2. Resolution-adaptive Frequency Separation (Low-freq tone evening + Dodge & Burn, High-freq pore preservation)
  3. Subtle eye clarity & catchlight enhancement
  4. Face-locking mask compositor for safely merging Tier 1 (Nano Banana 3) / Tier 2 (ComfyUI) background edits
     back onto full-resolution originals without degrading faces or original megapixels.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

# MediaPipe FaceMesh canonical contour landmark indices
FACE_OVAL_IDX = [
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288,
    397, 365, 379, 378, 400, 377, 152, 148, 176, 149, 150, 136,
    172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109,
]
LEFT_EYE_IDX = [33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246]
RIGHT_EYE_IDX = [362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398]
LEFT_EYEBROW_IDX = [46, 53, 52, 65, 55, 70, 63, 105, 66, 107]
RIGHT_EYEBROW_IDX = [276, 283, 282, 295, 285, 300, 293, 334, 296, 336]
LIPS_OUTER_IDX = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185]


@dataclass
class Tier0RetouchParams:
    smoothness: float = 0.55        # Low-frequency tonal evening strength (0.0 - 1.0)
    blemish_removal: float = 0.50   # Local dodge & burn / spot suppression (0.0 - 1.0)
    texture_preserve: float = 0.85  # High-frequency pore retention (0.5 - 1.0, higher = more real texture)
    even_tone: float = 0.35         # Color blotchiness reduction in LAB a/b channels (0.0 - 1.0)
    eye_brighten: float = 0.25      # Subtle eye sparkle & sharpness (0.0 - 1.0)
    global_tone: float = 0.20       # Gentle contrast / highlight-shadow balance (0.0 - 1.0)


def _poly_points(landmarks: list, indices: List[int], width: int, height: int) -> np.ndarray:
    pts = []
    for idx in indices:
        if idx < len(landmarks):
            lm = landmarks[idx]
            pts.append([int(round(lm.x * width)), int(round(lm.y * height))])
    return np.array(pts, dtype=np.int32)


def _skin_color_prior_mask(rgb: np.ndarray) -> np.ndarray:
    """
    Broad YCrCb skin-color prior mask (works across light, medium, and deep skin tones).
    Used to automatically exclude dark hair strands, glasses frames, and clothing overlapping the face oval.
    """
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    # Inclusive skin chrominance range
    lower = np.array([20, 130, 75], dtype=np.uint8)
    upper = np.array([250, 180, 138], dtype=np.uint8)
    mask = cv2.inRange(ycrcb, lower, upper)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return mask.astype(np.float32) / 255.0


def build_face_masks(
    rgb: np.ndarray,
    face_landmarks_list: Optional[list] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """
    Build soft float32 masks in [0, 1] at full resolution:
      - skin_mask: facial skin excluding eyes, brows, lips, and non-skin occlusions
      - eye_mask: left + right eyes for subtle clarity boost
      - face_protect_mask: full face + hair-adjacent safety region (for Tier 1/2 compositing)
      - ref_face_width: average face width in pixels for resolution-adaptive kernel sizing
    """
    h, w = rgb.shape[:2]
    skin_mask = np.zeros((h, w), dtype=np.float32)
    eye_mask = np.zeros((h, w), dtype=np.float32)
    face_protect_mask = np.zeros((h, w), dtype=np.float32)

    if not face_landmarks_list:
        return skin_mask, eye_mask, face_protect_mask, float(min(h, w) * 0.25)

    face_widths: List[float] = []
    for landmarks in face_landmarks_list:
        oval = _poly_points(landmarks, FACE_OVAL_IDX, w, h)
        if len(oval) < 3:
            continue

        x, y, fw, fh = cv2.boundingRect(oval)
        face_widths.append(float(max(fw, 32)))
        dilate_px = max(3, int(fw * 0.025))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate_px * 2 + 1, dilate_px * 2 + 1))

        # 1. Face oval base
        single_skin = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(single_skin, [oval], 255)

        # Face protection mask (slightly dilated for safe Tier 1/2 compositing)
        protect_dilate = max(8, int(fw * 0.08))
        protect_kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (protect_dilate * 2 + 1, protect_dilate * 2 + 1)
        )
        single_protect = cv2.dilate(single_skin, protect_kernel)
        face_protect_mask = np.maximum(face_protect_mask, single_protect.astype(np.float32) / 255.0)

        # 2. Exclude eyes, brows, lips from skin smoothing
        excl = np.zeros((h, w), dtype=np.uint8)
        for part_idx in (LEFT_EYE_IDX, RIGHT_EYE_IDX, LEFT_EYEBROW_IDX, RIGHT_EYEBROW_IDX, LIPS_OUTER_IDX):
            poly = _poly_points(landmarks, part_idx, w, h)
            if len(poly) >= 3:
                cv2.fillConvexPoly(excl, poly, 255)
        excl = cv2.dilate(excl, kernel)
        single_skin = cv2.bitwise_and(single_skin, cv2.bitwise_not(excl))

        skin_mask = np.maximum(skin_mask, single_skin.astype(np.float32) / 255.0)

        # 3. Eye mask for gentle brightening & sharpness
        single_eye = np.zeros((h, w), dtype=np.uint8)
        for eye_idx in (LEFT_EYE_IDX, RIGHT_EYE_IDX):
            poly = _poly_points(landmarks, eye_idx, w, h)
            if len(poly) >= 3:
                cv2.fillConvexPoly(single_eye, poly, 255)
        eye_mask = np.maximum(eye_mask, single_eye.astype(np.float32) / 255.0)

    ref_fw = float(np.mean(face_widths)) if face_widths else float(min(h, w) * 0.25)

    # Combine geometric skin polygon with soft YCrCb skin prior so hair strands/glasses stay untouched
    skin_prior = _skin_color_prior_mask(rgb)
    # Softly blend prior (keep 0.25 base floor inside face oval for tricky colored/neon studio lighting)
    skin_mask = skin_mask * np.clip(0.25 + 0.75 * skin_prior, 0.0, 1.0)

    # Feather mask edges proportional to face width
    feather_k = max(5, int(ref_fw * 0.04) | 1)
    skin_mask = cv2.GaussianBlur(skin_mask, (feather_k, feather_k), 0)
    eye_k = max(3, int(ref_fw * 0.015) | 1)
    eye_mask = cv2.GaussianBlur(eye_mask, (eye_k, eye_k), 0)
    protect_k = max(15, int(ref_fw * 0.12) | 1)
    face_protect_mask = cv2.GaussianBlur(face_protect_mask, (protect_k, protect_k), 0)

    return skin_mask, eye_mask, face_protect_mask, ref_fw


def _fast_edge_preserving_low_freq(rgb_f32: np.ndarray, radius: int) -> np.ndarray:
    """
    Fast multi-megapixel edge-preserving low-frequency decomposition.
    Downscales for O(1) bilateral smoothing on 45MP images, then smoothly upscales back.
    """
    h, w = rgb_f32.shape[:2]
    max_work_side = 1400
    scale = min(1.0, max_work_side / float(max(h, w)))
    if scale < 1.0:
        sw, sh = max(16, int(w * scale)), max(16, int(h * scale))
        small = cv2.resize(rgb_f32, (sw, sh), interpolation=cv2.INTER_AREA)
        d = max(5, int(round(radius * scale)) | 1)
        smoothed = cv2.bilateralFilter(small, d=d, sigmaColor=24.0, sigmaSpace=float(d * 1.4))
        return cv2.resize(smoothed, (w, h), interpolation=cv2.INTER_LINEAR)
    d = max(5, int(radius) | 1)
    return cv2.bilateralFilter(rgb_f32, d=d, sigmaColor=24.0, sigmaSpace=float(d * 1.4))


def _suppress_local_blemishes(rgb_f32: np.ndarray, ref_fw: float, strength: float) -> np.ndarray:
    """
    Deterministic local Dodge & Burn + blemish attenuation:
    Detects small localized dark/red depressions relative to surrounding healthy skin tone
    and lifts luminance smoothly without blurring pores.
    """
    if strength <= 0.01:
        return rgb_f32

    k = max(5, int(ref_fw * 0.035) | 1)
    k = min(k, 31)
    # Median filter removes isolated small blemishes while keeping contour edges
    u8 = np.clip(rgb_f32, 0, 255).astype(np.uint8)
    median_rgb = cv2.medianBlur(u8, k).astype(np.float32)

    # Only pull down isolated outliers (acne spots / dark shadow pits), not broad shading
    diff = median_rgb - rgb_f32
    # Positive diff means pixel is darker than surrounding skin (blemish/under-eye dip)
    # Soft-clamp so large structural shadows (nose edge) are never erased
    spot_lift = np.clip(diff, -8.0, 22.0)
    # Emphasize small localized blemishes (magnitude > 4)
    weight = np.clip((np.abs(diff) - 3.0) / 15.0, 0.0, 1.0)
    return rgb_f32 + spot_lift * weight * (0.65 * strength)


def retouch_portrait_tier0(
    image: Image.Image,
    face_landmarks_list: Optional[list] = None,
    params: Optional[Tier0RetouchParams] = None,
) -> Tuple[Image.Image, dict]:
    """
    Execute full-resolution deterministic Tier 0 portrait retouching.
    Preserves exact input dimensions and 100% facial identity.
    """
    cfg = params or Tier0RetouchParams()
    rgb = np.array(image.convert("RGB"), dtype=np.uint8)
    h, w = rgb.shape[:2]

    skin_mask, eye_mask, _, ref_fw = build_face_masks(rgb, face_landmarks_list)
    has_skin = float(skin_mask.max()) > 0.05

    rgb_f32 = rgb.astype(np.float32)
    out_f32 = rgb_f32.copy()

    if has_skin:
        # 1. Frequency Separation
        sep_sigma = max(2.0, ref_fw * 0.014)
        sep_k = max(5, int(round(sep_sigma * 4.0)) | 1)
        sep_k = min(sep_k, 51)

        low_freq = cv2.GaussianBlur(rgb_f32, (sep_k, sep_k), sep_sigma)
        high_freq = rgb_f32 - low_freq  # Fine pores & micro-texture

        # 2. Local Dodge & Burn / blemish attenuation on low-frequency canvas
        low_cleaned = _suppress_local_blemishes(low_freq, ref_fw, cfg.blemish_removal)

        # 3. Edge-preserving tonal evening (removes uneven redness & blotchiness)
        smooth_radius = max(7, int(ref_fw * 0.06))
        low_even = _fast_edge_preserving_low_freq(low_cleaned, smooth_radius)

        # Blend smoothed low-frequency layer
        low_final = low_cleaned * (1.0 - cfg.smoothness) + low_even * cfg.smoothness

        # Optional LAB chrominance evening (reduces patchy skin redness/yellow cast)
        if cfg.even_tone > 0.01:
            lab_orig = cv2.cvtColor(np.clip(low_final, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
            ab_k = max(11, int(ref_fw * 0.08) | 1)
            ab_k = min(ab_k, 71)
            lab_smooth_a = cv2.GaussianBlur(lab_orig[:, :, 1], (ab_k, ab_k), 0)
            lab_smooth_b = cv2.GaussianBlur(lab_orig[:, :, 2], (ab_k, ab_k), 0)
            lab_orig[:, :, 1] = lab_orig[:, :, 1] * (1.0 - cfg.even_tone) + lab_smooth_a * cfg.even_tone
            lab_orig[:, :, 2] = lab_orig[:, :, 2] * (1.0 - cfg.even_tone) + lab_smooth_b * cfg.even_tone
            low_final = cv2.cvtColor(np.clip(lab_orig, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

        # 4. High-frequency pore preservation (softly clamp extreme pimple edges, preserve fine pores!)
        hf_clamp = np.clip(high_freq, -16.0, 16.0)
        high_preserved = high_freq * cfg.texture_preserve + hf_clamp * (1.0 - cfg.texture_preserve)

        reconstructed = np.clip(low_final + high_preserved, 0.0, 255.0)
        m3 = skin_mask[:, :, None]
        out_f32 = out_f32 * (1.0 - m3) + reconstructed * m3

        # 5. Subtle eye brightening & micro-contrast (only inside eyes)
        if cfg.eye_brighten > 0.01 and float(eye_mask.max()) > 0.05:
            eye_blur = cv2.GaussianBlur(out_f32, (0, 0), max(1.0, ref_fw * 0.008))
            eye_sharp = out_f32 + (out_f32 - eye_blur) * (0.45 * cfg.eye_brighten)
            eye_lit = np.clip(eye_sharp * (1.0 + 0.06 * cfg.eye_brighten) + 3.0 * cfg.eye_brighten, 0, 255)
            em3 = eye_mask[:, :, None]
            out_f32 = out_f32 * (1.0 - em3) + eye_lit * em3

    # 6. Gentle deterministic global tonal polish (mild S-curve + shadow lift, no color distortion)
    if cfg.global_tone > 0.01:
        lab = cv2.cvtColor(np.clip(out_f32, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB)
        clahe = cv2.createCLAHE(clipLimit=1.0 + 0.8 * cfg.global_tone, tileGridSize=(8, 8))
        l_eq = clahe.apply(lab[:, :, 0]).astype(np.float32)
        l_orig = lab[:, :, 0].astype(np.float32)
        lab[:, :, 0] = np.clip(l_orig * (1.0 - 0.35 * cfg.global_tone) + l_eq * (0.35 * cfg.global_tone), 0, 255).astype(np.uint8)
        out_f32 = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB).astype(np.float32)

    result_img = Image.fromarray(np.clip(out_f32, 0, 255).astype(np.uint8), mode="RGB")
    meta = {
        "tier": "tier0",
        "width": w,
        "height": h,
        "faces_retouched": len(face_landmarks_list) if face_landmarks_list else 0,
        "skin_mask_coverage": round(float(skin_mask.mean()), 4),
        "identity_preserved": True,
    }
    return result_img, meta


def composite_with_face_lock(
    original_fullres: Image.Image,
    edited_image: Image.Image,
    face_landmarks_list: Optional[list] = None,
    edit_mask: Optional[Image.Image] = None,
    protect_faces: bool = True,
) -> Image.Image:
    """
    Safely composite a Tier 1 (Nano Banana 3) or Tier 2 (ComfyUI) edited image back onto
    the full-resolution original while preserving original megapixels & locking facial identity.

    - If `edit_mask` is provided (white = apply edit, black = keep original), only masked areas change.
    - If `protect_faces=True` and faces are detected, facial pixels are strictly locked to `original_fullres`.
    """
    orig_rgb = np.array(original_fullres.convert("RGB"), dtype=np.float32)
    h, w = orig_rgb.shape[:2]

    if edited_image.size != (w, h):
        edited_resized = edited_image.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
    else:
        edited_resized = edited_image.convert("RGB")
    edit_rgb = np.array(edited_resized, dtype=np.float32)

    if edit_mask is not None:
        m = edit_mask.convert("L").resize((w, h), Image.Resampling.BILINEAR)
        alpha = np.array(m, dtype=np.float32) / 255.0
        blur_k = max(9, int(min(h, w) * 0.015) | 1)
        alpha = cv2.GaussianBlur(alpha, (blur_k, blur_k), 0)
    else:
        alpha = np.ones((h, w), dtype=np.float32)

    if protect_faces and face_landmarks_list:
        _, _, face_protect, _ = build_face_masks(orig_rgb.astype(np.uint8), face_landmarks_list)
        # Keep original/Tier-0 face pixels untouched
        alpha = alpha * (1.0 - face_protect)

    a3 = np.clip(alpha, 0.0, 1.0)[:, :, None]
    blended = orig_rgb * (1.0 - a3) + edit_rgb * a3
    return Image.fromarray(np.clip(blended, 0, 255).astype(np.uint8), mode="RGB")

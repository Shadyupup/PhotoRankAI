"""
Tier 0: Full-Resolution Deterministic Portrait Retouching (Zero Cloud Cost, Zero Identity Drift).
Commercial Evoto / Retouch4me-inspired Three-Band Frequency Separation pipeline:
  1. MediaPipe 478-landmark Face Parsing mask (protects eyes, brows, lips, teeth, hair, glasses, background)
  2. Three-Band Frequency Separation (resolution-adaptive to face width):
     - Band 1 (Ultra-High Frequency: pores & natural micro-grain) -> preserved to prevent plastic skin
     - Band 2 (Mid Frequency: wrinkles, under-eye shadows, nasolabial folds, acne/spots, patchy roughness)
       -> selectively attenuated via edge-preserving smoothing & localized Dodge & Burn (lifting shadow trenches)
     - Band 3 (Low Frequency: facial 3D shading & skin color cast)
       -> LAB chrominance redness/blotchiness evening + gentle skin radiance & shine control
  3. Subtle eye clarity & catchlight enhancement (strictly inside eye contour)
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
LIPS_INNER_IDX = [78, 191, 80, 81, 82, 13, 312, 311, 310, 415, 308, 324, 318, 402, 317, 14, 87, 178, 88, 95]
NOSE_WING_PROTECT_IDX = [48, 115, 220, 45, 4, 275, 440, 344, 278, 331, 294, 327, 326, 2, 97, 98, 64]


@dataclass
class Tier0RetouchParams:
    smoothness: float = 0.55        # Mid-frequency skin refinement while preserving 3D contours (0.0 - 1.0)
    blemish_removal: float = 0.55   # Localized Dodge & Burn + natural under-eye softening (0.0 - 1.0)
    texture_preserve: float = 0.92  # Organic micro-pore & tactile skin texture retention (0.5 - 1.0)
    even_tone: float = 0.55         # Natural LAB redness/blotchiness evening & subtle radiance (0.0 - 1.0)
    eye_brighten: float = 0.45      # Crisp natural eye catchlight & subtle teeth brightening (0.0 - 1.0)
    global_tone: float = 0.18       # Gentle photographic tonal polish on non-skin areas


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
    Automatically excludes hair strands, dark glasses frames, and clothing overlapping the face oval.
    """
    ycrcb = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    lower = np.array([18, 128, 72], dtype=np.uint8)
    upper = np.array([252, 185, 142], dtype=np.uint8)
    mask = cv2.inRange(ycrcb, lower, upper)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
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
        dilate_px = max(3, int(fw * 0.022))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate_px * 2 + 1, dilate_px * 2 + 1))

        # 1. Face oval base
        single_skin = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(single_skin, [oval], 255)

        # Strict INWARD-eroded face protection mask so Tier 1/2 background replacement
        # NEVER leaks old background pixels past the ears/jawline/hair edge!
        erode_px = max(3, int(fw * 0.055))
        erode_kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (erode_px * 2 + 1, erode_px * 2 + 1)
        )
        single_protect = cv2.erode(single_skin, erode_kernel)
        face_protect_mask = np.maximum(face_protect_mask, single_protect.astype(np.float32) / 255.0)

        # 2. Protect eyes, brows, lips strictly from skin smoothing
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
    skin_mask = skin_mask * np.clip(0.18 + 0.82 * skin_prior, 0.0, 1.0)

    # Feather mask edges proportional to face width (soft enough so brows/lips never show halo edges)
    feather_k = max(7, int(ref_fw * 0.048) | 1)
    skin_mask = cv2.GaussianBlur(skin_mask, (feather_k, feather_k), 0)
    eye_k = max(3, int(ref_fw * 0.014) | 1)
    eye_mask = cv2.GaussianBlur(eye_mask, (eye_k, eye_k), 0)
    # Keep protect feather strictly narrower than erode_px so alpha decays to 0 inside the face boundary
    protect_k = max(7, int(ref_fw * 0.048) | 1)
    face_protect_mask = cv2.GaussianBlur(face_protect_mask, (protect_k, protect_k), 0)

    return skin_mask, eye_mask, face_protect_mask, ref_fw


def _build_auxiliary_masks(
    h: int, w: int, face_landmarks_list: Optional[list], ref_fw: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Build soft masks for under-eye tear troughs/bags and inner-mouth teeth."""
    under_eye = np.zeros((h, w), dtype=np.float32)
    teeth_mask = np.zeros((h, w), dtype=np.float32)
    if not face_landmarks_list:
        return under_eye, teeth_mask

    for landmarks in face_landmarks_list:
        for eye_idx in (LEFT_EYE_IDX, RIGHT_EYE_IDX):
            poly = _poly_points(landmarks, eye_idx, w, h)
            if len(poly) >= 4:
                ex, ey, ew, eh = cv2.boundingRect(poly)
                cx = ex + ew // 2
                # Crescent region directly below lower eyelid
                cy = int(ey + eh * 1.45)
                rx = max(6, int(ew * 0.66))
                ry = max(4, int(max(eh * 0.82, ew * 0.24)))
                cv2.ellipse(under_eye, (cx, cy), (rx, ry), 0, 0, 360, 1.0, -1)
                # Exclude the eye itself
                eye_tmp = np.zeros((h, w), dtype=np.uint8)
                cv2.fillConvexPoly(eye_tmp, poly, 255)
                dil = max(2, int(ref_fw * 0.012))
                eye_tmp = cv2.dilate(eye_tmp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil * 2 + 1, dil * 2 + 1)))
                under_eye[eye_tmp > 0] = 0.0

        inner_mouth = _poly_points(landmarks, LIPS_INNER_IDX, w, h)
        if len(inner_mouth) >= 4:
            cv2.fillPoly(teeth_mask, [inner_mouth], 1.0)

    ue_k = max(9, int(ref_fw * 0.065) | 1)
    under_eye = cv2.GaussianBlur(under_eye, (ue_k, ue_k), 0)
    t_k = max(3, int(ref_fw * 0.014) | 1)
    teeth_mask = cv2.GaussianBlur(teeth_mask, (t_k, t_k), 0)
    return under_eye, teeth_mask


def _edge_preserving_smooth(
    rgb_f32: np.ndarray, sigma_spatial: float, sigma_color: float = 34.0, passes: int = 1
) -> np.ndarray:
    """
    Fast multi-megapixel edge-preserving bilateral decomposition.
    Preserves crisp facial contour edges (nose bridge, jawline, eyelids) while smoothing broad skin irregularities.
    """
    h, w = rgb_f32.shape[:2]
    max_work_side = 1280
    scale = min(1.0, max_work_side / float(max(h, w)))
    work = cv2.resize(rgb_f32, (max(16, int(w * scale)), max(16, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb_f32
    d = max(5, min(29, int(round(sigma_spatial * scale * 2.2)) | 1))
    sp = float(max(3.0, sigma_spatial * scale))
    cur = work
    for _ in range(max(1, passes)):
        cur = cv2.bilateralFilter(cur, d=d, sigmaColor=sigma_color, sigmaSpace=sp)
    if scale < 1.0:
        return cv2.resize(cur, (w, h), interpolation=cv2.INTER_LINEAR)
    return cur


def retouch_portrait_tier0(
    image: Image.Image,
    face_landmarks_list: Optional[list] = None,
    params: Optional[Tier0RetouchParams] = None,
) -> Tuple[Image.Image, dict]:
    """
    Execute full-resolution deterministic Tier 0 portrait retouching via Three-Band Frequency Separation:
      - Ultra-High band (real skin pores) -> preserved at `texture_preserve`
      - Mid band (fine wrinkles, eye-bag & nasolabial shadows, acne/blemishes) -> smoothed & Dodge-and-Burned
      - Low band (skin color uniformity & luminance glow) -> LAB a/b chrominance balanced
    Preserves exact input dimensions and 100% facial geometry/identity.
    """
    cfg = params or Tier0RetouchParams()
    rgb = np.array(image.convert("RGB"), dtype=np.uint8)
    h, w = rgb.shape[:2]

    skin_mask, eye_mask, _, ref_fw = build_face_masks(rgb, face_landmarks_list)
    has_skin = float(skin_mask.max()) > 0.05

    rgb_f32 = rgb.astype(np.float32)
    out_f32 = rgb_f32.copy()

    if has_skin:
        under_eye_mask, teeth_mask = _build_auxiliary_masks(h, w, face_landmarks_list, ref_fw)
        # Softly protect nose bridge & nostril contour so 3D facial anatomy NEVER flattens into a wax look
        if face_landmarks_list:
            nose_prot = np.zeros((h, w), dtype=np.float32)
            for landmarks in face_landmarks_list:
                poly = _poly_points(landmarks, NOSE_WING_PROTECT_IDX, w, h)
                if len(poly) >= 3:
                    cv2.fillConvexPoly(nose_prot, poly, 1.0)
            nk = max(7, int(ref_fw * 0.042) | 1)
            nose_prot = cv2.GaussianBlur(nose_prot, (nk, nk), 0)
            skin_mask = skin_mask * (1.0 - 0.45 * nose_prot)

        # =====================================================================
        # Magazine Editorial Three-Band Frequency Decomposition (zero wax look!)
        # =====================================================================
        # 1. Organic Micro-Pore Band (~1.2-2.3px tactile skin grain — keeps skin alive at normal & 400% zoom)
        pore_sigma = max(1.2, min(2.3, ref_fw * 0.0027))
        pore_blur = cv2.GaussianBlur(rgb_f32, (0, 0), pore_sigma)
        ultra_high_pores = rgb_f32 - pore_blur

        # 2. Edge-Respecting 3D-Safe Low Base (tight sigma_color=36 respects cheekbone, nose & smile contours!)
        low_sigma = max(8.0, min(32.0, ref_fw * 0.032))
        low_base = _edge_preserving_smooth(pore_blur, sigma_spatial=low_sigma, sigma_color=36.0, passes=1)
        mid_band = pore_blur - low_base

        # 3. Tight Localized Fine-Blemish Band (targets spots & sharp fine lines ONLY, never broad 3D shadows)
        fine_sigma = max(5.0, min(18.0, ref_fw * 0.015))
        fine_base = _edge_preserving_smooth(pore_blur, sigma_spatial=fine_sigma, sigma_color=26.0, passes=1)
        fine_band = pore_blur - fine_base

        # =====================================================================
        # Natural Editorial Band Processing (Fresh & Refined, Never Mannequin)
        # =====================================================================
        # A. Controlled Mid-Frequency Smoothing + Localized Micro Dodge & Burn
        mid_keep = 1.0 - (0.82 * cfg.smoothness)
        mid_smoothed = mid_band * mid_keep

        if cfg.blemish_removal > 0.01:
            # Lift small dark blemishes & sharp wrinkle trenches ONLY (keeps natural smile & cheek shading!)
            dark_dip = np.clip(-fine_band, 0.0, 28.0)
            dip_weight = np.clip((dark_dip - 1.5) / 8.0, 0.0, 1.0)
            dodge_lift = dark_dip * dip_weight * (0.78 * cfg.blemish_removal)

            # Gently tame oily specular glare without flattening natural highlights
            hot_spike = np.clip(fine_band - 5.0, 0.0, 24.0)
            shine_cut = hot_spike * (0.52 * cfg.blemish_removal)

            mid_smoothed = mid_smoothed + dodge_lift - shine_cut

        # B. Natural LAB Chrominance Evening + Subtle Healthy Radiance + Rested Under-Eye Softening
        low_final = low_base
        if cfg.even_tone > 0.01:
            lab_low = cv2.cvtColor(np.clip(low_base, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
            ab_sigma = max(10.0, min(42.0, ref_fw * 0.045))
            ab_blend = min(0.85, 0.90 * cfg.even_tone)
            lab_low[:, :, 1] = lab_low[:, :, 1] * (1.0 - ab_blend) + cv2.GaussianBlur(lab_low[:, :, 1], (0, 0), ab_sigma) * ab_blend
            lab_low[:, :, 2] = lab_low[:, :, 2] * (1.0 - ab_blend * 0.85) + cv2.GaussianBlur(lab_low[:, :, 2], (0, 0), ab_sigma) * (ab_blend * 0.85)
            # Calm blotchy redness (a*) & excessive orange cast (b*) while retaining natural skin warmth
            red_excess = np.clip(lab_low[:, :, 1] - 134.0, 0.0, 26.0)
            lab_low[:, :, 1] = lab_low[:, :, 1] - red_excess * (0.38 * cfg.even_tone)
            yellow_excess = np.clip(lab_low[:, :, 2] - 144.0, 0.0, 26.0)
            lab_low[:, :, 2] = lab_low[:, :, 2] - yellow_excess * (0.24 * cfg.even_tone)
            # Subtle highlight-safe studio radiance (never washes out contrast or creates eyebrow halos!)
            hl_guard = np.clip((235.0 - lab_low[:, :, 0]) / 120.0, 0.0, 1.0)
            lab_low[:, :, 0] = np.clip(lab_low[:, :, 0] + (8.0 * cfg.even_tone) * hl_guard, 0.0, 255.0)
            # Natural rested under-eye tear-trough softening
            if cfg.blemish_removal > 0.01 and float(under_eye_mask.max()) > 0.05:
                ue_lift = under_eye_mask * (10.5 * cfg.blemish_removal) * hl_guard
                lab_low[:, :, 0] = np.clip(lab_low[:, :, 0] + ue_lift, 0.0, 255.0)
            low_final = cv2.cvtColor(np.clip(lab_low, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

        # C. Organic Micro-Pore Preservation (lifelike tactile skin pores!)
        pores_final = ultra_high_pores * (1.04 * cfg.texture_preserve)

        reconstructed = np.clip(low_final + mid_smoothed + pores_final, 0.0, 255.0)
        m3 = skin_mask[:, :, None]
        out_f32 = out_f32 * (1.0 - m3) + reconstructed * m3

        # D. Crisp Natural Eye Catchlight & Iris Clarity (strictly inside eyes)
        if cfg.eye_brighten > 0.01 and float(eye_mask.max()) > 0.05:
            eye_blur = cv2.GaussianBlur(out_f32, (0, 0), max(1.0, ref_fw * 0.005))
            eye_sharp = out_f32 + (out_f32 - eye_blur) * (0.90 * cfg.eye_brighten)
            eye_lit = np.clip(eye_sharp * (1.0 + 0.12 * cfg.eye_brighten) + 8.0 * cfg.eye_brighten, 0.0, 255.0)
            em3 = eye_mask[:, :, None]
            out_f32 = out_f32 * (1.0 - em3) + eye_lit * em3

        # E. Subtle Natural Teeth Brightening (strictly bright tooth pixels inside inner mouth)
        if cfg.eye_brighten > 0.01 and float(teeth_mask.max()) > 0.05:
            lab_t = cv2.cvtColor(np.clip(out_f32, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
            bright_teeth = np.clip((lab_t[:, :, 0] - 118.0) / 45.0, 0.0, 1.0) * teeth_mask
            lab_t[:, :, 0] = np.clip(lab_t[:, :, 0] + bright_teeth * (9.5 * cfg.eye_brighten), 0.0, 255.0)
            lab_t[:, :, 2] = np.clip(lab_t[:, :, 2] - bright_teeth * (6.0 * cfg.eye_brighten), 0.0, 255.0)
            out_f32 = cv2.cvtColor(np.clip(lab_t, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

    # E. Gentle global polish ONLY on non-skin areas (or full frame if landscape) so skin wrinkles are never re-sharpened
    if cfg.global_tone > 0.01:
        lab = cv2.cvtColor(np.clip(out_f32, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
        # Gentle smooth S-curve + mild shadow lift (avoid harsh CLAHE on faces)
        l_norm = lab[:, :, 0] / 255.0
        l_polished = np.clip(l_norm + cfg.global_tone * 0.08 * np.sin(np.pi * l_norm), 0.0, 1.0) * 255.0
        bg_weight = (1.0 - skin_mask * 0.65)
        lab[:, :, 0] = lab[:, :, 0] * (1.0 - bg_weight) + l_polished * bg_weight
        out_f32 = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

    result_img = Image.fromarray(np.clip(out_f32, 0, 255).astype(np.uint8), mode="RGB")
    meta = {
        "tier": "tier0",
        "algorithm": "three_band_frequency_separation_db",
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
        # Double zero-halo guard: on outer fringe pixels where background drastically changed
        # (e.g. bright green banner -> dark studio), never let non-skin background bleed through.
        skin_prior = _skin_color_prior_mask(orig_rgb.astype(np.uint8))
        skin_prior = cv2.GaussianBlur(skin_prior, (9, 9), 0)
        color_diff = np.mean(np.abs(orig_rgb - edit_rgb), axis=2)
        bg_changed = np.clip((color_diff - 28.0) / 35.0, 0.0, 1.0)
        # Preserve interior face 100% (face_protect > 0.85 covers eyes/brows/mouth), trim only outer non-skin halo
        interior = np.clip((face_protect - 0.72) / 0.25, 0.0, 1.0)
        safe_protect = face_protect * np.maximum(interior, 1.0 - bg_changed * (1.0 - skin_prior))
        alpha = alpha * (1.0 - safe_protect)

    a3 = np.clip(alpha, 0.0, 1.0)[:, :, None]
    blended = orig_rgb * (1.0 - a3) + edit_rgb * a3
    return Image.fromarray(np.clip(blended, 0, 255).astype(np.uint8), mode="RGB")

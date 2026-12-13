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

        # 1. Build lip mask (keep lips naturally rosy) + nose 3D structure protection (zero wax mannequin!)
        lip_mask = np.zeros((h, w), dtype=np.float32)
        nose_prot = np.zeros((h, w), dtype=np.float32)
        head_region = np.zeros((h, w), dtype=np.float32)
        if face_landmarks_list:
            for landmarks in face_landmarks_list:
                lip_poly = _poly_points(landmarks, LIPS_OUTER_IDX, w, h)
                if len(lip_poly) >= 3:
                    cv2.fillConvexPoly(lip_mask, lip_poly, 1.0)
                nose_poly = _poly_points(landmarks, NOSE_WING_PROTECT_IDX, w, h)
                if len(nose_poly) >= 3:
                    cv2.fillConvexPoly(nose_prot, nose_poly, 1.0)
                pts = np.array([[int(round(p.x * w)), int(round(p.y * h))] for p in landmarks], dtype=np.int32)
                bx, by, bfw, bfh = cv2.boundingRect(pts)
                cv2.ellipse(
                    head_region,
                    (bx + bfw // 2, int(by + bfh * 0.52)),
                    (int(bfw * 0.92), int(bfh * 0.95)),
                    0, 0, 360, 1.0, -1,
                )

        lk = max(5, int(ref_fw * 0.022) | 1)
        lip_mask = cv2.GaussianBlur(lip_mask, (lk, lk), 0)
        nk = max(7, int(ref_fw * 0.042) | 1)
        nose_prot = cv2.GaussianBlur(nose_prot, (nk, nk), 0)
        smooth_mask = skin_mask * (1.0 - 0.48 * nose_prot)

        # Full-head seamless skin color mask (upper forehead + hairline + ears + neck -> ZERO mask line!)
        hr_k = max(15, int(ref_fw * 0.14) | 1)
        head_region = cv2.GaussianBlur(head_region, (hr_k, hr_k), 0)
        skin_prior = _skin_color_prior_mask(rgb)
        sp_k = max(9, int(ref_fw * 0.035) | 1)
        full_skin_color_mask = cv2.GaussianBlur(skin_prior, (sp_k, sp_k), 0) * head_region
        full_skin_color_mask = full_skin_color_mask * (1.0 - np.clip(eye_mask * 1.5 + lip_mask * 1.2, 0.0, 1.0))

        # =====================================================================
        # Stage A: Seamless Full-Head Skin Color-Cast Neutralization & Exposure Rescue
        # (Fixes harsh red/orange sunburn, stage cast & dim skin across forehead/ears/neck with ZERO edge!)
        # =====================================================================
        work_f32 = rgb_f32
        if cfg.even_tone > 0.01:
            et = min(1.0, cfg.even_tone / 0.55)  # 1.0 at default 0.55, scales smoothly 0..1.8x
            lab0 = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
            skin_sel = skin_mask > 0.35
            skin_L = float(np.median(lab0[:, :, 0][skin_sel])) if skin_sel.any() else 155.0
            l_lift = float(np.clip((165.0 - skin_L) * 0.38, 2.5, 14.0)) * min(1.3, et)
            hl_guard = np.clip((236.0 - lab0[:, :, 0]) / 120.0, 0.0, 1.0)

            # Calm harsh blotchy redness (a*) & excessive orange/yellow cast (b*) seamlessly across entire head+neck
            red_excess = np.clip(lab0[:, :, 1] - 137.0, 0.0, 34.0)
            orange_excess = np.clip(lab0[:, :, 2] - 147.0, 0.0, 34.0)
            lab0[:, :, 1] = lab0[:, :, 1] - red_excess * (0.38 * min(1.4, et)) * full_skin_color_mask
            lab0[:, :, 2] = lab0[:, :, 2] - orange_excess * (0.30 * min(1.4, et)) * full_skin_color_mask
            lab0[:, :, 0] = np.clip(lab0[:, :, 0] + l_lift * hl_guard * full_skin_color_mask, 0.0, 255.0)

            # Smooth blotchy red/yellow chrominance patches seamlessly across full head skin
            ab_sigma = max(12.0, min(46.0, ref_fw * 0.05))
            a_sm = cv2.GaussianBlur(lab0[:, :, 1], (0, 0), ab_sigma)
            b_sm = cv2.GaussianBlur(lab0[:, :, 2], (0, 0), ab_sigma)
            ab_a = min(0.75, 0.55 * et)
            ab_b = min(0.68, 0.48 * et)
            lab0[:, :, 1] = lab0[:, :, 1] * (1.0 - ab_a * full_skin_color_mask) + a_sm * (ab_a * full_skin_color_mask)
            lab0[:, :, 2] = lab0[:, :, 2] * (1.0 - ab_b * full_skin_color_mask) + b_sm * (ab_b * full_skin_color_mask)
            work_f32 = cv2.cvtColor(np.clip(lab0, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

        # =====================================================================
        # Stage B: Flaw-Gated Three-Band Frequency Separation + Oil-Shine Matte
        # (Healthy skin keeps real 3D contour & pores; actual flaws/creases/oil glare get targeted healing!)
        # =====================================================================
        pore_sigma = max(1.2, min(2.2, ref_fw * 0.0026))
        pore_blur = cv2.GaussianBlur(work_f32, (0, 0), pore_sigma)
        ultra_high_pores = work_f32 - pore_blur

        low_sigma = max(10.0, min(38.0, ref_fw * 0.036))
        low_base = _edge_preserving_smooth(pore_blur, sigma_spatial=low_sigma, sigma_color=40.0, passes=1)
        mid_band = pore_blur - low_base

        fine_sigma = max(5.0, min(20.0, ref_fw * 0.017))
        fine_base = _edge_preserving_smooth(pore_blur, sigma_spatial=fine_sigma, sigma_color=28.0, passes=1)
        fine_band = pore_blur - fine_base

        # Flaw-gated smoothing: healthy cheek keeps ~64% 3D contour; rough creases/spots soften cleanly down to ~24%
        sm_scale = min(1.5, cfg.smoothness / 0.55) if cfg.smoothness > 0.01 else 0.0
        flaw_mag = np.mean(np.abs(mid_band), axis=2)
        flaw_gate = np.clip((flaw_mag - 2.2) / 13.0, 0.0, 1.0)
        flaw_gate = cv2.GaussianBlur(flaw_gate, (9, 9), 0)[:, :, None]
        mid_keep = np.clip(1.0 - (0.36 + 0.40 * flaw_gate) * sm_scale, 0.14, 1.0)
        mid_smoothed = mid_band * mid_keep

        # Localized Dodge & Burn ONLY on small dark spots/deep creases + strong matte oil-shine removal
        oil_matte = np.zeros_like(mid_band)
        if cfg.blemish_removal > 0.01:
            bl_scale = min(1.5, cfg.blemish_removal / 0.55)
            dark_dip = np.clip(-fine_band, 0.0, 36.0)
            dip_w = np.clip((dark_dip - 1.5) / 8.0, 0.0, 1.0)
            dodge_lift = dark_dip * dip_w * (0.65 * bl_scale)

            oil_spike = np.clip(mid_band - 5.5, 0.0, 48.0)
            oil_matte = oil_spike * (0.62 * bl_scale)
            mid_smoothed = mid_smoothed + dodge_lift - oil_matte

        # Targeted Under-Eye Tear-Trough / Dark Bag Softening
        low_final = low_base
        if cfg.blemish_removal > 0.01 and float(under_eye_mask.max()) > 0.05:
            bl_scale = min(1.5, cfg.blemish_removal / 0.55)
            lab_u = cv2.cvtColor(np.clip(low_base, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
            hl_u = np.clip((235.0 - lab_u[:, :, 0]) / 120.0, 0.0, 1.0)
            lab_u[:, :, 0] = np.clip(lab_u[:, :, 0] + under_eye_mask * (10.5 * bl_scale) * hl_u, 0.0, 255.0)
            lab_u[:, :, 1] = lab_u[:, :, 1] - under_eye_mask * np.clip(lab_u[:, :, 1] - 133.0, 0.0, 18.0) * (0.35 * bl_scale)
            low_final = cv2.cvtColor(np.clip(lab_u, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB).astype(np.float32)

        # Organic Micro-Pore Preservation (lifelike tactile skin pores!)
        pores_final = ultra_high_pores * (1.04 * cfg.texture_preserve)
        reconstructed = np.clip(low_final + mid_smoothed + pores_final, 0.0, 255.0)

        # Apply oil-shine matte seamlessly across upper forehead too so greasy forehead glare vanishes cleanly!
        forehead_matte = np.clip(work_f32 - oil_matte * 0.72, 0.0, 255.0)
        base_with_matte = work_f32 * (1.0 - full_skin_color_mask[:, :, None]) + forehead_matte * full_skin_color_mask[:, :, None]

        m_sm = smooth_mask[:, :, None]
        out_f32 = base_with_matte * (1.0 - m_sm) + reconstructed * m_sm

        # Stage C: Crisp Natural Eye Catchlight & Iris Clarity (strictly inside eyes)
        if cfg.eye_brighten > 0.01 and float(eye_mask.max()) > 0.05:
            eb_scale = min(1.6, cfg.eye_brighten / 0.45)
            eye_blur = cv2.GaussianBlur(out_f32, (0, 0), max(1.0, ref_fw * 0.005))
            eye_sharp = out_f32 + (out_f32 - eye_blur) * (0.60 * eb_scale)
            eye_lit = np.clip(eye_sharp * (1.0 + 0.08 * eb_scale) + 6.0 * eb_scale, 0.0, 255.0)
            em3 = eye_mask[:, :, None]
            out_f32 = out_f32 * (1.0 - em3) + eye_lit * em3

        # Stage D: Subtle Natural Teeth Brightening (strictly bright tooth pixels inside inner mouth)
        if cfg.eye_brighten > 0.01 and float(teeth_mask.max()) > 0.05:
            eb_scale = min(1.6, cfg.eye_brighten / 0.45)
            lab_t = cv2.cvtColor(np.clip(out_f32, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
            bright_teeth = np.clip((lab_t[:, :, 0] - 115.0) / 45.0, 0.0, 1.0) * teeth_mask
            lab_t[:, :, 0] = np.clip(lab_t[:, :, 0] + bright_teeth * (7.0 * eb_scale), 0.0, 255.0)
            lab_t[:, :, 2] = np.clip(lab_t[:, :, 2] - bright_teeth * (5.0 * eb_scale), 0.0, 255.0)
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

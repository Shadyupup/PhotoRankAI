"""
PhotoRank AI v2.0 — Local Visual Culling, SQLite Catalog, Tier-0/2 Retouching & XMP Server.
Runs locally on http://127.0.0.1:8100 (Apple MPS / CUDA / CPU).
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

from catalog_db import CatalogDB
from comfyui_client import DEFAULT_COMFYUI_URL, check_comfyui_status, run_comfyui_relight
from preference_learner import apply_preference_rerank, train_preference_head
from image_io import (
    extract_capture_time,
    get_preview_payload,
    load_image_fast,
    load_image_from_bytes,
    load_image_fullres,
    validate_image_path,
)
from retouch_tier0 import (
    Tier0RetouchParams,
    build_face_masks,
    composite_with_face_lock,
    retouch_portrait_tier0,
)
from scorer_v2 import PhotoScorerV2, cluster_bursts, plan_smart_cull
from xmp_exporter import write_xmp_for_photos

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# Global singletons
scorer: Optional[PhotoScorerV2] = None
catalog: Optional[CatalogDB] = None


def get_catalog() -> CatalogDB:
    global catalog
    if catalog is None:
        catalog = CatalogDB()
    return catalog


@asynccontextmanager
async def lifespan(app: FastAPI):
    global scorer, catalog
    logger.info("Starting PhotoRank AI v2.0 backend...")
    start = time.time()
    catalog = CatalogDB()
    scorer = PhotoScorerV2()
    logger.info(f"PhotoRank v2 backend initialized in {time.time() - start:.1f}s")
    yield
    logger.info("Shutting down PhotoRank v2 backend...")
    if catalog is not None:
        catalog.close()
        catalog = None
    scorer = None


app = FastAPI(
    title="PhotoRank AI v2 Local Engine",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
        "null",  # Electron file:// production window
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =============================================================================
# Health & Legacy-Compatible Core Endpoints
# =============================================================================

@app.get("/health")
async def health():
    db = get_catalog()
    return {
        "status": "ok",
        "version": "2.0.0",
        "engine": "siglip2+mediapipe+apple_vision",
        "models_loaded": scorer is not None,
        "vision_model": scorer.vision.model_name if scorer else None,
        "apple_vision": scorer.apple_vision.available if scorer else False,
        "catalog": db.get_summary_stats(),
    }


class DashScopeProxyRequest(BaseModel):
    api_key: str
    payload: dict


@app.post("/api/proxy/dashscope")
async def proxy_dashscope(req: DashScopeProxyRequest):
    """Proxy requests to DashScope image editing API (handles browser CORS + async polling)."""
    import httpx

    DASHSCOPE_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/image2image/image-synthesis"
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                DASHSCOPE_URL,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {req.api_key}",
                    "X-DashScope-Async": "enable",
                },
                json=req.payload,
            )
            if response.status_code != 200:
                logger.error(f"DashScope API error: {response.status_code} {response.text}")
                return JSONResponse(status_code=response.status_code, content={"error": response.text})

            result = response.json()
            task_id = result.get("output", {}).get("task_id")
            if not task_id:
                return result

            TASK_URL = f"https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}"
            for _ in range(60):
                await asyncio.sleep(2)
                status_resp = await client.get(
                    TASK_URL,
                    headers={"Authorization": f"Bearer {req.api_key}"},
                )
                if status_resp.status_code != 200:
                    continue
                status_data = status_resp.json()
                task_status = status_data.get("output", {}).get("task_status")
                if task_status == "SUCCEEDED":
                    return status_data
                if task_status in ("FAILED", "UNKNOWN"):
                    return JSONResponse(status_code=500, content={"error": f"DashScope task failed: {status_data}"})

            return JSONResponse(status_code=504, content={"error": "DashScope task timed out"})
    except Exception as e:
        logger.error(f"DashScope proxy error: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/score")
async def score_photos(
    file_ids: List[str] = Form(...),
    files: Optional[List[UploadFile]] = File(None),
    file_paths: Optional[List[str]] = Form(None),
    file_names: Optional[List[str]] = Form(None),
    lang: Optional[str] = Form("en"),
):
    """
    Score photos using PhotoRank v2 calibrated local engine (SigLIP2 + Apple Vision + MediaPipe).
    Now natively supports RAW file paths via `rawpy` embedded preview extraction,
    and automatically indexes results + embeddings into local SQLite catalog.
    """
    if scorer is None:
        return JSONResponse(status_code=503, content={"error": "Models not loaded yet. Please wait."})

    use_paths = file_paths is not None and len(file_paths) > 0
    use_blobs = files is not None and len(files) > 0

    if not use_paths and not use_blobs:
        return JSONResponse(status_code=400, content={"error": "Must provide either 'files' or 'file_paths'"})
    if use_blobs and len(files) != len(file_ids):
        return JSONResponse(status_code=400, content={"error": f"Mismatch: {len(files)} files vs {len(file_ids)} IDs"})
    if use_paths and len(file_paths) != len(file_ids):
        return JSONResponse(status_code=400, content={"error": f"Mismatch: {len(file_paths)} file_paths vs {len(file_ids)} IDs"})

    images = []
    meta_by_id: Dict[str, Dict[str, Any]] = {}

    if use_paths:
        for idx, (fp, fid) in enumerate(zip(file_paths, file_ids)):
            name = (file_names[idx] if file_names and idx < len(file_names) else os.path.basename(fp))
            meta_by_id[fid] = {
                "name": name,
                "file_path": fp,
                "capture_time": extract_capture_time(fp),
            }
            path_err = validate_image_path(fp)
            if path_err:
                logger.error(f"Path validation failed for {fp}: {path_err}")
                images.append(None)
                continue
            try:
                img = load_image_fast(fp, max_side=1280)
                images.append((fid, img))
            except Exception as e:
                logger.error(f"Failed to load image from path {fp}: {e}")
                images.append(None)
    else:
        for idx, (up_file, fid) in enumerate(zip(files, file_ids)):
            name = (file_names[idx] if file_names and idx < len(file_names) else (up_file.filename or fid))
            meta_by_id[fid] = {"name": name, "file_path": None, "capture_time": 0.0}
            try:
                data = await up_file.read()
                img = load_image_from_bytes(data)
                images.append((fid, img))
            except Exception as e:
                logger.error(f"Failed to load image blob {fid}: {e}")
                images.append(None)

    valid_images = [(fid, img) for item in images if item is not None for fid, img in [item]]
    failed_ids = [file_ids[i] for i, item in enumerate(images) if item is None]

    results = scorer.score_batch(valid_images, lang=lang or "en") if valid_images else []

    # Persist into SQLite vector catalog
    db = get_catalog()
    db_records = []
    for r in results:
        fid = r["file_id"]
        m = meta_by_id.get(fid, {})
        db_records.append(
            {
                "id": fid,
                "name": m.get("name") or fid,
                "file_path": m.get("file_path"),
                "capture_time": m.get("capture_time") or 0.0,
                "score": r["score"],
                "tech_score": r.get("tech_score", 0.0),
                "aes_score": r.get("aes_score", 0.0),
                "face_score": r.get("face_score"),
                "face_count": r.get("face_count", 0),
                "eye_blink_score": r.get("eye_blink_score", 0.0),
                "smile_score": r.get("smile_score", 0.0),
                "eye_sharpness": r.get("eye_sharpness", 0.0),
                "is_utility": r.get("is_utility", False),
                "flags": r.get("flags", []),
                "face_boxes": r.get("face_boxes", []),
                "reason": r.get("reason", ""),
                "tags": r.get("tags", []),
                "embedding": r.get("clip_embedding"),
            }
        )
    if db_records:
        db.upsert_photos(db_records)

    for fid in failed_ids:
        results.append(
            {
                "file_id": fid,
                "score": 5.0,
                "reason": "Failed to load image",
                "flags": ["load_error"],
            }
        )

    return {"results": results}


@app.get("/api/preview")
async def get_preview(path: str):
    err = validate_image_path(path)
    if err:
        return JSONResponse(status_code=400, content={"error": err})
    try:
        payload, mime_type, serve_directly = get_preview_payload(path)
        if serve_directly:
            return FileResponse(path, media_type=mime_type)
        return Response(content=payload, media_type=mime_type)
    except Exception as e:
        logger.error(f"Preview failed for {path}: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


class ClusteringRequest(BaseModel):
    items: List[dict]
    threshold: float = 0.91
    time_window_sec: Optional[float] = None


@app.post("/api/cluster")
async def cluster_photos(req: ClusteringRequest):
    if not req.items:
        return {"clusters": []}
    try:
        clusters = cluster_bursts(
            req.items,
            similarity_threshold=req.threshold,
            time_window_sec=req.time_window_sec,
        )
        return {"clusters": clusters}
    except Exception as e:
        logger.error(f"Clustering failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


# =============================================================================
# v2.0 Catalog, Semantic Search, Smart Culling & Undo Endpoints
# =============================================================================

@app.get("/api/v2/catalog/stats")
async def v2_catalog_stats():
    return get_catalog().get_summary_stats()


@app.post("/api/v2/catalog/clear")
async def v2_catalog_clear():
    get_catalog().clear_all()
    return {"status": "cleared"}


class SemanticSearchRequest(BaseModel):
    query: Optional[str] = None
    candidate_ids: Optional[List[str]] = None
    min_score: Optional[float] = None
    pick_status: Optional[str] = None
    exclude_flags: Optional[List[str]] = None
    has_face: Optional[bool] = None
    min_smile: Optional[float] = None
    top_k: int = 100
    min_similarity: float = 0.05


@app.post("/api/v2/catalog/search")
async def v2_catalog_search(req: SemanticSearchRequest):
    db = get_catalog()
    filtered = db.list_photos(
        ids=req.candidate_ids,
        min_score=req.min_score,
        pick_status=req.pick_status,
        exclude_flags=req.exclude_flags,
        has_face=req.has_face,
        min_smile=req.min_smile,
    )

    if req.query and req.query.strip():
        if scorer is None:
            return JSONResponse(status_code=503, content={"error": "Vision encoder not ready"})
        q_emb = scorer.encode_text(req.query.strip())
        candidate_ids = [p["id"] for p in filtered]
        if not candidate_ids:
            return {"query": req.query, "count": 0, "photos": []}
        ranked = db.semantic_rank(q_emb, candidate_ids=candidate_ids, top_k=req.top_k)
        ranked = [p for p in ranked if p.get("semantic_similarity", 0.0) >= req.min_similarity]
        return {"query": req.query, "count": len(ranked), "photos": ranked}

    return {"query": None, "count": len(filtered[: req.top_k]), "photos": filtered[: req.top_k]}


class CullPlanRequest(BaseModel):
    photo_ids: Optional[List[str]] = None
    target_count: Optional[int] = None
    target_ratio: Optional[float] = None
    min_score: float = 0.0
    exclude_flags: Optional[List[str]] = Field(
        default_factory=lambda: ["eyes_closed", "eye_out_of_focus", "blurry", "utility_image"]
    )
    dedupe_bursts: bool = True
    burst_threshold: float = 0.91
    has_face: Optional[bool] = None
    min_smile: Optional[float] = None
    intent_query: Optional[str] = None
    diversity_lambda: float = 0.72


@app.post("/api/v2/cull/plan")
async def v2_cull_plan(req: CullPlanRequest):
    """Non-destructive culling plan preview — returns exact pick/reject breakdown and close-tie review groups."""
    db = get_catalog()
    photos = db.list_photos(ids=req.photo_ids, include_embedding=True)
    if not photos:
        return {
            "total_input": 0,
            "picked_count": 0,
            "rejected_count": 0,
            "picked_ids": [],
            "rejected_ids": [],
            "rejection_breakdown": {},
            "burst_groups": [],
            "needs_review_groups": [],
        }

    q_emb = None
    if req.intent_query and req.intent_query.strip() and scorer is not None:
        q_emb = scorer.encode_text(req.intent_query.strip())

    plan = plan_smart_cull(
        photos=photos,
        target_count=req.target_count,
        target_ratio=req.target_ratio,
        min_score=req.min_score,
        exclude_flags=req.exclude_flags,
        dedupe_bursts=req.dedupe_bursts,
        burst_threshold=req.burst_threshold,
        has_face=req.has_face,
        min_smile=req.min_smile,
        query_embedding=q_emb,
        diversity_lambda=req.diversity_lambda,
    )
    return plan


class CullApplyRequest(BaseModel):
    action: str = "cull_apply"
    summary: str = "Apply cull decision"
    picked_ids: List[str] = Field(default_factory=list)
    rejected_ids: List[str] = Field(default_factory=list)
    unflagged_ids: List[str] = Field(default_factory=list)
    ratings: Optional[Dict[str, int]] = None
    burst_groups: Optional[List[Dict[str, Any]]] = None


@app.post("/api/v2/cull/apply")
async def v2_cull_apply(req: CullApplyRequest):
    updates_map: Dict[str, Dict[str, Any]] = {}

    for pid in req.picked_ids:
        updates_map.setdefault(pid, {"id": pid})["pick_status"] = "picked"
    for pid in req.rejected_ids:
        updates_map.setdefault(pid, {"id": pid})["pick_status"] = "rejected"
    for pid in req.unflagged_ids:
        updates_map.setdefault(pid, {"id": pid})["pick_status"] = "unflagged"
    if req.ratings:
        for pid, r in req.ratings.items():
            updates_map.setdefault(pid, {"id": pid})["rating"] = max(0, min(5, int(r)))
    if req.burst_groups:
        for grp in req.burst_groups:
            gid = grp.get("group_id")
            for mid in grp.get("member_ids") or []:
                updates_map.setdefault(mid, {"id": mid})["burst_group_id"] = gid

    applied = get_catalog().apply_updates_with_undo(
        action=req.action,
        summary=req.summary,
        updates=list(updates_map.values()),
    )
    return {"applied": applied, "stats": get_catalog().get_summary_stats()}


@app.post("/api/v2/history/undo")
async def v2_history_undo():
    res = get_catalog().undo_last()
    if not res:
        return {"undone": False, "message": "Nothing to undo"}
    return {"undone": True, **res, "stats": get_catalog().get_summary_stats()}


# =============================================================================
# v2.0 Personal Aesthetic Preference Flywheel Endpoints
# =============================================================================

@app.get("/api/v2/preferences/status")
async def v2_preferences_status():
    model = get_catalog().get_preference_model()
    if not model:
        return {"active": False, "sample_count": 0}
    return {
        "active": True,
        "sample_count": model.get("sample_count", 0),
        "positive_count": model.get("positive_count", 0),
        "negative_count": model.get("negative_count", 0),
        "train_accuracy": model.get("train_accuracy"),
    }


@app.post("/api/v2/preferences/train")
async def v2_preferences_train():
    """Train local Ridge Regression aesthetic head from user's picks, rejections, and star ratings."""
    db = get_catalog()
    photos = db.list_photos(include_embedding=True)
    result = train_preference_head(photos)
    if result.get("trained"):
        db.save_preference_model(result)
        reranked = apply_preference_rerank(photos, result["weights"], result["bias"])
        return {
            "trained": True,
            "sample_count": result["sample_count"],
            "positive_count": result["positive_count"],
            "negative_count": result["negative_count"],
            "train_accuracy": result["train_accuracy"],
            "reranked": reranked,
        }
    return result


@app.post("/api/v2/preferences/rerank")
async def v2_preferences_rerank():
    """Score catalog photos using the saved personal aesthetic preference model."""
    db = get_catalog()
    model = db.get_preference_model()
    if not model or not model.get("weights"):
        return JSONResponse(status_code=400, content={"error": "No trained preference model yet. Pick/reject at least 4 photos first."})
    photos = db.list_photos(include_embedding=True)
    reranked = apply_preference_rerank(photos, model["weights"], float(model.get("bias", 0.0)))
    return {"count": len(reranked), "reranked": reranked}


# =============================================================================
# v2.0 Three-Tier Portrait & Background Retouching Endpoints
# =============================================================================

@app.post("/api/v2/retouch/tier0")
async def v2_retouch_tier0(
    file: Optional[UploadFile] = File(None),
    file_path: Optional[str] = Form(None),
    smoothness: float = Form(0.55),
    blemish_removal: float = Form(0.55),
    texture_preserve: float = Form(0.92),
    even_tone: float = Form(0.55),
    eye_brighten: float = Form(0.45),
    global_tone: float = Form(0.18),
):
    """
    Tier 0: Full-resolution deterministic portrait retouching (Frequency Separation + Local Dodge & Burn).
    Zero cloud cost, zero face drift, preserves pores & full megapixels.
    """
    try:
        if file_path:
            err = validate_image_path(file_path)
            if err:
                return JSONResponse(status_code=400, content={"error": err})
            img = load_image_fullres(file_path)
        elif file is not None:
            img = load_image_from_bytes(await file.read())
        else:
            return JSONResponse(status_code=400, content={"error": "Provide file or file_path"})

        landmarks = scorer.detect_landmarks(img) if scorer is not None else []
        params = Tier0RetouchParams(
            smoothness=max(0.0, min(1.0, smoothness)),
            blemish_removal=max(0.0, min(1.0, blemish_removal)),
            texture_preserve=max(0.5, min(1.0, texture_preserve)),
            even_tone=max(0.0, min(1.0, even_tone)),
            eye_brighten=max(0.0, min(1.0, eye_brighten)),
            global_tone=max(0.0, min(1.0, global_tone)),
        )
        out_img, meta = retouch_portrait_tier0(img, face_landmarks_list=landmarks, params=params)

        buf = io.BytesIO()
        out_img.save(buf, format="JPEG", quality=95, subsampling=0)
        return Response(
            content=buf.getvalue(),
            media_type="image/jpeg",
            headers={"X-PhotoRank-Retouch-Meta": json.dumps(meta)},
        )
    except Exception as e:
        logger.error(f"Tier 0 retouch failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.post("/api/v2/retouch/composite-mask")
async def v2_retouch_composite_mask(
    edited_file: UploadFile = File(...),
    original_file: Optional[UploadFile] = File(None),
    original_path: Optional[str] = Form(None),
    mask_file: Optional[UploadFile] = File(None),
    protect_faces: bool = Form(True),
):
    """
    Safely composite a Tier 1 (Nano Banana 3) or Tier 2 (ComfyUI) image back onto the
    full-resolution original while locking facial pixels so identity and resolution never degrade.
    """
    try:
        if original_path:
            err = validate_image_path(original_path)
            if err:
                return JSONResponse(status_code=400, content={"error": err})
            orig_img = load_image_fullres(original_path)
        elif original_file is not None:
            orig_img = load_image_from_bytes(await original_file.read())
        else:
            return JSONResponse(status_code=400, content={"error": "Provide original_file or original_path"})

        edited_img = load_image_from_bytes(await edited_file.read())
        mask_img = load_image_from_bytes(await mask_file.read()) if mask_file is not None else None
        landmarks = scorer.detect_landmarks(orig_img) if (protect_faces and scorer is not None) else []

        blended = composite_with_face_lock(
            original_fullres=orig_img,
            edited_image=edited_img,
            face_landmarks_list=landmarks,
            edit_mask=mask_img,
            protect_faces=protect_faces,
        )

        buf = io.BytesIO()
        blended.save(buf, format="JPEG", quality=95, subsampling=0)
        return Response(content=buf.getvalue(), media_type="image/jpeg")
    except Exception as e:
        logger.error(f"Composite-mask failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/v2/comfyui/status")
async def v2_comfyui_status(url: str = Query(default=DEFAULT_COMFYUI_URL)):
    return await check_comfyui_status(url)


@app.post("/api/v2/retouch/tier2")
async def v2_retouch_tier2_comfyui(
    file: Optional[UploadFile] = File(None),
    file_path: Optional[str] = Form(None),
    lighting_prompt: str = Form("warm golden hour sunset rim light, cinematic natural portrait"),
    comfyui_url: str = Form(DEFAULT_COMFYUI_URL),
    denoise: float = Form(0.45),
    protect_faces: bool = Form(True),
    custom_workflow_json: Optional[str] = Form(None),
):
    """
    Tier 2: Optional local ComfyUI relighting (IC-Light / custom workflow JSON).
    Optionally restores full-res Tier 0 face clarity afterward via `protect_faces=True`.
    """
    try:
        if file_path:
            err = validate_image_path(file_path)
            if err:
                return JSONResponse(status_code=400, content={"error": err})
            orig_img = load_image_fullres(file_path)
        elif file is not None:
            orig_img = load_image_from_bytes(await file.read())
        else:
            return JSONResponse(status_code=400, content={"error": "Provide file or file_path"})

        custom_wf = json.loads(custom_workflow_json) if custom_workflow_json else None
        # Feed reasonable resolution to ComfyUI (max 1536px) to avoid OOM, then composite back cleanly
        comfy_input = orig_img.copy()
        comfy_input.thumbnail((1536, 1536), Image.Resampling.LANCZOS)

        relit_img = await run_comfyui_relight(
            image=comfy_input,
            lighting_prompt=lighting_prompt,
            base_url=comfyui_url,
            custom_workflow=custom_wf,
            denoise=denoise,
        )

        if protect_faces and scorer is not None:
            landmarks = scorer.detect_landmarks(orig_img)
            # Blend relit background/atmosphere while subtly anchoring original face geometry
            final_img = composite_with_face_lock(
                original_fullres=orig_img,
                edited_image=relit_img,
                face_landmarks_list=landmarks,
                protect_faces=False,  # Resize to full-res cleanly first
            )
            # Softly blend 40% of original face pixels back so lighting harmonizes without changing face
            if landmarks:
                orig_np = np.array(orig_img, dtype="float32")
                relit_np = np.array(final_img, dtype="float32")
                _, _, face_mask, _ = build_face_masks(orig_np.astype("uint8"), landmarks)
                m3 = (face_mask * 0.40)[:, :, None]
                merged = relit_np * (1.0 - m3) + orig_np * m3
                final_img = Image.fromarray(np.clip(merged, 0, 255).astype("uint8"), mode="RGB")
        else:
            final_img = relit_img

        buf = io.BytesIO()
        final_img.save(buf, format="JPEG", quality=95, subsampling=0)
        return Response(content=buf.getvalue(), media_type="image/jpeg")
    except Exception as e:
        logger.error(f"Tier 2 ComfyUI relight failed: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


# =============================================================================
# v2.0 Standard Adobe XMP Sidecar Export
# =============================================================================

class XmpExportRequest(BaseModel):
    photo_ids: Optional[List[str]] = None
    photos: Optional[List[Dict[str, Any]]] = None
    output_dir: Optional[str] = None
    picked_only: bool = False


@app.post("/api/v2/export/xmp")
async def v2_export_xmp(req: XmpExportRequest):
    """Export non-destructive Adobe XMP sidecars for Lightroom / Capture One."""
    if req.photos is not None:
        items = req.photos
    else:
        items = get_catalog().list_photos(
            ids=req.photo_ids,
            pick_status="picked" if req.picked_only else None,
        )
    if not items:
        return {"written_count": 0, "skipped_count": 0, "written_paths": [], "skipped": []}
    return write_xmp_for_photos(items, output_dir=req.output_dir)


if __name__ == "__main__":
    import multiprocessing
    import uvicorn

    multiprocessing.freeze_support()
    uvicorn.run(app, host="127.0.0.1", port=8100, log_level="info")

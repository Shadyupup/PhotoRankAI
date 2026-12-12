#!/usr/bin/env python3
"""
PhotoRank AI v2.0 — Standard MCP (Model Context Protocol) Stdio Server.

Exposes PhotoRank AI's local culling engine, SigLIP2 semantic search, personal preference
flywheel, Tier 0 portrait retouching, optional Tier 2 ComfyUI relighting, undoable catalog
operations, and Lightroom/Capture One XMP export to ANY MCP-compatible agent host
(Antigravity, Claude Code, Codex CLI, OpenCode, Goose, etc.).

Run directly:
    backend/venv/bin/python backend/mcp_server.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure backend directory is importable regardless of working directory
BACKEND_DIR = str(Path(__file__).resolve().parent)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from catalog_db import CatalogDB
from comfyui_client import DEFAULT_COMFYUI_URL, check_comfyui_status, run_comfyui_relight
from image_io import (
    ALLOWED_IMAGE_EXTENSIONS,
    extract_capture_time,
    load_image_fast,
    load_image_fullres,
    validate_image_path,
)
from preference_learner import apply_preference_rerank, train_preference_head
from retouch_tier0 import Tier0RetouchParams, retouch_portrait_tier0
from scorer_v2 import PhotoScorerV2, plan_smart_cull
from xmp_exporter import write_xmp_for_photos

# Lazy singletons so MCP startup is instantaneous (<50ms)
_db: Optional[CatalogDB] = None
_scorer: Optional[PhotoScorerV2] = None


def _get_db() -> CatalogDB:
    global _db
    if _db is None:
        _db = CatalogDB()
    return _db


def _get_scorer() -> PhotoScorerV2:
    global _scorer
    if _scorer is None:
        _scorer = PhotoScorerV2()
    return _scorer


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "photorank_status",
        "description": "Inspect PhotoRank AI v2 local catalog stats (total, picked, rejected, blinks, undo depth) and personal preference model status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "photorank_import_and_score",
        "description": "Scan a local folder of photos (JPG/PNG/RAW CR2/CR3/ARW/NEF/DNG) and score all photos locally using SigLIP2 + MediaPipe blink/eye-focus + Apple Vision, persisting embeddings into SQLite.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder_path": {"type": "string", "description": "Absolute path to folder containing photos."},
                "lang": {"type": "string", "enum": ["en", "zh"], "default": "zh"},
                "limit": {"type": "integer", "description": "Optional max photos to process."},
            },
            "required": ["folder_path"],
        },
    },
    {
        "name": "photorank_search",
        "description": "Search indexed photos using SigLIP2 natural language semantic similarity combined with structured filters (faces, smiles, exclude blinks/blur, min score).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Visual or scene description (English or Chinese)."},
                "has_face": {"type": "boolean"},
                "min_smile": {"type": "number", "description": "Minimum smile score 0.0-1.0."},
                "min_score": {"type": "number"},
                "exclude_flags": {"type": "array", "items": {"type": "string"}},
                "top_k": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "photorank_cull_plan",
        "description": "Create a non-destructive smart culling plan with target count/ratio, blink & blur exclusion, burst deduplication, MMR diversity spread, and optional semantic intent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_count": {"type": "integer"},
                "target_ratio": {"type": "number"},
                "min_score": {"type": "number", "default": 0},
                "dedupe_bursts": {"type": "boolean", "default": True},
                "has_face": {"type": "boolean"},
                "min_smile": {"type": "number"},
                "intent_query": {"type": "string"},
                "exclude_flags": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "photorank_cull_apply",
        "description": "Apply pick/reject statuses and 1-5 star ratings to catalog photos atomically with full undo history (never deletes files on disk).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "picked_ids": {"type": "array", "items": {"type": "string"}},
                "rejected_ids": {"type": "array", "items": {"type": "string"}},
                "ratings": {"type": "object", "additionalProperties": {"type": "integer"}},
            },
        },
    },
    {
        "name": "photorank_undo",
        "description": "Undo the most recent cull/pick/rating operation from the SQLite operation log.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "photorank_train_preferences",
        "description": "Train a local personal aesthetic preference model from the user's picks, rejections, and star ratings, and return personalized score adjustments.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "apply_rerank": {"type": "boolean", "default": False, "description": "If true, also return top personalized rankings."},
            },
        },
    },
    {
        "name": "photorank_retouch_tier0",
        "description": "Run local full-resolution deterministic Tier 0 portrait retouching (Frequency Separation + Dodge & Burn, 100% identity & pore preservation) on an image file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to source photo."},
                "output_path": {"type": "string", "description": "Optional output JPEG path; defaults to <stem>_retouched.jpg next to original."},
                "smoothness": {"type": "number", "default": 0.55},
                "blemish_removal": {"type": "number", "default": 0.50},
                "texture_preserve": {"type": "number", "default": 0.85},
                "even_tone": {"type": "number", "default": 0.35},
                "eye_brighten": {"type": "number", "default": 0.25},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "photorank_comfyui_relight",
        "description": "Trigger optional local ComfyUI (default http://127.0.0.1:8188) IC-Light portrait/background relighting workflow.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "lighting_prompt": {"type": "string"},
                "output_path": {"type": "string"},
                "comfyui_url": {"type": "string", "default": DEFAULT_COMFYUI_URL},
            },
            "required": ["file_path", "lighting_prompt"],
        },
    },
    {
        "name": "photorank_export_xmp",
        "description": "Export non-destructive Adobe XMP sidecars (ratings, Green/Red labels, AI reasons) for Lightroom Classic or Capture One.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_dir": {"type": "string", "description": "Optional target directory; omit to write beside each original photo."},
                "picked_only": {"type": "boolean", "default": False},
                "photo_ids": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
]


def execute_tool(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch an MCP tool call and return a structured JSON-serializable result dict."""
    db = _get_db()

    if name == "photorank_status":
        pref = db.get_preference_model()
        return {
            "catalog": db.get_summary_stats(),
            "preference_model": {
                "active": bool(pref),
                "sample_count": pref.get("sample_count", 0) if pref else 0,
                "train_accuracy": pref.get("train_accuracy") if pref else None,
            },
            "db_path": db.db_path,
        }

    if name == "photorank_import_and_score":
        folder = Path(args["folder_path"]).expanduser().resolve()
        if not folder.is_dir():
            return {"error": f"Not a directory: {folder}"}
        lang = args.get("lang", "zh")
        limit = args.get("limit")

        paths: List[Path] = []
        for root, _, files in os.walk(folder):
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                p = Path(root) / fn
                if p.suffix.lower() in ALLOWED_IMAGE_EXTENSIONS:
                    paths.append(p)
        if limit and limit > 0:
            paths = paths[: int(limit)]

        if not paths:
            return {"scored": 0, "message": "No supported image files found."}

        scorer = _get_scorer()
        batch_images = []
        meta_map: Dict[str, Dict[str, Any]] = {}
        for p in paths:
            fid = f"mcp-{p.name}-{int(p.stat().st_size)}"
            try:
                img = load_image_fast(str(p), max_side=1280)
                batch_images.append((fid, img))
                meta_map[fid] = {
                    "name": p.name,
                    "file_path": str(p),
                    "capture_time": extract_capture_time(str(p)),
                }
            except Exception:
                continue

        results = scorer.score_batch(batch_images, lang=lang)
        records = []
        for r in results:
            m = meta_map[r["file_id"]]
            records.append(
                {
                    "id": r["file_id"],
                    "name": m["name"],
                    "file_path": m["file_path"],
                    "capture_time": m["capture_time"],
                    "score": r["score"],
                    "tech_score": r["tech_score"],
                    "aes_score": r["aes_score"],
                    "face_score": r["face_score"],
                    "face_count": r["face_count"],
                    "eye_blink_score": r["eye_blink_score"],
                    "smile_score": r["smile_score"],
                    "eye_sharpness": r["eye_sharpness"],
                    "is_utility": r["is_utility"],
                    "flags": r["flags"],
                    "face_boxes": r["face_boxes"],
                    "reason": r["reason"],
                    "tags": r["tags"],
                    "embedding": r["clip_embedding"],
                }
            )
        db.upsert_photos(records)
        return {
            "scored": len(records),
            "stats": db.get_summary_stats(),
            "top_5": [
                {"id": r["id"], "name": r["name"], "score": r["score"], "flags": r["flags"], "reason": r["reason"]}
                for r in sorted(records, key=lambda x: x["score"], reverse=True)[:5]
            ],
        }

    if name == "photorank_search":
        filtered = db.list_photos(
            min_score=args.get("min_score"),
            exclude_flags=args.get("exclude_flags"),
            has_face=args.get("has_face"),
            min_smile=args.get("min_smile"),
        )
        top_k = int(args.get("top_k", 20))
        q = (args.get("query") or "").strip()
        if q:
            q_emb = _get_scorer().encode_text(q)
            ids = [p["id"] for p in filtered]
            ranked = db.semantic_rank(q_emb, candidate_ids=ids, top_k=top_k) if ids else []
            return {"query": q, "count": len(ranked), "photos": ranked}
        return {"query": None, "count": len(filtered[:top_k]), "photos": filtered[:top_k]}

    if name == "photorank_cull_plan":
        photos = db.list_photos(include_embedding=True)
        q_emb = None
        intent = (args.get("intent_query") or "").strip()
        if intent:
            q_emb = _get_scorer().encode_text(intent)
        return plan_smart_cull(
            photos=photos,
            target_count=args.get("target_count"),
            target_ratio=args.get("target_ratio"),
            min_score=float(args.get("min_score") or 0.0),
            exclude_flags=args.get("exclude_flags"),
            dedupe_bursts=bool(args.get("dedupe_bursts", True)),
            has_face=args.get("has_face"),
            min_smile=args.get("min_smile"),
            query_embedding=q_emb,
        )

    if name == "photorank_cull_apply":
        updates: Dict[str, Dict[str, Any]] = {}
        for pid in args.get("picked_ids") or []:
            updates.setdefault(pid, {"id": pid})["pick_status"] = "picked"
        for pid in args.get("rejected_ids") or []:
            updates.setdefault(pid, {"id": pid})["pick_status"] = "rejected"
        for pid, r in (args.get("ratings") or {}).items():
            updates.setdefault(pid, {"id": pid})["rating"] = max(0, min(5, int(r)))
        applied = db.apply_updates_with_undo(
            action="mcp_cull_apply",
            summary=args.get("summary") or "MCP cull apply",
            updates=list(updates.values()),
        )
        return {"applied": applied, "stats": db.get_summary_stats()}

    if name == "photorank_undo":
        res = db.undo_last()
        return {"undone": bool(res), **(res or {})}

    if name == "photorank_train_preferences":
        photos = db.list_photos(include_embedding=True)
        trained = train_preference_head(photos)
        if trained.get("trained"):
            db.save_preference_model(trained)
            out: Dict[str, Any] = {k: v for k, v in trained.items() if k != "weights"}
            if args.get("apply_rerank"):
                out["top_personalized"] = apply_preference_rerank(
                    photos, trained["weights"], trained["bias"]
                )[:15]
            return out
        return trained

    if name == "photorank_retouch_tier0":
        fp = args["file_path"]
        err = validate_image_path(fp)
        if err:
            return {"error": err}
        img = load_image_fullres(fp)
        landmarks = _get_scorer().detect_landmarks(img)
        params = Tier0RetouchParams(
            smoothness=float(args.get("smoothness", 0.55)),
            blemish_removal=float(args.get("blemish_removal", 0.50)),
            texture_preserve=float(args.get("texture_preserve", 0.85)),
            even_tone=float(args.get("even_tone", 0.35)),
            eye_brighten=float(args.get("eye_brighten", 0.25)),
        )
        out_img, meta = retouch_portrait_tier0(img, face_landmarks_list=landmarks, params=params)
        src_p = Path(fp)
        out_path = Path(args["output_path"]) if args.get("output_path") else src_p.with_name(f"{src_p.stem}_retouched.jpg")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_img.save(str(out_path), format="JPEG", quality=95, subsampling=0)
        return {"output_path": str(out_path), **meta}

    if name == "photorank_comfyui_relight":
        fp = args["file_path"]
        err = validate_image_path(fp)
        if err:
            return {"error": err}
        comfy_url = args.get("comfyui_url") or DEFAULT_COMFYUI_URL
        st = asyncio.run(check_comfyui_status(comfy_url))
        if not st.get("connected"):
            return {"error": f"ComfyUI not reachable at {comfy_url}", "status": st}
        img = load_image_fullres(fp)
        relit = asyncio.run(run_comfyui_relight(img, args["lighting_prompt"], base_url=comfy_url))
        src_p = Path(fp)
        out_path = Path(args["output_path"]) if args.get("output_path") else src_p.with_name(f"{src_p.stem}_relit.jpg")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        relit.save(str(out_path), format="JPEG", quality=95, subsampling=0)
        return {"output_path": str(out_path), "width": relit.width, "height": relit.height}

    if name == "photorank_export_xmp":
        items = db.list_photos(
            ids=args.get("photo_ids"),
            pick_status="picked" if args.get("picked_only") else None,
        )
        return write_xmp_for_photos(items, output_dir=args.get("output_dir"))

    raise KeyError(f"Unknown tool: {name}")


def _send_rpc(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_mcp_stdio() -> None:
    """Newline-delimited JSON-RPC 2.0 MCP Stdio server loop."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        msg_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if msg_id is None:
            # Notification (e.g. notifications/initialized) — no response expected
            continue

        if method == "initialize":
            _send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "photorank-ai-mcp", "version": "2.0.0"},
                    },
                }
            )
        elif method == "ping":
            _send_rpc({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            _send_rpc({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            tname = params.get("name", "")
            targs = params.get("arguments") or {}
            try:
                res = execute_tool(tname, targs)
                _send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}]},
                    }
                )
            except KeyError as e:
                _send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32601, "message": str(e)},
                    }
                )
            except Exception as e:
                _send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Tool execution error: {e}"}],
                            "isError": True,
                        },
                    }
                )
        else:
            _send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            )


if __name__ == "__main__":
    handle_mcp_stdio()

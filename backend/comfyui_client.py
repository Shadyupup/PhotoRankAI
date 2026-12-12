"""
Tier 2 Optional Local ComfyUI Bridge (e.g. http://127.0.0.1:8188).
Keeps ComfyUI strictly pluggable — never bundled into the desktop app — while enabling
power users to invoke local IC-Light relighting or custom portrait/background workflows.
"""
from __future__ import annotations

import asyncio
import copy
import io
import logging
import os
import uuid
from typing import Any, Dict, Optional

import httpx
from PIL import Image

logger = logging.getLogger(__name__)

DEFAULT_COMFYUI_URL = os.environ.get("PHOTORANK_COMFYUI_URL", "http://127.0.0.1:8188")


async def check_comfyui_status(base_url: str = DEFAULT_COMFYUI_URL) -> Dict[str, Any]:
    """Check if a local/remote ComfyUI server is reachable and inspect available relighting nodes."""
    url = base_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            stats_resp = await client.get(f"{url}/system_stats")
            if stats_resp.status_code != 200:
                return {"connected": False, "url": url, "error": f"HTTP {stats_resp.status_code}"}
            stats = stats_resp.json()

            # Probe whether IC-Light / LayerStyle nodes exist
            available_nodes = []
            try:
                info_resp = await client.get(f"{url}/object_info", timeout=4.0)
                if info_resp.status_code == 200:
                    keys = set(info_resp.json().keys())
                    for probe in (
                        "LoadAndApplyICLightUnet",
                        "ICLightConditioning",
                        "BiRefNetUltra",
                        "LayerUtility: ImageBlendAdvance",
                        "FluxGuidance",
                    ):
                        if probe in keys:
                            available_nodes.append(probe)
            except Exception:
                pass

            return {
                "connected": True,
                "url": url,
                "devices": stats.get("devices", []),
                "detected_nodes": available_nodes,
                "supports_ic_light": any("ICLight" in n for n in available_nodes),
            }
    except Exception as e:
        return {"connected": False, "url": url, "error": str(e)}


def build_ic_light_workflow(
    uploaded_filename: str,
    lighting_prompt: str,
    denoise: float = 0.45,
    steps: int = 20,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Standard parameterized ComfyUI API workflow template for portrait/background relighting.
    Users can also supply their own exported ComfyUI API workflow JSON via `custom_workflow`.
    """
    used_seed = seed if seed is not None else int(uuid.uuid4().int % (2**31 - 1))
    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": uploaded_filename},
        },
        "2": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "epicrealism_naturalSinRC1VAE.safetensors"},
        },
        "3": {
            "class_type": "LoadAndApplyICLightUnet",
            "inputs": {
                "model": ["2", 0],
                "model_path": "iclight_sd15_fc.safetensors",
            },
        },
        "4": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": f"photorealistic portrait photography, {lighting_prompt}, natural skin texture, studio quality",
                "clip": ["2", 1],
            },
        },
        "5": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": "plastic skin, deformed face, lowres, oversaturated, cartoon, artifacts",
                "clip": ["2", 1],
            },
        },
        "6": {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["1", 0], "vae": ["2", 2]},
        },
        "7": {
            "class_type": "ICLightConditioning",
            "inputs": {
                "positive": ["4", 0],
                "negative": ["5", 0],
                "vae": ["2", 2],
                "foreground": ["6", 0],
                "multiplier": 0.18215,
            },
        },
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["3", 0],
                "positive": ["7", 0],
                "negative": ["7", 1],
                "latent_image": ["6", 0],
                "seed": used_seed,
                "steps": steps,
                "cfg": 2.0,
                "sampler_name": "dpmpp_2m_sde",
                "scheduler": "karras",
                "denoise": float(denoise),
            },
        },
        "9": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["8", 0], "vae": ["2", 2]},
        },
        "10": {
            "class_type": "SaveImage",
            "inputs": {"images": ["9", 0], "filename_prefix": "photorank_relight"},
        },
    }


def _inject_workflow_inputs(
    workflow: Dict[str, Any],
    uploaded_filename: str,
    lighting_prompt: str,
) -> Dict[str, Any]:
    """Patch a user-supplied ComfyUI API workflow JSON with uploaded image & prompt."""
    wf = copy.deepcopy(workflow)
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        ctype = node.get("class_type", "")
        inputs = node.get("inputs") or {}
        if ctype == "LoadImage" and "image" in inputs:
            inputs["image"] = uploaded_filename
        elif ctype == "CLIPTextEncode" and isinstance(inputs.get("text"), str) and "{{PROMPT}}" in inputs["text"]:
            inputs["text"] = inputs["text"].replace("{{PROMPT}}", lighting_prompt)
    return wf


async def run_comfyui_relight(
    image: Image.Image,
    lighting_prompt: str,
    base_url: str = DEFAULT_COMFYUI_URL,
    custom_workflow: Optional[Dict[str, Any]] = None,
    denoise: float = 0.45,
    timeout_seconds: float = 180.0,
) -> Image.Image:
    """Upload image to local ComfyUI, execute relighting workflow, and fetch result PIL image."""
    url = base_url.rstrip("/")
    client_id = f"photorank-{uuid.uuid4().hex[:8]}"

    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG")
    img_bytes = buf.getvalue()
    upload_name = f"photorank_{uuid.uuid4().hex[:8]}.png"

    async with httpx.AsyncClient(timeout=30.0) as client:
        # 1. Upload source image
        up_resp = await client.post(
            f"{url}/upload/image",
            files={"image": (upload_name, img_bytes, "image/png")},
            data={"overwrite": "true"},
        )
        if up_resp.status_code != 200:
            raise RuntimeError(f"ComfyUI upload failed ({up_resp.status_code}): {up_resp.text}")
        server_filename = up_resp.json().get("name", upload_name)

        # 2. Build & submit prompt graph
        workflow = (
            _inject_workflow_inputs(custom_workflow, server_filename, lighting_prompt)
            if custom_workflow
            else build_ic_light_workflow(server_filename, lighting_prompt, denoise=denoise)
        )

        prompt_resp = await client.post(
            f"{url}/prompt",
            json={"prompt": workflow, "client_id": client_id},
        )
        if prompt_resp.status_code != 200:
            raise RuntimeError(f"ComfyUI prompt rejected ({prompt_resp.status_code}): {prompt_resp.text}")
        prompt_id = prompt_resp.json().get("prompt_id")
        if not prompt_id:
            raise RuntimeError("ComfyUI did not return a prompt_id")

        # 3. Poll execution history until output image is ready
        elapsed = 0.0
        poll_interval = 1.5
        output_meta: Optional[Dict[str, Any]] = None

        while elapsed < timeout_seconds:
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
            hist_resp = await client.get(f"{url}/history/{prompt_id}")
            if hist_resp.status_code != 200:
                continue
            hist_data = hist_resp.json()
            entry = hist_data.get(prompt_id)
            if not entry:
                continue

            status_info = entry.get("status", {})
            if status_info.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI workflow error: {status_info}")

            outputs = entry.get("outputs") or {}
            for node_out in outputs.values():
                imgs = node_out.get("images")
                if imgs:
                    output_meta = imgs[0]
                    break
            if output_meta:
                break

        if not output_meta:
            raise TimeoutError(f"ComfyUI workflow timed out after {timeout_seconds}s")

        # 4. Download output image
        view_resp = await client.get(
            f"{url}/view",
            params={
                "filename": output_meta["filename"],
                "subfolder": output_meta.get("subfolder", ""),
                "type": output_meta.get("type", "output"),
            },
        )
        if view_resp.status_code != 200:
            raise RuntimeError(f"Failed to download ComfyUI output ({view_resp.status_code})")

        return Image.open(io.BytesIO(view_resp.content)).convert("RGB")

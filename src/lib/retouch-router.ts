/**
 * PhotoRank AI v2.0 — Three-Tier Portrait & Background Retouch Router
 *
 * Tier 0 (Default · Local Deterministic):
 *   FaceParse + Frequency Separation + Local Dodge & Burn -> Full resolution, zero cost, 100% identity lock.
 * Tier 1 (Cloud Semantic · Nano Banana 3 / Qwen + Face-Lock Composite):
 *   Background distraction/bystander removal, glare cleanup, or scene polish via Nano Banana 3,
 *   then composited back onto full-res original/Tier-0 with facial pixels strictly protected.
 * Tier 2 (Optional Local ComfyUI :8188):
 *   IC-Light directional portrait/background relighting for power users with local ComfyUI.
 */

import { editBackgroundWithNanoBanana3, upscaleWithNanoBanana3 } from "./gemini";
import { getProviderType } from "./ai-provider";
import { qwenEditImage } from "./qwen";
import {
    compositeWithFaceLock,
    getComfyUIUrl,
    retouchTier0,
    retouchTier2ComfyUI,
    type Tier0RetouchOptions,
} from "./local-scorer";
import { logger } from "./logger";

export interface RetouchRequest {
    tier: "tier0" | "tier1" | "tier1-combo" | "tier2" | "upscale-4k";
    filePath?: string;
    highResBlob: Blob;
    instruction?: string;
    tier0Options?: Tier0RetouchOptions;
    protectFaces?: boolean;
    comfyuiUrl?: string;
    onStatus?: (message: string) => void;
}

export interface RetouchResponse {
    blob: Blob;
    summary: string;
    tierUsed: RetouchRequest["tier"];
}

export async function runTieredRetouch(req: RetouchRequest): Promise<RetouchResponse> {
    const protectFaces = req.protectFaces ?? true;

    if (req.tier === "tier0") {
        req.onStatus?.("Tier 0: 本地全分辨率高低频磨皮（保毛孔、不改脸）...");
        const { blob, meta } = await retouchTier0(
            req.filePath ? { filePath: req.filePath } : { blob: req.highResBlob },
            req.tier0Options
        );
        const faces = Number(meta.faces_retouched || 0);
        return {
            blob,
            tierUsed: "tier0",
            summary:
                faces > 0
                    ? `[Tier 0 原生人像精修] 检测到 ${faces} 张人脸，已完成高低频匀肤与局部去瑕（全分辨率、100% 保留五官与毛孔质感）`
                    : `[Tier 0 确定性精修] 已完成全分辨率画质与光影微调`,
        };
    }

    if (req.tier === "tier1" || req.tier === "tier1-combo") {
        // Step A (for combo): Retouch face deterministically at full resolution first
        let baseBlob = req.highResBlob;
        if (req.tier === "tier1-combo") {
            req.onStatus?.("步骤 1/3: Tier 0 本地全分辨率人像磨皮保毛孔...");
            const t0 = await retouchTier0(
                req.filePath ? { filePath: req.filePath } : { blob: req.highResBlob },
                req.tier0Options
            );
            baseBlob = t0.blob;
        }

        // Step B: Semantic background/distraction cleanup via Nano Banana 3 (or Qwen)
        const instruction =
            req.instruction?.trim() ||
            "Clean up background distractions, soften clutter with subtle natural optical bokeh, balance ambient lighting and color harmony without touching the subject's face.";

        const isQwen = getProviderType() === "qwen";
        req.onStatus?.(
            req.tier === "tier1-combo"
                ? `步骤 2/3: ${isQwen ? "千问" : "Nano Banana 3"} 智能优化背景与杂物...`
                : `${isQwen ? "千问" : "Nano Banana 3"} 局部背景精修中...`
        );

        const editedBlob = isQwen
            ? await qwenEditImage(baseBlob, instruction)
            : await editBackgroundWithNanoBanana3(baseBlob, instruction, { resolution: "2K" });

        // Step C: Composite back onto full-res base with facial pixels strictly locked
        req.onStatus?.(
            req.tier === "tier1-combo"
                ? "步骤 3/3: 全分辨率人脸锁定融合（五官零漂移）..."
                : "正在执行人脸锁定全分辨率无损回贴..."
        );

        try {
            const lockedBlob = await compositeWithFaceLock({
                originalBlob: baseBlob,
                editedBlob,
                protectFaces,
            });
            return {
                blob: lockedBlob,
                tierUsed: req.tier,
                summary:
                    req.tier === "tier1-combo"
                        ? `[人景分修 · Tier 0 + ${isQwen ? "千问" : "Nano Banana 3"}] 人物保毛孔精修 + 背景智能清理，人脸像素已锁定回贴原图`
                        : `[Tier 1 · ${isQwen ? "千问" : "Nano Banana 3"}] 背景与杂物已优化（${protectFaces ? "人脸原始像素已锁定" : "全图编辑"}）`,
            };
        } catch (err) {
            logger.warn("[RetouchRouter] Face-lock composite unavailable, falling back to direct Tier 1 output", err);
            return {
                blob: editedBlob,
                tierUsed: req.tier,
                summary: `[Tier 1 · ${isQwen ? "千问" : "Nano Banana 3"}] 图像语义精修完成`,
            };
        }
    }

    if (req.tier === "upscale-4k") {
        req.onStatus?.("Nano Banana 3: 正在保构图无损放大至 4K...");
        const upscaledBlob = await upscaleWithNanoBanana3(req.highResBlob, "4K");
        return {
            blob: upscaledBlob,
            tierUsed: "upscale-4k",
            summary: `[Nano Banana 3 · 4K 超分放大] 已完成保构图 4K 高清放大（保留真实肤质与画面细节）`,
        };
    }

    // Tier 2: Optional local ComfyUI (IC-Light relighting)
    const lightingPrompt =
        req.instruction?.trim() || "warm golden hour sunset rim light, soft studio fill, cinematic natural portrait";
    const comfyUrl = req.comfyuiUrl || getComfyUIUrl();
    req.onStatus?.(`Tier 2: 正在调用本地 ComfyUI (${comfyUrl}) 执行 IC-Light 重打光...`);

    const relitBlob = await retouchTier2ComfyUI({
        filePath: req.filePath,
        blob: req.filePath ? undefined : req.highResBlob,
        lightingPrompt,
        comfyuiUrl: comfyUrl,
        protectFaces,
    });

    return {
        blob: relitBlob,
        tierUsed: "tier2",
        summary: `[Tier 2 · ComfyUI IC-Light] 已完成光影重塑：“${lightingPrompt.slice(0, 40)}”`,
    };
}

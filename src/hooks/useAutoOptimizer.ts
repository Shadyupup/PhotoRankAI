import { useState } from 'react';
import { db, type PhotoMetadata, type RetouchTier } from '@/lib/db';
import { getProvider, getProviderType } from '@/lib/ai-provider';
import { runPortraitWorkflow } from '@/lib/portrait-workflow';
import { runLandscapeWorkflow } from '@/lib/landscape-workflow';
import { runPortraitWorkflow as runPortraitWorkflowQwen } from '@/lib/portrait-workflow-qwen';
import { runLandscapeWorkflow as runLandscapeWorkflowQwen } from '@/lib/landscape-workflow-qwen';
import { runTieredRetouch } from '@/lib/retouch-router';
import { logger } from '@/lib/logger';
import { toast } from 'sonner';
import { analyzePhotosBatch, LOCAL_SCORER_URL, type Tier0RetouchOptions } from '@/lib/local-scorer';

export interface OptimizationOptions {
    instruction?: string;
    tier0Options?: Tier0RetouchOptions;
    protectFaces?: boolean;
}

export function useAutoOptimizer() {
    const [isOptimizing, setIsOptimizing] = useState(false);

    const startOptimization = async (
        photo: PhotoMetadata,
        mode: RetouchTier = 'tier0',
        options: OptimizationOptions = {}
    ) => {
        if (isOptimizing) return;
        setIsOptimizing(true);

        const modeLabels: Record<RetouchTier, string> = {
            tier0: "Tier 0: 本地全分辨率人像磨皮保毛孔...",
            tier1: "Tier 1: Nano Banana 3 背景与杂物精修...",
            'tier1-combo': "人景分修: 本地精修人物 + Nano Banana 3 精修背景...",
            tier2: "Tier 2: 本地 ComfyUI IC-Light 重打光...",
            'upscale-4k': "Nano Banana 3: 保构图 4K 高清放大中...",
            instant: "AI 快速增强中...",
            iterative: "启动专业多轮精修...",
        };
        const toastId = toast.loading(modeLabels[mode]);

        try {
            // 1. Load full-resolution original
            let highResBlob: Blob | undefined;
            if (photo.handle) {
                try {
                    highResBlob = await photo.handle.getFile();
                } catch (e) {
                    console.warn("Lost file handle access", e);
                }
            }

            if (!highResBlob && photo.filePath) {
                if (window.electronAPI) {
                    try {
                        const result = await window.electronAPI.readFile(photo.filePath);
                        if (result.success) {
                            highResBlob = new Blob([new Uint8Array(result.data).buffer], { type: 'image/jpeg' });
                        }
                    } catch (e) {
                        console.warn("[AutoOptimizer] IPC readFile failed", e);
                    }
                } else {
                    try {
                        const response = await fetch(`${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(photo.filePath)}`);
                        if (response.ok) highResBlob = await response.blob();
                    } catch (e) {
                        console.warn("[AutoOptimizer] Backend preview fetch failed", e);
                    }
                }
            }

            if (!highResBlob && photo.originalBlob) {
                highResBlob = new Blob([photo.originalBlob], { type: 'image/jpeg' });
            }

            if (!highResBlob && photo.file instanceof Blob) {
                highResBlob = photo.file;
            }

            if (!highResBlob && (photo.analysisBlob || photo.previewBlob)) {
                highResBlob = new Blob([(photo.analysisBlob || photo.previewBlob)!], { type: 'image/jpeg' });
            }

            if (!highResBlob) {
                throw new Error("Cannot access the original image. Please ensure the source file is accessible.");
            }

            // Backup absolute original before first edit
            if (!photo.originalBlob) {
                const origBuf = await highResBlob.arrayBuffer();
                await db.photos.update(photo.id, { originalBlob: origBuf });
            }

            const lowResBlob = photo.analysisBlob
                ? new Blob([photo.analysisBlob], { type: 'image/jpeg' })
                : highResBlob;

            let finalResultBlob = highResBlob;
            let currentReason = "Optimization complete";
            let currentScore = photo.score ?? 0;

            if (mode === 'tier0' || mode === 'tier1' || mode === 'tier1-combo' || mode === 'tier2' || mode === 'upscale-4k') {
                const res = await runTieredRetouch({
                    tier: mode,
                    filePath: photo.filePath,
                    highResBlob,
                    instruction: options.instruction,
                    tier0Options: options.tier0Options,
                    protectFaces: options.protectFaces ?? true,
                    onStatus: (msg) => toast.loading(msg, { id: toastId }),
                });
                finalResultBlob = res.blob;
                currentReason = res.summary;

                // Re-score enhanced image cleanly via v2 local engine
                try {
                    const scored = await analyzePhotosBatch([{ id: photo.id, name: photo.name, blob: finalResultBlob }], 'local-fast');
                    if (scored?.[0]?.score) currentScore = scored[0].score;
                } catch {
                    // Keep original score if re-score fails
                }
            } else {
                // Legacy Fast / Pro flows (now upgraded internally to Gemini 4 Neon + Nano Banana 3)
                const isQwen = getProviderType() === 'qwen';
                if (mode === 'instant') {
                    toast.loading("Fast: Evaluating & enhancing...", { id: toastId });
                    const runner = isQwen ? runLandscapeWorkflowQwen : runLandscapeWorkflow;
                    const res = await runner(lowResBlob, highResBlob, mode, toastId);
                    finalResultBlob = res.blob;
                    currentScore = res.score;
                    currentReason = res.reason;
                } else {
                    toast.loading("Step 0: Analyzing lighting...", { id: toastId });
                    const provider = getProvider();
                    const lightingInfo = await provider.analyzeLightingCondition(lowResBlob);
                    logger.info(`Lighting analysis: ${lightingInfo}`);

                    toast.loading("Step 1: Analyzing content...", { id: toastId });
                    const contentInfo = await provider.detectImageContent(lowResBlob);

                    const runner =
                        contentInfo.hasLivingBeings && contentInfo.subjectType === 'person'
                            ? isQwen ? runPortraitWorkflowQwen : runPortraitWorkflow
                            : isQwen ? runLandscapeWorkflowQwen : runLandscapeWorkflow;
                    const res = await runner(lowResBlob, highResBlob, mode, toastId);
                    finalResultBlob = res.blob;
                    currentScore = res.score;
                    currentReason = res.reason;
                }
            }

            const resultBuf = await finalResultBlob.arrayBuffer();
            const originalScore = photo.originalScore ?? photo.score ?? 0;
            const floorScore = Math.max(currentScore, originalScore);

            // Save enhanced image to disk for reliable export (Electron)
            let enhancedFilePath: string | undefined;
            if (window.electronAPI && photo.filePath) {
                try {
                    const data = Array.from(new Uint8Array(resultBuf));
                    const saveResult = await window.electronAPI.saveEnhancedFile(photo.filePath, data);
                    if (saveResult.success && saveResult.path) {
                        enhancedFilePath = saveResult.path;
                    }
                } catch (e) {
                    console.warn('[AutoOptimizer] Failed to save enhanced file to disk', e);
                }
            }

            await db.photos.update(photo.id, {
                analysisBlob: resultBuf,
                previewBlob: resultBuf,
                score: floorScore,
                originalScore: photo.originalScore ?? photo.score,
                reason: currentReason,
                retouchTier: mode,
                status: 'scored',
                enhancedFilePath,
                updatedAt: Date.now()
            });

            toast.success(`精修完成 (${floorScore.toFixed(1)})`, { id: toastId, description: currentReason });
            window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
            return { success: true, score: floorScore, reason: currentReason };
        } catch (error) {
            console.error(error);
            const msg = error instanceof Error ? error.message : "Unknown error";
            toast.error("精修失败: " + msg, { id: toastId });
            if (!photo.enhancedFilePath) {
                try {
                    await db.photos.update(photo.id, { originalBlob: undefined } as Partial<PhotoMetadata>);
                } catch { /* ignore cleanup errors */ }
            }
            return { success: false, error: msg };
        } finally {
            setIsOptimizing(false);
        }
    };

    return { startOptimization, isOptimizing };
}

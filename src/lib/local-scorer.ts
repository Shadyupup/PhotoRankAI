/**
 * PhotoRank AI v2.0 — Local Visual Engine Gateway
 * Connects frontend to Python FastAPI v2 backend (SigLIP2 + Apple Vision + MediaPipe + SQLite + Tier0/2 Retouch + XMP).
 */

import { logger } from "./logger";
import { evaluatePhotoScore } from "./gemini";
import { analyzePhotosBatchOllama } from "./ollama";
import { getLocale } from "@/i18n";
import type { FaceBox } from "./db";

export const LOCAL_SCORER_URL = import.meta.env.VITE_SCORER_URL || "http://localhost:8100";

export type AIEngine = 'gemini' | 'local-fast' | 'local-fast+vlm' | 'ollama';

export interface ScoreResultItem {
    file_id: string;
    score: number;
    reason: string;
    tech_score?: number;
    aes_score?: number;
    face_score?: number | null;
    face_count?: number;
    face_boxes?: FaceBox[];
    eye_blink_score?: number;
    smile_score?: number;
    eye_sharpness?: number;
    is_utility?: boolean;
    flags?: string[];
    tags?: string[];
    clip_embedding?: number[];
}

export interface BurstGroupInfo {
    group_id: string;
    best_id: string;
    member_ids: string[];
    scores: Record<string, number>;
    has_faces: boolean;
}

export interface CullPlanResult {
    total_input: number;
    picked_count: number;
    rejected_count: number;
    picked_ids: string[];
    rejected_ids: string[];
    rejection_breakdown: Record<string, number>;
    burst_groups: BurstGroupInfo[];
    needs_review_groups: BurstGroupInfo[];
}

export interface Tier0RetouchOptions {
    smoothness?: number;
    blemish_removal?: number;
    texture_preserve?: number;
    even_tone?: number;
    eye_brighten?: number;
    global_tone?: number;
}

export interface ComfyUIStatus {
    connected: boolean;
    url: string;
    devices?: unknown[];
    detected_nodes?: string[];
    supports_ic_light?: boolean;
    error?: string;
}

/**
 * Route photos to the selected AI scoring engine.
 */
export async function analyzePhotosBatch(
    items: { id: string; name?: string; blob?: Blob; path?: string }[],
    engine: AIEngine,
    signal?: AbortSignal
): Promise<ScoreResultItem[]> {
    logger.info(`[Router] Using AI Engine: ${engine} for ${items.length} photos`);

    let analysisPromise: Promise<ScoreResultItem[]>;

    switch (engine) {
        case 'gemini':
            analysisPromise = (async () => {
                const results: ScoreResultItem[] = [];
                for (const item of items) {
                    if (signal?.aborted) throw new Error("Aborted");
                    if (!item.blob) throw new Error("Gemini requires Blob (path-only not supported)");
                    const res = await evaluatePhotoScore(item.blob);
                    results.push({ file_id: item.id, score: res.score, reason: res.reason });
                }
                return results;
            })();
            break;
        case 'ollama': {
            const ollamaValid = items.filter(i => i.blob) as { id: string; blob: Blob }[];
            analysisPromise = analyzePhotosBatchOllama(ollamaValid, signal).then(results =>
                results.map(r => ({ ...r, score: parseFloat(String(r.score)) || 0, tags: r.tags || [] }))
            );
            break;
        }
        case 'local-fast+vlm':
            analysisPromise = (async () => {
                const rrfResults = await analyzeViaLocalBackend(items, signal);
                const stage2Valid = items.filter(i => i.blob) as { id: string; blob: Blob }[];
                try {
                    const vlmResults = await analyzePhotosBatchOllama(stage2Valid, signal);
                    const vlmMap = new Map(vlmResults.map(r => [r.file_id, r]));
                    return rrfResults.map(base => {
                        const vlm = vlmMap.get(base.file_id);
                        if (vlm && parseFloat(String(vlm.score)) > 0) {
                            return {
                                ...base,
                                score: parseFloat(String(vlm.score)),
                                reason: `[VLM] ${vlm.reason} | ${base.reason}`,
                                tags: [...new Set([...(base.tags || []), ...(vlm.tags || [])])],
                            };
                        }
                        return base;
                    });
                } catch {
                    return rrfResults;
                }
            })();
            break;
        case 'local-fast':
        default:
            analysisPromise = analyzeViaLocalBackend(items, signal);
            break;
    }

    return Promise.race([
        analysisPromise,
        new Promise<never>((_, reject) => {
            const timer = setTimeout(
                () => reject(new Error(`${engine} scoring timeout (10m)`)),
                600000
            );
            if (signal) {
                signal.addEventListener("abort", () => {
                    clearTimeout(timer);
                    reject(new Error("Analysis Aborted"));
                });
            }
        }),
    ]);
}

async function analyzeViaLocalBackend(
    items: { id: string; name?: string; blob?: Blob; path?: string }[],
    signal?: AbortSignal
): Promise<ScoreResultItem[]> {
    if (signal?.aborted) throw new Error("Aborted");

    const validItems = items.filter((i) => (i.blob && i.blob.size > 0) || i.path);
    if (validItems.length === 0)
        throw new Error("No valid image data or paths to analyze");

    const usePaths = validItems.every(i => !!i.path);
    const formData = new FormData();
    formData.append("lang", getLocale());

    for (const item of validItems) {
        if (usePaths && item.path) {
            formData.append("file_paths", item.path);
            formData.append("file_ids", item.id);
            formData.append("file_names", item.name || item.path.split('/').pop() || item.id);
        } else if (item.blob) {
            formData.append("files", item.blob, item.name || `${item.id}.jpg`);
            formData.append("file_ids", item.id);
            formData.append("file_names", item.name || `${item.id}.jpg`);
        }
    }

    logger.info(`[Local Scorer v2] Sending ${validItems.length} images to ${LOCAL_SCORER_URL}/api/score (lang=${getLocale()})`);
    const start = Date.now();

    const response = await fetch(`${LOCAL_SCORER_URL}/api/score`, {
        method: "POST",
        body: formData,
        signal,
    });

    if (!response.ok) {
        const errorText = await response.text().catch(() => "Unknown error");
        throw new Error(`Local scorer error (${response.status}): ${errorText}`);
    }

    const data = await response.json();
    if (!data.results || !Array.isArray(data.results)) {
        throw new Error("Invalid response structure from local scorer");
    }

    logger.info(`[Local Scorer v2] Scored ${validItems.length} photos in ${Date.now() - start}ms`);
    return data.results;
}

export async function checkScorerHealth(): Promise<boolean> {
    try {
        const response = await fetch(`${LOCAL_SCORER_URL}/health`, {
            signal: AbortSignal.timeout(3000),
        });
        if (!response.ok) return false;
        const data = await response.json();
        return data.status === "ok" && data.models_loaded === true;
    } catch {
        return false;
    }
}

// =============================================================================
// v2.0 Catalog, Culling, Undo, Retouch & XMP API Clients
// =============================================================================

export async function searchCatalogV2(params: {
    query?: string;
    candidate_ids?: string[];
    min_score?: number;
    pick_status?: string;
    exclude_flags?: string[];
    has_face?: boolean;
    min_smile?: number;
    top_k?: number;
    min_similarity?: number;
}): Promise<{ query: string | null; count: number; photos: Array<{ id: string; score: number; semantic_similarity?: number }> }> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/catalog/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
    });
    if (!resp.ok) throw new Error(`Catalog search failed (${resp.status})`);
    return resp.json();
}

export async function planCullV2(params: {
    photo_ids?: string[];
    target_count?: number;
    target_ratio?: number;
    min_score?: number;
    exclude_flags?: string[];
    dedupe_bursts?: boolean;
    burst_threshold?: number;
    has_face?: boolean;
    min_smile?: number;
    intent_query?: string;
    diversity_lambda?: number;
}): Promise<CullPlanResult> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/cull/plan`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
    });
    if (!resp.ok) throw new Error(`Cull plan failed (${resp.status})`);
    return resp.json();
}

export async function applyCullV2(params: {
    action?: string;
    summary?: string;
    picked_ids?: string[];
    rejected_ids?: string[];
    unflagged_ids?: string[];
    ratings?: Record<string, number>;
    burst_groups?: BurstGroupInfo[];
}): Promise<{ applied: number; stats: Record<string, unknown> }> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/cull/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
    });
    if (!resp.ok) throw new Error(`Cull apply failed (${resp.status})`);
    return resp.json();
}

export async function undoLastV2(): Promise<{
    undone: boolean;
    reverted_action?: string;
    summary?: string;
    affected_count?: number;
    restored_items?: Array<{ id: string; pick_status: string; rating: number; burst_group_id?: string | null }>;
}> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/history/undo`, {
        method: "POST",
    });
    if (!resp.ok) throw new Error(`Undo failed (${resp.status})`);
    return resp.json();
}

export async function clearCatalogV2(): Promise<void> {
    try {
        await fetch(`${LOCAL_SCORER_URL}/api/v2/catalog/clear`, { method: "POST" });
    } catch {
        // Ignore if backend is offline
    }
}

export async function retouchTier0(
    source: { filePath?: string; blob?: Blob },
    options: Tier0RetouchOptions = {}
): Promise<{ blob: Blob; meta: Record<string, unknown> }> {
    const form = new FormData();
    if (source.filePath) {
        form.append("file_path", source.filePath);
    } else if (source.blob) {
        form.append("file", source.blob, "portrait.jpg");
    } else {
        throw new Error("No image source for Tier 0 retouch");
    }

    if (options.smoothness !== undefined) form.append("smoothness", String(options.smoothness));
    if (options.blemish_removal !== undefined) form.append("blemish_removal", String(options.blemish_removal));
    if (options.texture_preserve !== undefined) form.append("texture_preserve", String(options.texture_preserve));
    if (options.even_tone !== undefined) form.append("even_tone", String(options.even_tone));
    if (options.eye_brighten !== undefined) form.append("eye_brighten", String(options.eye_brighten));
    if (options.global_tone !== undefined) form.append("global_tone", String(options.global_tone));

    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/retouch/tier0`, {
        method: "POST",
        body: form,
    });
    if (!resp.ok) {
        const err = await resp.text().catch(() => "Unknown error");
        throw new Error(`Tier 0 retouch failed (${resp.status}): ${err}`);
    }

    const metaHeader = resp.headers.get("X-PhotoRank-Retouch-Meta");
    const meta = metaHeader ? JSON.parse(metaHeader) : {};
    const blob = await resp.blob();
    return { blob, meta };
}

export async function compositeWithFaceLock(params: {
    originalPath?: string;
    originalBlob?: Blob;
    editedBlob: Blob;
    maskBlob?: Blob;
    protectFaces?: boolean;
}): Promise<Blob> {
    const form = new FormData();
    if (params.originalPath) {
        form.append("original_path", params.originalPath);
    } else if (params.originalBlob) {
        form.append("original_file", params.originalBlob, "original.jpg");
    } else {
        throw new Error("Missing original image for face-lock composite");
    }
    form.append("edited_file", params.editedBlob, "edited.png");
    if (params.maskBlob) {
        form.append("mask_file", params.maskBlob, "mask.png");
    }
    form.append("protect_faces", String(params.protectFaces ?? true));

    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/retouch/composite-mask`, {
        method: "POST",
        body: form,
    });
    if (!resp.ok) {
        const err = await resp.text().catch(() => "Unknown error");
        throw new Error(`Face-lock composite failed (${resp.status}): ${err}`);
    }
    return resp.blob();
}

export function getComfyUIUrl(): string {
    if (typeof localStorage === "undefined") return "http://127.0.0.1:8188";
    return localStorage.getItem("photorank_comfyui_url") || "http://127.0.0.1:8188";
}

export function setComfyUIUrl(url: string): void {
    if (typeof localStorage === "undefined") return;
    if (url.trim()) localStorage.setItem("photorank_comfyui_url", url.trim());
    else localStorage.removeItem("photorank_comfyui_url");
}

export async function checkComfyUIStatus(url: string = getComfyUIUrl()): Promise<ComfyUIStatus> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/comfyui/status?url=${encodeURIComponent(url)}`);
    if (!resp.ok) return { connected: false, url, error: `Backend HTTP ${resp.status}` };
    return resp.json();
}

export async function retouchTier2ComfyUI(params: {
    filePath?: string;
    blob?: Blob;
    lightingPrompt: string;
    comfyuiUrl?: string;
    denoise?: number;
    protectFaces?: boolean;
    customWorkflowJson?: string;
}): Promise<Blob> {
    const form = new FormData();
    if (params.filePath) form.append("file_path", params.filePath);
    else if (params.blob) form.append("file", params.blob, "source.jpg");
    else throw new Error("Missing image source for ComfyUI relight");

    form.append("lighting_prompt", params.lightingPrompt);
    form.append("comfyui_url", params.comfyuiUrl || getComfyUIUrl());
    form.append("denoise", String(params.denoise ?? 0.45));
    form.append("protect_faces", String(params.protectFaces ?? true));
    if (params.customWorkflowJson) {
        form.append("custom_workflow_json", params.customWorkflowJson);
    }

    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/retouch/tier2`, {
        method: "POST",
        body: form,
    });
    if (!resp.ok) {
        const err = await resp.text().catch(() => "Unknown error");
        throw new Error(`ComfyUI Tier 2 relight failed (${resp.status}): ${err}`);
    }
    return resp.blob();
}

export async function exportXmpSidecars(params: {
    photos?: Array<{
        id: string;
        name: string;
        file_path?: string;
        score?: number;
        pick_status?: string;
        rating?: number;
        flags?: string[];
        tags?: string[];
        reason?: string;
    }>;
    photo_ids?: string[];
    output_dir?: string;
    picked_only?: boolean;
}): Promise<{ written_count: number; skipped_count: number; written_paths: string[] }> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/export/xmp`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
    });
    if (!resp.ok) {
        const err = await resp.text().catch(() => "Unknown error");
        throw new Error(`XMP export failed (${resp.status}): ${err}`);
    }
    return resp.json();
}

export interface PreferenceTrainResponse {
    trained: boolean;
    reason?: string;
    sample_count: number;
    positive_count?: number;
    negative_count?: number;
    train_accuracy?: number;
    reranked?: Array<{
        id: string;
        base_score: number;
        preference_delta: number;
        personalized_score: number;
    }>;
}

export async function trainPreferencesV2(): Promise<PreferenceTrainResponse> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/preferences/train`, { method: "POST" });
    if (!resp.ok) throw new Error(`Preference training failed (${resp.status})`);
    return resp.json();
}

export async function rerankByPreferencesV2(): Promise<{
    count: number;
    reranked: Array<{ id: string; base_score: number; preference_delta: number; personalized_score: number }>;
}> {
    const resp = await fetch(`${LOCAL_SCORER_URL}/api/v2/preferences/rerank`, { method: "POST" });
    if (!resp.ok) {
        const err = await resp.text().catch(() => "No preference model");
        throw new Error(err);
    }
    return resp.json();
}

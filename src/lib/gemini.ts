/**
 * PhotoRank AI v2.0 — Google Gen AI SDK (`@google/genai`) Client
 * Upgraded to 2026 frontier models:
 *   - Reasoning / Agentic Orchestration: `gemini-4-neon` (configurable ThinkingLevel)
 *   - Image Editing / Layer Decomposition / Upscaling: `gemini-nano-banana-3`
 */

import { Background, GoogleGenAI, ImageTask, ThinkingLevel, Type } from "@google/genai";
import type { Part } from "@google/genai";
import { logger } from "./logger";

// 2026 Frontier Model IDs (with automatic fallback for preview/quota resilience)
export const PLANNER_MODEL = "gemini-4-neon";
export const PLANNER_FALLBACK_MODEL = "gemini-3.1-pro-preview";
export const IMAGE_MODEL = "gemini-nano-banana-3";
export const IMAGE_FALLBACK_MODEL = "gemini-3.1-flash-image-preview";

function getApiKey(): string {
    if (typeof localStorage !== "undefined") {
        const stored = localStorage.getItem("photorank_gemini_api_key");
        if (stored) return stored;
    }
    return import.meta.env.VITE_GEMINI_API_KEY || "";
}

let aiClient: GoogleGenAI | null = null;
let lastKey = "";

export function getGenAI(): GoogleGenAI {
    const key = getApiKey();
    if (!key) {
        throw new Error("Gemini API Key is not set. Go to Settings (⚙️) to enter your key.");
    }
    if (!aiClient || key !== lastKey) {
        aiClient = new GoogleGenAI({ apiKey: key });
        lastKey = key;
    }
    return aiClient;
}

if (typeof window !== "undefined") {
    window.addEventListener("api-key-changed", () => {
        aiClient = null;
        lastKey = "";
        logger.info("Gemini API key updated, will re-initialize @google/genai client");
    });
}

export function blobToBase64(blob: Blob): Promise<string> {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onloadend = () => {
            const dataUrl = reader.result as string;
            resolve(dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl);
        };
        reader.onerror = reject;
        reader.readAsDataURL(blob);
    });
}

export function base64ToBlob(base64: string, mimeType: string): Blob {
    const byteCharacters = atob(base64);
    const byteNumbers = new Array(byteCharacters.length);
    for (let i = 0; i < byteCharacters.length; i++) {
        byteNumbers[i] = byteCharacters.charCodeAt(i);
    }
    return new Blob([new Uint8Array(byteNumbers)], { type: mimeType });
}

async function buildParts(inputs: (string | Blob)[]): Promise<Part[]> {
    const parts: Part[] = [];
    for (const input of inputs) {
        if (typeof input === "string") {
            parts.push({ text: input });
        } else {
            const b64 = await blobToBase64(input);
            parts.push({
                inlineData: {
                    mimeType: input.type || "image/jpeg",
                    data: b64,
                },
            });
        }
    }
    return parts;
}

/**
 * Structured text/multimodal reasoning using Gemini 4 Neon (`gemini-4-neon`).
 * Defaults to `ThinkingLevel.LOW` for fast latency & low cost; elevate only for complex planning.
 */
export async function generateStructuredJSON<T>(
    inputs: (string | Blob)[],
    options: {
        model?: string;
        thinkingLevel?: ThinkingLevel;
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        responseSchema?: any;
        systemInstruction?: string;
    } = {}
): Promise<T> {
    const modelName = options.model || PLANNER_MODEL;
    const parts = await buildParts(inputs);

    const callModel = async (targetModel: string) => {
        const response = await getGenAI().models.generateContent({
            model: targetModel,
            contents: [{ role: "user", parts }],
            config: {
                systemInstruction: options.systemInstruction,
                responseMimeType: "application/json",
                responseSchema: options.responseSchema,
                thinkingConfig: {
                    thinkingLevel: options.thinkingLevel ?? ThinkingLevel.LOW,
                },
            },
        });
        const text = response.text || "{}";
        const cleaned = text.replace(/```json/gi, "").replace(/```/g, "").trim();
        return JSON.parse(cleaned) as T;
    };

    try {
        return await callModel(modelName);
    } catch (error: unknown) {
        const errStr = String(error).toLowerCase();
        const isFallbackable =
            errStr.includes("429") ||
            errStr.includes("503") ||
            errStr.includes("404") ||
            errStr.includes("not found") ||
            errStr.includes("quota");
        if (modelName === PLANNER_MODEL && isFallbackable) {
            logger.warn(`[Gemini 4 Neon] Falling back from ${modelName} to ${PLANNER_FALLBACK_MODEL}...`);
            return await callModel(PLANNER_FALLBACK_MODEL);
        }
        throw error;
    }
}

export interface NanoBananaOptions {
    resolution?: "1K" | "2K" | "4K" | "8K";
    transparentBackground?: boolean;
    task?: ImageTask;
    aspectRatio?: string;
}

/**
 * Core image editing & generation gateway powered by `gemini-nano-banana-3`.
 * Automatically falls back if primary model hits quota (429) or high demand (503).
 */
export async function generateImageInternal(
    modelName: string,
    inputs: (string | Blob)[],
    options?: NanoBananaOptions
): Promise<Blob> {
    const parts = await buildParts(inputs);
    const imageConfig: Record<string, unknown> = {};
    if (options?.resolution) imageConfig.imageSize = options.resolution;
    if (options?.aspectRatio) imageConfig.aspectRatio = options.aspectRatio;
    if (options?.transparentBackground) imageConfig.background = Background.TRANSPARENT;
    if (options?.task) imageConfig.task = options.task;

    logger.info(`[Nano Banana 3] Calling ${modelName}...`, imageConfig);

    try {
        const response = await getGenAI().models.generateContent({
            model: modelName,
            contents: [{ role: "user", parts }],
            config: {
                responseModalities: ["IMAGE", "TEXT"],
                ...(Object.keys(imageConfig).length > 0 ? { imageConfig } : {}),
            },
        });

        const candidateParts = response.candidates?.[0]?.content?.parts || [];
        const imagePart = candidateParts.find((p) => p.inlineData?.data);
        if (!imagePart?.inlineData?.data) {
            throw new Error(`Model ${modelName} did not return an image.`);
        }

        return base64ToBlob(
            imagePart.inlineData.data,
            imagePart.inlineData.mimeType || "image/png"
        );
    } catch (error: unknown) {
        logger.error(`[${modelName}] Image generation failed`, error);
        const errStr = String(error).toLowerCase();
        const isRetryable =
            errStr.includes("429") ||
            errStr.includes("503") ||
            errStr.includes("499") ||
            errStr.includes("quota") ||
            errStr.includes("resource exhausted") ||
            errStr.includes("not found");

        if (modelName === IMAGE_MODEL && isRetryable) {
            logger.warn(`[Nano Banana 3] Falling back from ${modelName} to ${IMAGE_FALLBACK_MODEL}...`);
            await new Promise((r) => setTimeout(r, 800));
            return generateImageInternal(IMAGE_FALLBACK_MODEL, inputs);
        }
        throw error;
    }
}

/**
 * Tier 1: Targeted background cleanup / distraction removal using Nano Banana 3.
 * Note: Callers should composite result through `/api/v2/retouch/composite-mask` with `protectFaces=true`
 * so facial identity & original 45MP resolution remain strictly untouched.
 */
export async function editBackgroundWithNanoBanana3(
    originalBlob: Blob,
    instruction: string,
    options?: { maskBlob?: Blob; resolution?: "1K" | "2K" | "4K" }
): Promise<Blob> {
    const prompt = `
    Act as a Master Commercial Photo Retoucher.
    Task: Clean up and enhance ONLY the background and non-facial distractions as requested:
    "${instruction}"

    STRICT RULES:
    - DO NOT alter the person's face, expression, bone structure, or skin identity.
    - Keep the foreground subject's pose, framing, and exact pixel alignment identical to the source image so it can be cleanly masked back to the full-resolution original.
    - Keep photorealistic lighting, shadows, and lens bokeh natural.
    `;
    const inputs: (string | Blob)[] = options?.maskBlob
        ? [prompt, originalBlob, options.maskBlob]
        : [prompt, originalBlob];

    return generateImageInternal(IMAGE_MODEL, inputs, {
        resolution: options?.resolution || "2K",
    });
}

/**
 * Tier 1: Native Nano Banana 3 subject isolation with transparent alpha channel (RGBA PNG).
 */
export async function extractSubjectWithGemini(originalBlob: Blob): Promise<Blob> {
    const prompt =
        "Isolate the primary portrait subject with crisp hair-strand edges onto a transparent background. Do not alter the person's face, pose, or lighting.";
    return generateImageInternal(IMAGE_MODEL, [prompt, originalBlob], {
        transparentBackground: true,
        resolution: "2K",
    });
}

/**
 * Tier 1: Native Nano Banana 3 composition-preserving upscale (4K / 8K).
 */
export async function upscaleWithNanoBanana3(
    blob: Blob,
    resolution: "4K" | "8K" = "4K"
): Promise<Blob> {
    return generateImageInternal(
        IMAGE_MODEL,
        ["Upscale this photograph cleanly while preserving natural skin pores, micro-details, and exact composition.", blob],
        { resolution, task: ImageTask.UPSCALE }
    );
}

export async function evaluatePhotoScore(blob: Blob): Promise<{ score: number; reason: string }> {
    try {
        const data = await generateStructuredJSON<{ score: number; reason: string }>(
            [
                `You are an expert photography judge. Evaluate this image from 0 to 100.
Consider lighting, eye focus/sharpness, composition, and emotional expression.
Return JSON: { "score": number, "reason": "concise critique" }`,
                blob,
            ],
            {
                thinkingLevel: ThinkingLevel.LOW,
                responseSchema: {
                    type: Type.OBJECT,
                    properties: {
                        score: { type: Type.NUMBER },
                        reason: { type: Type.STRING },
                    },
                    required: ["score", "reason"],
                },
            }
        );
        return {
            score: Number(data.score) || 0,
            reason: data.reason || "No reason provided",
        };
    } catch (e) {
        logger.error("Gemini 4 Neon evaluatePhotoScore failed", e);
        return { score: 0, reason: "Gemini scoring failed" };
    }
}

export async function analyzeLightingCondition(originalBlob: Blob): Promise<string> {
    const parts = await buildParts([
        `Analyze the lighting on the MAIN SUBJECT in this photo in under 30 words covering direction, quality, and color temperature.
Format: "Subject is lit by [Direction] with [Quality] [Temperature] light."`,
        originalBlob,
    ]);
    const resp = await getGenAI().models.generateContent({
        model: PLANNER_MODEL,
        contents: [{ role: "user", parts }],
        config: { thinkingConfig: { thinkingLevel: ThinkingLevel.MINIMAL } },
    });
    return resp.text || "Natural ambient light";
}

export async function removeSubjectFromImage(originalBlob: Blob): Promise<Blob> {
    const prompt =
        "Remove the foreground person cleanly and inpaint the occluded background with natural photographic texture. Do not add new objects.";
    return generateImageInternal(IMAGE_MODEL, [prompt, originalBlob], { resolution: "2K" });
}

export async function optimizeBackground(bgBlob: Blob, lightingContext: string): Promise<Blob> {
    const prompt = `Remaster this clean background to match lighting context: "${lightingContext}". Denoise, add subtle optical f/2.8 depth-of-field bokeh, keep exact layout and realism.`;
    return generateImageInternal(IMAGE_MODEL, [prompt, bgBlob], { resolution: "2K" });
}

export async function mergeAndHarmonize(
    originalBlob: Blob,
    personBlob: Blob,
    backgroundBlob: Blob,
    lightingContext: string
): Promise<Blob> {
    const prompt = `Composite the subject (Image 2) into the enhanced background (Image 3) using Image 1 strictly for exact facial identity preservation. Match ambient light (${lightingContext}), contact shadows, and subtle rim light wrap. Never alter face geometry.`;
    return generateImageInternal(IMAGE_MODEL, [originalBlob, personBlob, backgroundBlob, prompt], {
        resolution: "2K",
    });
}

export async function editImageWithGemini(originalBlob: Blob, instruction: string): Promise<Blob> {
    return generateImageInternal(IMAGE_MODEL, [`Edit: ${instruction}`, originalBlob], { resolution: "2K" });
}

export interface ContentAnalysis {
    hasLivingBeings: boolean;
    subjectType: "person" | "animal" | "landscape" | "object";
    description: string;
}

export async function detectImageContent(blob: Blob): Promise<ContentAnalysis> {
    try {
        return await generateStructuredJSON<ContentAnalysis>(
            [
                `Analyze this image. Return JSON: { "hasLivingBeings": boolean, "subjectType": "person"|"animal"|"landscape"|"object", "description": string }`,
                blob,
            ],
            {
                thinkingLevel: ThinkingLevel.MINIMAL,
                responseSchema: {
                    type: Type.OBJECT,
                    properties: {
                        hasLivingBeings: { type: Type.BOOLEAN },
                        subjectType: { type: Type.STRING },
                        description: { type: Type.STRING },
                    },
                    required: ["hasLivingBeings", "subjectType", "description"],
                },
            }
        );
    } catch {
        return { hasLivingBeings: false, subjectType: "landscape", description: "Detection failed" };
    }
}

export async function testGeminiConnection(): Promise<string> {
    const resp = await getGenAI().models.generateContent({
        model: PLANNER_MODEL,
        contents: "Reply with OK.",
        config: { thinkingConfig: { thinkingLevel: ThinkingLevel.MINIMAL } },
    });
    return resp.text?.trim() || "OK";
}

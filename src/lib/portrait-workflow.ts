import { ThinkingLevel, Type } from "@google/genai";
import { generateImageInternal, generateStructuredJSON, IMAGE_MODEL } from "./gemini";
import { analyzePhotosBatch } from "./local-scorer";
import { logger } from "./logger";
import { toast } from "sonner";

export async function analyzePortraitForGen(originalBlob: Blob): Promise<{ description: string; suggestions: string }> {
    return generateStructuredJSON<{ description: string; suggestions: string }>(
        [
            `Analyze this portrait. Provide a brief visual description (max 20 words) and 3 specific high-end retouching suggestions focusing on lighting, background cleanup, and clarity while strictly preserving facial identity.`,
            originalBlob,
        ],
        {
            thinkingLevel: ThinkingLevel.LOW,
            responseSchema: {
                type: Type.OBJECT,
                properties: {
                    description: { type: Type.STRING },
                    suggestions: { type: Type.STRING },
                },
                required: ["description", "suggestions"],
            },
        }
    );
}

export async function generatePortraitMasterpiece(
    originalBlob: Blob,
    analysis: { description: string; suggestions: string }
): Promise<Blob> {
    const finalPrompt = `
    Edit this portrait with commercial magazine precision.
    CRITICAL IDENTITY PROTECTION:
    - Do NOT alter facial structure, eye shape, nose, or bone geometry.
    - Keep natural skin pores intact; strictly NO plastic airbrushed skin.
    Enhancements:
    1. Clean cinematic lighting & balanced color grade.
    2. Restore crisp micro-detail to eyes and hair.
    3. Apply specific refinements: ${analysis.suggestions}.
    Context: ${analysis.description}.
    `;
    return generateImageInternal(IMAGE_MODEL, [finalPrompt, originalBlob], { resolution: "2K" });
}

async function evaluatePortrait(blob: Blob): Promise<{ critique: string; fixPrompt: string }> {
    return generateStructuredJSON<{ critique: string; fixPrompt: string }>(
        [
            "Act as a high-end beauty retoucher. Critique this portrait focusing on skin texture realism, lighting harmony, and catching any AI artifacts.",
            blob,
        ],
        {
            thinkingLevel: ThinkingLevel.LOW,
            responseSchema: {
                type: Type.OBJECT,
                properties: {
                    critique: { type: Type.STRING },
                    fixPrompt: { type: Type.STRING },
                },
                required: ["critique", "fixPrompt"],
            },
        }
    );
}

async function refinePortrait(blob: Blob, instructions: string): Promise<Blob> {
    const prompt = `Refine this portrait based on feedback: ${instructions}.
Constraints: STRICTLY PRESERVE IDENTITY. Focus on lighting, texture realism, and background harmony only.`;
    return generateImageInternal(IMAGE_MODEL, [prompt, blob], { resolution: "2K" });
}

export async function runPortraitWorkflow(
    analysisBlob: Blob,
    generationBlob: Blob,
    mode: "instant" | "iterative",
    toastId: string | number
): Promise<{ blob: Blob; score: number; reason: string }> {
    logger.info(`🚀 Portrait Mode (Nano Banana 3): ${mode.toUpperCase()}`);

    toast.loading(
        mode === "instant" ? "Step 1: Nano Banana 3 portrait refine..." : "Round 1: Building high-fidelity base...",
        { id: toastId }
    );

    const analysisResult = await analyzePortraitForGen(analysisBlob);
    let currentBlob = await generatePortraitMasterpiece(generationBlob, analysisResult);
    let currentReason = `[Base] ${analysisResult.suggestions}`;

    if (mode === "iterative") {
        const MAX_LOOPS = 2;
        for (let i = 1; i <= MAX_LOOPS; i++) {
            toast.loading(`Round ${i + 1}: Reviewing texture and lighting...`, { id: toastId });
            const critique = await evaluatePortrait(currentBlob);
            logger.info(`[Portrait Loop ${i}] Critique: ${critique.critique}`);
            toast.loading(`Round ${i + 1}: Applying fix...`, { id: toastId });
            try {
                currentBlob = await refinePortrait(currentBlob, critique.fixPrompt);
                currentReason = `[Pro Refined] ${critique.critique}`;
            } catch (e) {
                logger.error("Portrait loop failed", e);
                break;
            }
        }
    }

    const finalRes = await analyzePhotosBatch([{ id: "final", blob: currentBlob }], "local-fast");
    return { blob: currentBlob, score: finalRes[0].score, reason: currentReason };
}

import { ThinkingLevel, Type } from "@google/genai";
import { generateImageInternal, generateStructuredJSON, IMAGE_MODEL } from "./gemini";
import { analyzePhotosBatch } from "./local-scorer";
import { logger } from "./logger";
import { toast } from "sonner";

export async function evaluateLandscape(blob: Blob): Promise<{ score: number; critique: string; improvementPrompt: string }> {
    return generateStructuredJSON<{ score: number; critique: string; improvementPrompt: string }>(
        [
            `Act as a strict National Geographic Photo Editor.
Analyze this landscape photo:
1. Score it from 1.0 to 10.0 based on technical quality, lighting, and composition.
2. Identify MAJOR flaws (hazy, flat lighting, noise, distracting elements).
3. Write a precise "improvementPrompt" for an AI image enhancer to fix these issues while preserving realism and exact scene structure.`,
            blob,
        ],
        {
            thinkingLevel: ThinkingLevel.LOW,
            responseSchema: {
                type: Type.OBJECT,
                properties: {
                    score: { type: Type.NUMBER, description: "Aesthetic score 1-10" },
                    critique: { type: Type.STRING, description: "Short critique of flaws" },
                    improvementPrompt: { type: Type.STRING, description: "Specific instructions for the AI image enhancer" },
                },
                required: ["score", "critique", "improvementPrompt"],
            },
        }
    );
}

export async function optimizeLandscape(blob: Blob, instruction: string): Promise<Blob> {
    const prompt = `
    Act as a Professional Retoucher.
    Task: Improve this image based on the specific feedback.
    Feedback/Instruction: "${instruction}"
    Constraints:
    - Maintain photorealism and exact composition.
    - Improve dynamic range, micro-contrast, and clarity.
    - Do not hallucinate new objects.
    `;
    return generateImageInternal(IMAGE_MODEL, [prompt, blob], { resolution: "2K" });
}

export async function runLandscapeWorkflow(
    analysisBlob: Blob,
    generationBlob: Blob,
    mode: "instant" | "iterative",
    toastId: string | number
): Promise<{ blob: Blob; score: number; reason: string }> {
    logger.info(`🏞️ Landscape Mode (Nano Banana 3): ${mode.toUpperCase()}`);

    let loopBlob = generationBlob;
    let loopScore = 0;
    let loopReason = "Initial Capture";
    let iteration = 0;

    const MAX_LOOPS = mode === "instant" ? 1 : 3;
    const TARGET_SCORE_LANDSCAPE = 9.0;

    while (iteration < MAX_LOOPS) {
        iteration++;
        toast.loading(
            mode === "instant"
                ? "Rendering with Gemini 4 Neon + Nano Banana 3..."
                : `Round ${iteration}/${MAX_LOOPS}: AI review and refinement...`,
            { id: toastId }
        );

        const blobToEvaluate = iteration === 1 && analysisBlob ? analysisBlob : loopBlob;
        const evalResult = await evaluateLandscape(blobToEvaluate);

        loopScore = evalResult.score;
        loopReason = evalResult.critique;
        logger.info(`[Loop ${iteration}] Score: ${loopScore}, Fix: ${evalResult.improvementPrompt}`);

        if (mode === "iterative" && loopScore >= TARGET_SCORE_LANDSCAPE) {
            toast.success(`Target met! Score: ${loopScore}`, { id: toastId });
            break;
        }

        toast.loading(`Round ${iteration}: Fixing: ${evalResult.critique.slice(0, 24)}...`, { id: toastId });
        try {
            loopBlob = await optimizeLandscape(loopBlob, evalResult.improvementPrompt);
        } catch (e) {
            logger.error("Generation failed", e);
            break;
        }

        if (mode === "instant") break;
        if (iteration === MAX_LOOPS) {
            toast("Max loops reached", { id: toastId });
            break;
        }
    }

    const finalRes = await analyzePhotosBatch([{ id: "final", blob: loopBlob }], "local-fast");
    return { blob: loopBlob, score: finalRes[0].score, reason: loopReason };
}

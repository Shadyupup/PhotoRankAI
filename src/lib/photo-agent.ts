/**
 * PhotoRank AI v2.0 — Intent-Driven Photo Agent Harness
 *
 * Architecture:
 *   Layer 1 (Zero-Latency Deterministic Router):
 *     Common commands (select top N, hide blinks, sort, burst dedup, undo, export XMP, Tier 0 retouch)
 *     execute instantly at 0 LLM cost and work offline without an API key.
 *   Layer 2 (Gemini 4 Neon Planner via @google/genai):
 *     Complex free-form natural language requests ("挑 20 张笑得最自然的户外人像，去掉闭眼和重复连拍")
 *     are translated into structured intent tool calls using `gemini-4-neon` (thinkingLevel: LOW/MEDIUM).
 *     The LLM NEVER receives raw pixels of 3,000 photos — only catalog statistics & active selection IDs.
 */

import { ThinkingLevel, Type } from "@google/genai";
import { generateStructuredJSON } from "./gemini";
import type { CullPlanResult } from "./local-scorer";

export type AgentActionType =
    | "cull_plan"
    | "search_semantic"
    | "filter_view"
    | "group_bursts"
    | "retouch_selected"
    | "upscale_selected"
    | "train_preferences"
    | "export_xmp"
    | "export_files"
    | "undo"
    | "reset_filters"
    | "reply_only";

export interface AgentToolPlan {
    action: AgentActionType;
    assistantMessage: string;
    requiresConfirmation?: boolean;
    estimatedCostHint?: string;
    params?: {
        targetCount?: number;
        targetRatio?: number;
        minScore?: number;
        excludeFlags?: string[];
        dedupeBursts?: boolean;
        hasFace?: boolean;
        minSmile?: number;
        intentQuery?: string;
        sortMode?: "score" | "date";
        hideDefects?: boolean;
        pickFilter?: "all" | "picked" | "rejected";
        retouchTier?: "tier0" | "tier1" | "tier1-combo" | "tier2" | "upscale-4k";
        retouchInstruction?: string;
    };
}

export interface AgentContextSummary {
    totalPhotos: number;
    scoredPhotos: number;
    pickedCount: number;
    rejectedCount: number;
    eyesClosedCount: number;
    blurryCount: number;
    facePhotoCount: number;
    selectedIds: string[];
    locale: "en" | "zh";
}

export interface ChatMessage {
    id: string;
    role: "user" | "assistant";
    text: string;
    timestamp: number;
    card?:
        | { type: "cull_plan"; plan: CullPlanResult; applied?: boolean; intentLabel: string }
        | { type: "burst_review"; groups: CullPlanResult["needs_review_groups"] }
        | { type: "confirm_retouch"; targetIds: string[]; tier: "tier0" | "tier1" | "tier1-combo" | "tier2" | "upscale-4k"; instruction?: string; estimatedCost: string; executed?: boolean }
        | { type: "undo_banner"; summary: string };
}

function hasGeminiKey(): boolean {
    if (typeof localStorage !== "undefined" && localStorage.getItem("photorank_gemini_api_key")) {
        return true;
    }
    return Boolean(import.meta.env.VITE_GEMINI_API_KEY);
}

/**
 * Layer 1: Zero-latency deterministic parser for common photographer workflows.
 * Returns null if the utterance is complex and should be routed to Gemini 4 Neon.
 */
export function tryFastDeterministicRoute(
    input: string,
    ctx: AgentContextSummary
): AgentToolPlan | null {
    const raw = input.trim();
    const lower = raw.toLowerCase();

    // 1. Undo
    if (/^(undo|撤销|撤回|回退|还原上一步|\/undo)$/i.test(raw)) {
        return {
            action: "undo",
            assistantMessage: ctx.locale === "zh" ? "正在撤销上一步操作..." : "Undoing the last action...",
        };
    }

    // 2. Reset filters / show all
    if (/^(显示全部|重置筛选|清除筛选|清空过滤|reset|show all|clear filters|\/reset)$/i.test(raw)) {
        return {
            action: "reset_filters",
            assistantMessage: ctx.locale === "zh" ? "已重置所有筛选条件，显示全部照片。" : "Cleared all filters and showing all photos.",
        };
    }

    // 3. Export XMP (Lightroom / Capture One)
    if (/(导出.*xmp|生成.*xmp|lightroom|capture\s*one|export\s*xmp|\/xmp)/i.test(lower)) {
        return {
            action: "export_xmp",
            assistantMessage:
                ctx.locale === "zh"
                    ? "正在为当前照片生成标准 Adobe XMP Sidecar（含星级、颜色标签和缺陷备注，可直接导入 Lightroom / Capture One）..."
                    : "Generating standard Adobe XMP sidecars (ratings, color labels, defect notes) for Lightroom / Capture One...",
        };
    }

    // 4. Export files
    if (/^(导出照片|导出选中|导出入选|export|export photos|\/export)$/i.test(raw)) {
        return {
            action: "export_files",
            assistantMessage: ctx.locale === "zh" ? "正在打开导出目录选择器..." : "Opening export destination picker...",
        };
    }

    // 5. Group similar / bursts
    if (/^(连拍分组|去重|折叠连拍|group similar|dedupe|bursts|\/bursts)$/i.test(raw)) {
        return {
            action: "group_bursts",
            assistantMessage: ctx.locale === "zh" ? "正在按 SigLIP2 视觉相似度折叠连拍照片..." : "Grouping visually similar burst shots via SigLIP2 embeddings...",
        };
    }

    // 5b. Train personal aesthetic preference flywheel & rerank
    if (/(学习.*审美|个人审美|偏好重排|按我的.*排序|学习偏好|train.*prefer|personal.*style|rerank.*taste)/i.test(lower)) {
        return {
            action: "train_preferences",
            assistantMessage:
                ctx.locale === "zh"
                    ? "正在根据你的入选、淘汰与星标历史训练本地个人审美模型，并为目录重排分数..."
                    : "Training local personal aesthetic preference model from your picks, rejections, and star ratings...",
        };
    }

    // 5c. 4K Upscale via Nano Banana 3
    if (/(4k\s*放大|高清放大|超分|upscale\s*4k|upscale)/i.test(lower)) {
        return {
            action: "upscale_selected",
            requiresConfirmation: true,
            estimatedCostHint: ctx.locale === "zh" ? "云端 Nano Banana 3 · 4K 保构图超分" : "Cloud Nano Banana 3 · 4K Upscale",
            assistantMessage:
                ctx.locale === "zh"
                    ? "已准备使用 **Nano Banana 3** 执行保构图 4K 高清放大："
                    : "Prepared **Nano Banana 3** 4K composition-preserving upscale:",
            params: { retouchTier: "upscale-4k" },
        };
    }

    // 6. Retouch selected photos (Tier 0 / Tier 1 / Tier 2)
    if (/(一键美图|磨皮|保毛孔|人像精修|精修|路人|杂物|换背景|背景虚化|反光|飞发|重打光|ic-light|comfyui|retouch|beauty|relight|remove\s+background)/i.test(lower)) {
        const isTier2 = /(重打光|逆光|日落光|ic-light|comfyui|relight)/i.test(lower);
        const isCombo = /(人景|人物.*背景|背景.*人物|路人.*磨皮|磨皮.*背景|磨皮.*路人|磨皮.*杂物)/i.test(lower);
        const isTier1 = !isTier2 && !isCombo && /(路人|杂物|换背景|背景|反光|飞发|nano banana|remove|background|glare)/i.test(lower);
        const tier: "tier0" | "tier1" | "tier1-combo" | "tier2" = isTier2
            ? "tier2"
            : isCombo
                ? "tier1-combo"
                : isTier1
                    ? "tier1"
                    : "tier0";

        return {
            action: "retouch_selected",
            requiresConfirmation: tier !== "tier0",
            estimatedCostHint:
                tier === "tier0"
                    ? ctx.locale === "zh" ? "本地免费 · 全分辨率保毛孔不改脸" : "Free local · Full-res identity lock"
                    : tier === "tier2"
                        ? ctx.locale === "zh" ? "本地 ComfyUI (:8188) IC-Light" : "Local ComfyUI (:8188) IC-Light"
                        : ctx.locale === "zh" ? "云端 Nano Banana 3（含人脸锁定回贴）" : "Cloud Nano Banana 3 + face-lock composite",
            assistantMessage:
                ctx.locale === "zh"
                    ? `已准备使用 **${tier.toUpperCase()}** 模式处理所选照片。`
                    : `Prepared **${tier.toUpperCase()}** retouch pipeline for your selection.`,
            params: {
                retouchTier: tier,
                retouchInstruction: raw,
            },
        };
    }

    // 7. Quick target-count / percentage culling ("挑 20 张", "选前 30% 去闭眼", "pick top 50")
    const countMatch = raw.match(/(?:挑|选|留|keep|pick|select|cull).*?(\d+)\s*(?:张|photos?|shots?|pics?)?/i);
    const ratioMatch = raw.match(/(\d{1,2})\s*%/);
    const mentionsCull = /(挑|选|去闭眼|去重|去连拍|废片|最佳|cull|pick|keep|top|best)/i.test(lower);

    if (mentionsCull && (countMatch || ratioMatch || /(去闭眼|去糊|排除闭眼|hide blink|no blink)/i.test(lower))) {
        const targetCount = !ratioMatch && countMatch ? parseInt(countMatch[1], 10) : undefined;
        const targetRatio = ratioMatch ? Math.min(1, Math.max(0.05, parseInt(ratioMatch[1], 10) / 100)) : undefined;
        const wantSmile = /(笑|微笑|开心|smile|smiling|happy)/i.test(lower);
        const wantPortrait = wantSmile || /(人像|人物|新娘|新郎|父母|合影|合照|portrait|person|people|face)/i.test(lower);
        const minScoreMatch = raw.match(/(\d{2})\s*(?:分以上|\+)/);

        // If user mentions specific semantic subjects beyond simple portrait/smile, pass intentQuery to SigLIP2
        const hasSemanticNuance = /(户外|海边|日落|父母|新娘|猫|狗|宠物|建筑|山|雪|夜景|花|美食|sunset|outdoor|bride|cat|dog|night|beach)/i.test(lower);

        return {
            action: "cull_plan",
            assistantMessage:
                ctx.locale === "zh"
                    ? "已根据你的交付意图生成选片预览方案（未修改任何原片，可调节张数或点击应用）："
                    : "Generated a non-destructive culling plan based on your criteria (adjust or apply below):",
            params: {
                targetCount,
                targetRatio,
                minScore: minScoreMatch ? parseInt(minScoreMatch[1], 10) : 0,
                excludeFlags: ["eyes_closed", "eye_out_of_focus", "blurry", "utility_image"],
                dedupeBursts: true,
                hasFace: wantPortrait ? true : undefined,
                minSmile: wantSmile ? 0.35 : undefined,
                intentQuery: hasSemanticNuance ? raw : undefined,
            },
        };
    }

    // 8. Pure score filter / hide defects ("只看 80 分以上", "隐藏闭眼", "只看已入选")
    const scoreOnly = raw.match(/^(?:只看|筛选|filter|show)?\s*(\d{2})\s*(?:分以上|\+)$/i);
    if (scoreOnly) {
        const ms = parseInt(scoreOnly[1], 10);
        return {
            action: "filter_view",
            assistantMessage: ctx.locale === "zh" ? `已筛选 ${ms} 分以上的照片。` : `Filtered to photos scoring ${ms}+.`,
            params: { minScore: ms, sortMode: "score" },
        };
    }

    if (/^(隐藏闭眼|剔除废片|隐藏废片|hide blinks|hide defects)$/i.test(raw)) {
        return {
            action: "filter_view",
            assistantMessage: ctx.locale === "zh" ? "已隐藏检测到闭眼/虚焦/模糊的照片。" : "Hiding photos flagged with closed eyes or blur.",
            params: { hideDefects: true },
        };
    }

    if (/^(只看已选|只看入选|show picked|picked only)$/i.test(raw)) {
        return {
            action: "filter_view",
            assistantMessage: ctx.locale === "zh" ? "已切换为仅显示已入选（Picked）照片。" : "Showing picked photos only.",
            params: { pickFilter: "picked" },
        };
    }

    return null;
}

/**
 * Multi-step intent planner: splits chained commands ("挑 20 张去闭眼，然后导出 XMP")
 * into sequential AgentToolPlans (max 2 steps for predictability & safety).
 */
export async function planMultiStepAgentCommand(
    userPrompt: string,
    ctx: AgentContextSummary
): Promise<AgentToolPlan[]> {
    const splitMatch = userPrompt.split(/(?:[,，。]\s*(?:然后|接着|再|并|顺便)|(?:\s+and\s+then\s+|\s+then\s+))/i)
        .map(s => s.trim())
        .filter(Boolean);

    if (splitMatch.length >= 2) {
        const firstFast = tryFastDeterministicRoute(splitMatch[0], ctx);
        const secondFast = tryFastDeterministicRoute(splitMatch[1], ctx);
        if (firstFast && secondFast && firstFast.action !== secondFast.action) {
            return [firstFast, secondFast];
        }
    }

    const single = await planAgentCommand(userPrompt, ctx);
    return [single];
}

/**
 * Layer 2: Gemini 4 Neon Intent Planner (falls back to SigLIP2 semantic search if no API key).
 */
export async function planAgentCommand(
    userPrompt: string,
    ctx: AgentContextSummary
): Promise<AgentToolPlan> {
    // 1. Fast zero-cost deterministic route first
    const fastPlan = tryFastDeterministicRoute(userPrompt, ctx);
    if (fastPlan) return fastPlan;

    // 2. If no Gemini API key, route directly to local SigLIP2 semantic search!
    if (!hasGeminiKey()) {
        return {
            action: "search_semantic",
            assistantMessage:
                ctx.locale === "zh"
                    ? `正在使用本地 SigLIP2 向量索引为你搜索：“${userPrompt}”`
                    : `Searching locally with SigLIP2 embeddings for: "${userPrompt}"`,
            params: {
                intentQuery: userPrompt,
                excludeFlags: ["eyes_closed", "utility_image"],
            },
        };
    }

    // 3. Complex free-form intent -> Gemini 4 Neon structured tool planning (ThinkingLevel.LOW)
    try {
        const systemInstruction = `You are the AI orchestrator of PhotoRank AI v2.0, an intent-driven desktop photography workspace.
Convert the photographer's request into ONE structured tool action.
Current catalog context:
- total=${ctx.totalPhotos}, scored=${ctx.scoredPhotos}, picked=${ctx.pickedCount}, rejected=${ctx.rejectedCount}
- eyesClosed=${ctx.eyesClosedCount}, blurry=${ctx.blurryCount}, facePhotos=${ctx.facePhotoCount}
- currentlySelectedIds=${ctx.selectedIds.length}
- userLocale=${ctx.locale}

Rules:
1. Choose "cull_plan" whenever the user asks to pick/select/cull photos (with targetCount, targetRatio, hasFace, minSmile, excludeFlags, dedupeBursts, intentQuery).
2. Choose "search_semantic" when the user wants to find photos matching a visual description/scene/subject.
3. Choose "retouch_selected" for beauty/skin/background/relighting requests:
   - "tier0": skin smoothing, pores preserved, blemish removal, natural portrait retouch (FREE local).
   - "tier1": remove bystanders/objects/glare/background cleanup via Nano Banana 3 with face lock.
   - "tier1-combo": both portrait skin retouch AND background cleanup.
   - "tier2": dramatic directional relighting via optional local ComfyUI IC-Light.
4. Choose "export_xmp" for Lightroom/Capture One XMP export, "export_files" for file copy export, "undo" to revert, "group_bursts" for burst grouping, "filter_view" for view filters.
5. Keep assistantMessage concise and in ${ctx.locale === "zh" ? "Chinese" : "English"}.`;

        const plan = await generateStructuredJSON<AgentToolPlan>(
            [userPrompt],
            {
                systemInstruction,
                thinkingLevel: ThinkingLevel.LOW,
                responseSchema: {
                    type: Type.OBJECT,
                    properties: {
                        action: {
                            type: Type.STRING,
                            enum: [
                                "cull_plan",
                                "search_semantic",
                                "filter_view",
                                "group_bursts",
                                "retouch_selected",
                                "export_xmp",
                                "export_files",
                                "undo",
                                "reset_filters",
                                "reply_only",
                            ],
                        },
                        assistantMessage: { type: Type.STRING },
                        requiresConfirmation: { type: Type.BOOLEAN },
                        params: {
                            type: Type.OBJECT,
                            properties: {
                                targetCount: { type: Type.NUMBER },
                                targetRatio: { type: Type.NUMBER },
                                minScore: { type: Type.NUMBER },
                                excludeFlags: { type: Type.ARRAY, items: { type: Type.STRING } },
                                dedupeBursts: { type: Type.BOOLEAN },
                                hasFace: { type: Type.BOOLEAN },
                                minSmile: { type: Type.NUMBER },
                                intentQuery: { type: Type.STRING },
                                sortMode: { type: Type.STRING },
                                hideDefects: { type: Type.BOOLEAN },
                                pickFilter: { type: Type.STRING },
                                retouchTier: { type: Type.STRING },
                                retouchInstruction: { type: Type.STRING },
                            },
                        },
                    },
                    required: ["action", "assistantMessage"],
                },
            }
        );

        return plan;
    } catch (e) {
        // Graceful offline fallback to SigLIP2 semantic search
        return {
            action: "search_semantic",
            assistantMessage:
                ctx.locale === "zh"
                    ? `云端编排暂不可用，已自动切换本地 SigLIP2 语义检索：“${userPrompt}”`
                    : `Cloud planner unavailable; falling back to local SigLIP2 semantic search for "${userPrompt}".`,
            params: {
                intentQuery: userPrompt,
            },
        };
    }
}

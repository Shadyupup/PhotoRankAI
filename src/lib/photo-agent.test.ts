import { describe, it, expect } from 'vitest';
import { planMultiStepAgentCommand, tryFastDeterministicRoute, type AgentContextSummary } from './photo-agent';

const baseCtx: AgentContextSummary = {
    totalPhotos: 100,
    scoredPhotos: 100,
    pickedCount: 10,
    rejectedCount: 5,
    eyesClosedCount: 8,
    blurryCount: 4,
    facePhotoCount: 60,
    selectedIds: ['p1', 'p2'],
    locale: 'zh',
};

describe('photo-agent deterministic fast router', () => {
    it('routes target count + smile + no-blink culling without calling LLM', () => {
        const plan = tryFastDeterministicRoute('挑出 20 张微笑不闭眼的人像，去掉连拍重复', baseCtx);
        expect(plan).not.toBeNull();
        expect(plan!.action).toBe('cull_plan');
        expect(plan!.params?.targetCount).toBe(20);
        expect(plan!.params?.hasFace).toBe(true);
        expect(plan!.params?.minSmile).toBeGreaterThan(0);
        expect(plan!.params?.excludeFlags).toContain('eyes_closed');
        expect(plan!.params?.dedupeBursts).toBe(true);
    });

    it('routes percentage culling cleanly', () => {
        const plan = tryFastDeterministicRoute('选出前 30%，去掉闭眼和连拍', baseCtx);
        expect(plan?.action).toBe('cull_plan');
        expect(plan?.params?.targetRatio).toBeCloseTo(0.3, 2);
    });

    it('routes Tier 0, Tier 1, Combo, and Tier 2 ComfyUI retouch requests accurately', () => {
        expect(tryFastDeterministicRoute('给选中照片做保毛孔自然磨皮', baseCtx)?.params?.retouchTier).toBe('tier0');
        expect(tryFastDeterministicRoute('帮我把背景路人去掉', baseCtx)?.params?.retouchTier).toBe('tier1');
        expect(tryFastDeterministicRoute('人物保毛孔磨皮并且把背景杂物清掉', baseCtx)?.params?.retouchTier).toBe('tier1-combo');
        expect(tryFastDeterministicRoute('用 ComfyUI IC-Light 给我加日落逆光重打光', baseCtx)?.params?.retouchTier).toBe('tier2');
    });

    it('routes XMP export and undo deterministically', () => {
        expect(tryFastDeterministicRoute('导出 Lightroom XMP', baseCtx)?.action).toBe('export_xmp');
        expect(tryFastDeterministicRoute('撤销', baseCtx)?.action).toBe('undo');
    });

    it('routes preference training and 4K upscale commands', () => {
        expect(tryFastDeterministicRoute('学习我的审美偏好并重排', baseCtx)?.action).toBe('train_preferences');
        expect(tryFastDeterministicRoute('帮我把选中照片 4K 放大', baseCtx)?.action).toBe('upscale_selected');
    });

    it('chains multi-step commands cleanly without LLM latency', async () => {
        const plans = await planMultiStepAgentCommand('选出前 30% 去掉闭眼，然后导出 XMP', baseCtx);
        expect(plans).toHaveLength(2);
        expect(plans[0].action).toBe('cull_plan');
        expect(plans[1].action).toBe('export_xmp');
    });
});

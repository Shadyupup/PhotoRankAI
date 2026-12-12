import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockGenerateStructuredJSON = vi.fn().mockResolvedValue({
    score: 7.5,
    critique: 'Slightly hazy, flat lighting',
    improvementPrompt: 'Increase contrast and clarity',
});

vi.mock('./lib/gemini', () => ({
    generateStructuredJSON: (...args: unknown[]) => mockGenerateStructuredJSON(...args),
    generateImageInternal: vi.fn().mockResolvedValue(new Blob(['enhanced'], { type: 'image/jpeg' })),
    IMAGE_MODEL: 'gemini-nano-banana-3',
}));

vi.mock('./lib/local-scorer', () => ({
    analyzePhotosBatch: vi.fn().mockResolvedValue([
        { file_id: 'final', score: 72.3, reason: 'Good aesthetics' },
    ]),
}));

vi.mock('./lib/logger', () => ({
    logger: {
        info: vi.fn(),
        success: vi.fn(),
        error: vi.fn(),
        warn: vi.fn(),
    },
}));

vi.mock('sonner', () => ({
    toast: Object.assign(vi.fn(), {
        loading: vi.fn(),
        success: vi.fn(),
        error: vi.fn(),
    }),
}));

import { runLandscapeWorkflow } from './lib/landscape-workflow';
import { analyzePhotosBatch } from './lib/local-scorer';

describe('Landscape Workflow (Gemini 4 Neon + Nano Banana 3)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockGenerateStructuredJSON.mockResolvedValue({
            score: 7.5,
            critique: 'Slightly hazy, flat lighting',
            improvementPrompt: 'Increase contrast and clarity',
        });
    });

    it('should return a score in the 0-100 range (normalized via local scorer)', async () => {
        const analysisBlob = new Blob(['analysis-img'], { type: 'image/jpeg' });
        const generationBlob = new Blob(['gen-img'], { type: 'image/jpeg' });

        const result = await runLandscapeWorkflow(analysisBlob, generationBlob, 'instant', 'toast-1');
        expect(result.score).toBe(72.3);
        expect(result.score).toBeGreaterThanOrEqual(0);
        expect(result.score).toBeLessThanOrEqual(100);
    });

    it('should call analyzePhotosBatch for final scoring', async () => {
        const analysisBlob = new Blob(['analysis-img'], { type: 'image/jpeg' });
        const generationBlob = new Blob(['gen-img'], { type: 'image/jpeg' });

        await runLandscapeWorkflow(analysisBlob, generationBlob, 'instant', 'toast-1');
        expect(analyzePhotosBatch).toHaveBeenCalledTimes(1);
        expect(analyzePhotosBatch).toHaveBeenCalledWith(
            [{ id: 'final', blob: expect.any(Blob) }],
            'local-fast'
        );
    });

    it('should return a Blob result', async () => {
        const analysisBlob = new Blob(['analysis-img'], { type: 'image/jpeg' });
        const generationBlob = new Blob(['gen-img'], { type: 'image/jpeg' });

        const result = await runLandscapeWorkflow(analysisBlob, generationBlob, 'instant', 'toast-1');
        expect(result.blob).toBeInstanceOf(Blob);
        expect(result.reason).toBeDefined();
    });

    it('iterative mode should still normalize final score to 0-100', async () => {
        const analysisBlob = new Blob(['analysis-img'], { type: 'image/jpeg' });
        const generationBlob = new Blob(['gen-img'], { type: 'image/jpeg' });

        mockGenerateStructuredJSON.mockResolvedValueOnce({
            score: 9.5,
            critique: 'Excellent',
            improvementPrompt: 'Minor tweaks',
        });

        const result = await runLandscapeWorkflow(analysisBlob, generationBlob, 'iterative', 'toast-2');
        expect(result.score).toBe(72.3);
    });
});

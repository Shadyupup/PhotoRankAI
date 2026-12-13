import { useEffect, useState, useRef } from 'react';
import { useLiveQuery } from 'dexie-react-hooks';
import { db, type RetouchTier } from '@/lib/db';
import {
    X,
    Sparkles,
    Loader2,
    Crown,
    Shield,
    Wand2,
    Layers,
    Sun,
    ArrowLeftRight,
    RefreshCw,
    ArrowLeft,
    EyeOff,
    Smile,
    SlidersHorizontal,
    Maximize2,
} from 'lucide-react';
import { LOCAL_SCORER_URL, type Tier0RetouchOptions } from '@/lib/local-scorer';
import { cn } from '@/lib/utils';
import { useAutoOptimizer } from '@/hooks/useAutoOptimizer';
import { ComparisonSlider } from './ComparisonSlider';
import { toast } from 'sonner';
import { useTranslation } from '@/i18n';

interface PhotoDetailModalProps {
    photoId: string;
    onClose: () => void;
}

export function PhotoDetailModal({ photoId, onClose }: PhotoDetailModalProps) {
    const photo = useLiveQuery(() => db.photos.get(photoId), [photoId]);
    const { startOptimization, isOptimizing } = useAutoOptimizer();
    const { t, locale } = useTranslation();
    const isZh = locale === 'zh';

    const [currentSrc, setCurrentSrc] = useState<string | null>(null);
    const [originalSrc, setOriginalSrc] = useState<string | null>(null);

    const [mode, setMode] = useState<RetouchTier>('tier0');
    const [instruction, setInstruction] = useState('');
    const [showTier0Sliders, setShowTier0Sliders] = useState(false);
    const [tier0Opts, setTier0Opts] = useState<Required<Tier0RetouchOptions>>({
        smoothness: 0.55,
        blemish_removal: 0.55,
        texture_preserve: 0.92,
        even_tone: 0.55,
        eye_brighten: 0.45,
        global_tone: 0.22,
    });
    const [isComparing, setIsComparing] = useState(false);

    const [sliderPosition, setSliderPosition] = useState(50);
    const prevSliderPositionRef = useRef(50);

    useEffect(() => {
        if (!photo) return;
        let url1 = '';
        let url2 = '';

        const loadContent = async () => {
            try {
                const filePath = photo.filePath || (photo.file as { path?: string } | undefined)?.path;

                if (photo.originalBlob && (photo.analysisBlob || photo.previewBlob)) {
                    const enhancedData = photo.analysisBlob || photo.previewBlob;
                    const enhancedBlob = new Blob([enhancedData!], { type: 'image/jpeg' });
                    url1 = URL.createObjectURL(enhancedBlob);
                    setCurrentSrc(url1);
                } else if (filePath) {
                    url1 = `${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(filePath)}`;
                    setCurrentSrc(url1);
                } else {
                    let mainBlob: Blob | undefined;
                    if (photo.handle) {
                        try { mainBlob = await photo.handle.getFile(); } catch { /* stale */ }
                    }
                    if (!mainBlob && photo.file instanceof Blob) mainBlob = photo.file;
                    if (!mainBlob && photo.analysisBlob) mainBlob = new Blob([photo.analysisBlob], { type: 'image/jpeg' });
                    if (!mainBlob && photo.previewBlob) mainBlob = new Blob([photo.previewBlob], { type: 'image/jpeg' });
                    if (mainBlob) { url1 = URL.createObjectURL(mainBlob); setCurrentSrc(url1); }
                }

                if (photo.originalBlob) {
                    url2 = URL.createObjectURL(new Blob([photo.originalBlob], { type: 'image/jpeg' }));
                    setOriginalSrc(url2);
                } else {
                    setOriginalSrc(null);
                }
            } catch (e) {
                console.error("Failed to load image content", e);
            }
        };

        loadContent();
        return () => {
            if (url1 && url1.startsWith('blob:')) URL.revokeObjectURL(url1);
            if (url2 && url2.startsWith('blob:')) URL.revokeObjectURL(url2);
        };
    }, [photo]);

    const backdropMouseDownRef = useRef<EventTarget | null>(null);
    const handleBackdropMouseDown = (e: React.MouseEvent) => {
        backdropMouseDownRef.current = e.target === e.currentTarget ? e.target : null;
    };
    const handleBackdropMouseUp = (e: React.MouseEvent) => {
        if (e.target === e.currentTarget && backdropMouseDownRef.current === e.currentTarget) onClose();
        backdropMouseDownRef.current = null;
    };

    const startCompare = () => {
        setIsComparing(true);
        prevSliderPositionRef.current = sliderPosition;
        setSliderPosition(0);
    };
    const endCompare = () => {
        setIsComparing(false);
        setSliderPosition(prevSliderPositionRef.current);
    };

    const handleRevert = async () => {
        if (!photo || !photo.originalBlob) return;
        const originalScore = photo.originalScore ?? 0;
        // Fix v1 bug: also clear enhancedFilePath and retouchTier so export uses original file again
        await db.photos.update(photo.id, {
            analysisBlob: undefined,
            previewBlob: photo.originalBlob,
            score: originalScore,
            originalScore: undefined,
            originalBlob: undefined,
            enhancedFilePath: undefined,
            retouchTier: undefined,
            reason: t('detail.revertedReason')
        });
        toast.info(t('detail.revertTitle'), {
            description: t('detail.revertDesc').replace('{score}', originalScore.toFixed(1))
        });
        window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
    };

    const handleRescore = async () => {
        if (!photo) return;
        const hasEnhancement = !!photo.originalBlob;
        const hasFilePath = !!photo.filePath;
        if (!photo.previewBlob && !hasFilePath) {
            toast.error(t('detail.noDataForRescore'));
            return;
        }
        toast.success(hasEnhancement ? t('detail.rescoringEnhanced') : t('detail.addedToQueue'));
        const updateData: Partial<import('@/lib/db').PhotoMetadata> = {
            status: 'queued',
            score: undefined,
            reason: undefined,
        };
        if (photo.previewBlob) updateData.analysisBlob = photo.previewBlob;
        await db.photos.update(photo.id, updateData);
        window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
    };

    if (!photo) {
        return (
            <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/90 backdrop-blur-md">
                <Loader2 className="animate-spin text-white" size={44} />
            </div>
        );
    }

    const isMasterpiece = !!photo.originalBlob;
    const canShowComparison = isMasterpiece && originalSrc && currentSrc;
    const displayScore = (isComparing && photo.originalScore) ? photo.originalScore : photo.score;
    const flags = photo.flags || [];

    const tiers: Array<{ id: RetouchTier; label: string; sub: string; icon: React.ReactNode; color: string }> = [
        {
            id: 'tier0',
            label: isZh ? 'Tier 0 保毛孔' : 'Tier 0 Native',
            sub: isZh ? '本地全分辨率 · 不改脸' : 'Local full-res · 0% drift',
            icon: <Shield size={13} />,
            color: 'emerald',
        },
        {
            id: 'tier1',
            label: isZh ? 'Tier 1 改背景' : 'Tier 1 Bg Clean',
            sub: isZh ? 'Nano Banana 3 锁脸' : 'Nano Banana 3 + lock',
            icon: <Wand2 size={13} />,
            color: 'blue',
        },
        {
            id: 'tier1-combo',
            label: isZh ? '人景分修大片' : 'Portrait + Bg',
            sub: isZh ? 'T0 修人 + T1 修景' : 'T0 face + T1 bg',
            icon: <Layers size={13} />,
            color: 'purple',
        },
        {
            id: 'tier2',
            label: isZh ? 'Tier 2 重打光' : 'Tier 2 IC-Light',
            sub: isZh ? '本地 ComfyUI (:8188)' : 'Local ComfyUI (:8188)',
            icon: <Sun size={13} />,
            color: 'amber',
        },
    ];

    const needsInstruction = mode === 'tier1' || mode === 'tier1-combo' || mode === 'tier2';

    return (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/90 backdrop-blur-md p-6"
            onMouseDown={handleBackdropMouseDown} onMouseUp={handleBackdropMouseUp}>
            <div className="bg-[#0F0F11] rounded-2xl overflow-hidden max-w-6xl w-full h-[86vh] flex flex-col md:flex-row shadow-2xl border border-white/10"
                onClick={e => e.stopPropagation()}>
                {/* Image Stage */}
                <div className="flex-1 bg-[#050506] flex items-center justify-center relative overflow-hidden">
                    <button onClick={onClose}
                        className="absolute top-4 left-4 z-10 flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-black/60 backdrop-blur-md text-white text-xs font-medium hover:bg-black/80 transition-colors border border-white/10">
                        <ArrowLeft size={14} />
                        {t('detail.back')}
                    </button>

                    <div className="w-full h-full flex items-center justify-center overflow-hidden">
                        {canShowComparison ? (
                            <ComparisonSlider original={originalSrc!} processed={currentSrc!} position={sliderPosition} onPositionChange={setSliderPosition} />
                        ) : currentSrc ? (
                            <img src={currentSrc} alt={photo.name} className="max-w-full max-h-full object-contain shadow-2xl" />
                        ) : (
                            <div className="text-gray-500 animate-pulse text-sm">{t('detail.loading')}</div>
                        )}
                    </div>

                    {isMasterpiece && canShowComparison && (
                        <div className="absolute bottom-5 left-1/2 -translate-x-1/2 flex items-center gap-2.5 z-30 max-w-[92%]">
                            <button onClick={handleRevert}
                                className="flex items-center gap-1.5 px-4 py-2 bg-red-600/85 backdrop-blur-md border border-red-500/40 rounded-full text-xs text-white font-bold hover:bg-red-500 transition-all active:scale-95 whitespace-nowrap shrink-0">
                                <X size={14} /> {t('detail.revert')}
                            </button>
                            <button onMouseDown={startCompare} onMouseUp={endCompare} onMouseLeave={endCompare}
                                onTouchStart={startCompare} onTouchEnd={endCompare}
                                className="flex items-center gap-1.5 px-4 py-2 bg-black/70 backdrop-blur-md border border-white/20 rounded-full text-xs text-white font-bold hover:bg-black/90 transition-all select-none whitespace-nowrap shrink-0">
                                <ArrowLeftRight size={14} />
                                {isComparing ? t('detail.showingOriginal') : t('detail.holdToCompare')}
                            </button>
                        </div>
                    )}
                </div>

                {/* Right Inspector & Three-Tier Retouch Panel */}
                <div className="w-full md:w-[410px] bg-[#0F0F11] flex flex-col border-l border-white/10">
                    <div className="p-4 border-b border-white/[0.07] bg-[#141417] flex justify-between items-center">
                        <div className="overflow-hidden mr-3">
                            <h2 className="text-sm font-bold text-white truncate">{photo.name}</h2>
                            <p className="text-[11px] text-gray-500 font-mono">
                                {photo.status === 'scored' ? t('detail.analyzed') : t('detail.processing')}
                                {photo.faceCount ? ` · ${photo.faceCount} ${isZh ? '张人脸' : 'face(s)'}` : ''}
                            </p>
                        </div>
                        <div className="flex items-center gap-1.5">
                            <button onClick={handleRescore}
                                disabled={photo.status === 'queued' || photo.status === 'analyzing'}
                                title={t('detail.rescoreTip')}
                                className="p-2 hover:bg-white/10 rounded-lg text-gray-400 hover:text-white transition-colors disabled:opacity-40">
                                <RefreshCw size={15} className={cn((photo.status === 'queued' || photo.status === 'analyzing') && "animate-spin")} />
                            </button>
                            <button onClick={onClose} className="p-2 hover:bg-white/10 rounded-lg text-gray-400 hover:text-white transition-colors">
                                <X size={17} />
                            </button>
                        </div>
                    </div>

                    <div className="flex-1 overflow-y-auto p-5 space-y-5 custom-scrollbar">
                        {/* Score + v2 Sub-Metrics */}
                        <div className="p-5 rounded-2xl bg-[#161619] border border-white/[0.07] space-y-4">
                            <div className="flex items-center justify-between flex-wrap gap-3">
                                <div>
                                    <span className={cn(
                                        "text-5xl font-black tracking-tight bg-clip-text text-transparent bg-gradient-to-br",
                                        isMasterpiece && !isComparing ? "from-yellow-300 to-amber-500"
                                            : (displayScore || 0) >= 80 ? "from-emerald-400 to-teal-500"
                                                : (displayScore || 0) >= 60 ? "from-blue-400 to-indigo-500"
                                                    : "from-orange-400 to-red-500"
                                    )}>
                                        {displayScore ? displayScore.toFixed(1) : 'N/A'}
                                    </span>
                                    <div className="mt-1 flex items-center gap-1 text-[11px] font-semibold text-gray-400 whitespace-nowrap">
                                        {isMasterpiece ? <Crown size={12} className="text-amber-400" /> : <Sparkles size={12} className="text-blue-400" />}
                                        {isMasterpiece
                                            ? (isComparing ? t('detail.originalScore') : t('detail.masterpieceScore'))
                                            : t('detail.aiScore')}
                                    </div>
                                </div>

                                {/* Sub-metric mini bars */}
                                <div className="grid grid-cols-3 gap-1.5 text-center shrink-0">
                                    <MetricPill label={isZh ? '技术' : 'Tech'} value={photo.techScore} />
                                    <MetricPill label={isZh ? '美学' : 'Aes'} value={photo.aesScore} />
                                    <MetricPill label={isZh ? '人脸' : 'Face'} value={photo.faceScore ?? undefined} />
                                </div>
                            </div>

                            {/* Face & Defect Chips */}
                            {(flags.length > 0 || Boolean(photo.smileScore && photo.smileScore >= 0.4)) && (
                                <div className="flex flex-wrap gap-1.5 pt-2 border-t border-white/5">
                                    {flags.map(fl => (
                                        <span key={fl} className="flex items-center gap-1 px-2 py-0.5 rounded-md bg-red-500/15 text-red-300 border border-red-500/30 text-[10px] font-semibold">
                                            <EyeOff size={10} /> {fl}
                                        </span>
                                    ))}
                                    {photo.smileScore && photo.smileScore >= 0.4 ? (
                                        <span className="flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 text-[10px] font-semibold">
                                            <Smile size={10} /> {isZh ? `微笑 ${Math.round(photo.smileScore * 100)}%` : `Smile ${Math.round(photo.smileScore * 100)}%`}
                                        </span>
                                    ) : null}
                                </div>
                            )}
                        </div>

                        {/* Three-Tier Retouch Selector */}
                        <div className="space-y-3">
                            <h3 className="text-xs font-bold text-gray-400 uppercase tracking-wider">
                                {isZh ? '人景分离三层美图' : 'Three-Tier Retouch'}
                            </h3>

                            <div className="grid grid-cols-2 gap-2">
                                {tiers.map((tr) => {
                                    const active = mode === tr.id;
                                    return (
                                        <button
                                            key={tr.id}
                                            onClick={() => setMode(tr.id)}
                                            className={cn(
                                                "text-left p-2.5 rounded-xl border transition-all",
                                                active
                                                    ? "bg-white/[0.08] border-blue-500/60 ring-1 ring-blue-500/30 text-white"
                                                    : "bg-[#151518] border-white/[0.06] text-gray-400 hover:border-white/15 hover:text-gray-200"
                                            )}
                                        >
                                            <div className="flex items-center gap-1.5 text-xs font-bold">
                                                <span className={active ? "text-blue-400" : "text-gray-500"}>{tr.icon}</span>
                                                <span className="truncate">{tr.label}</span>
                                            </div>
                                            <p className="text-[10px] text-gray-500 mt-1 truncate">{tr.sub}</p>
                                        </button>
                                    );
                                })}
                            </div>

                            {needsInstruction && (
                                <input
                                    type="text"
                                    value={instruction}
                                    onChange={(e) => setInstruction(e.target.value)}
                                    placeholder={
                                        mode === 'tier2'
                                            ? (isZh ? '光影提示词（如：温暖日落逆光、影棚柔光箱）' : 'Lighting prompt (e.g. warm golden hour rim light)')
                                            : (isZh ? '背景指令（留空则自动去杂物并柔和虚化背景）' : 'Background edit instruction (optional)')
                                    }
                                    className="w-full bg-[#151518] border border-white/10 focus:border-blue-500/60 rounded-xl px-3 py-2 text-xs text-white placeholder-gray-500 outline-none"
                                />
                            )}

                            {/* Collapsible Tier 0 Fine-Tuning Sliders */}
                            {(mode === 'tier0' || mode === 'tier1-combo') && (
                                <div className="bg-[#151518] border border-white/[0.06] rounded-xl overflow-hidden">
                                    <button
                                        type="button"
                                        onClick={() => setShowTier0Sliders(v => !v)}
                                        className="w-full px-3 py-2 flex items-center justify-between text-[11px] font-medium text-gray-400 hover:text-white transition-colors"
                                    >
                                        <span className="flex items-center gap-1.5">
                                            <SlidersHorizontal size={12} className="text-emerald-400" />
                                            {isZh ? '精修强度微调（磨皮 / 毛孔 / 去瑕）' : 'Fine-tune Sliders (Skin / Pores / D&B)'}
                                        </span>
                                        <span className="text-[10px] font-mono text-gray-500">{showTier0Sliders ? '▲' : '▼'}</span>
                                    </button>
                                    {showTier0Sliders && (
                                        <div className="px-3 pb-3 pt-1 space-y-2 border-t border-white/5">
                                            {([
                                                ['smoothness', isZh ? '低频柔肤' : 'Smoothness', 0, 1],
                                                ['blemish_removal', isZh ? '局部去瑕 (D&B)' : 'Blemish D&B', 0, 1],
                                                ['texture_preserve', isZh ? '毛孔质感保留' : 'Pore Texture', 0.5, 1],
                                                ['even_tone', isZh ? '匀肤色去红' : 'Even Tone', 0, 1],
                                                ['eye_brighten', isZh ? '眼神微提亮' : 'Eye Clarity', 0, 1],
                                            ] as [keyof Required<Tier0RetouchOptions>, string, number, number][]).map(([key, label, min, max]) => (
                                                <div key={key} className="flex items-center gap-2 text-[11px]">
                                                    <span className="w-24 text-gray-400 truncate">{label}</span>
                                                    <input
                                                        type="range"
                                                        min={min}
                                                        max={max}
                                                        step={0.05}
                                                        value={tier0Opts[key]}
                                                        onChange={(e) => setTier0Opts(prev => ({ ...prev, [key]: Number(e.target.value) }))}
                                                        className="flex-1 accent-emerald-500 h-1 bg-white/10 rounded cursor-pointer"
                                                    />
                                                    <span className="w-8 text-right font-mono text-gray-300">
                                                        {Math.round(tier0Opts[key] * 100)}%
                                                    </span>
                                                </div>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            )}

                            <div className="flex gap-2">
                                <button
                                    onClick={() => startOptimization(photo, mode, {
                                        instruction: instruction.trim() || undefined,
                                        tier0Options: tier0Opts,
                                    })}
                                    disabled={isOptimizing}
                                    className={cn(
                                        "flex-1 flex items-center justify-center gap-2 py-2.5 rounded-xl text-xs font-bold transition-all",
                                        isOptimizing
                                            ? "bg-gray-800 text-gray-500 cursor-not-allowed"
                                            : "bg-blue-600 hover:bg-blue-500 text-white shadow-lg shadow-blue-600/20 active:scale-[0.99]"
                                    )}
                                >
                                    {isOptimizing ? (
                                        <><Loader2 size={14} className="animate-spin" /> {t('detail.processing')}</>
                                    ) : (
                                        <><Sparkles size={14} /> {t('detail.enhance')}</>
                                    )}
                                </button>

                                <button
                                    onClick={() => startOptimization(photo, 'upscale-4k')}
                                    disabled={isOptimizing}
                                    title={isZh ? '使用 Nano Banana 3 保构图无损放大至 4K' : 'Composition-preserving 4K upscale via Nano Banana 3'}
                                    className="px-3 py-2.5 rounded-xl text-xs font-bold bg-white/[0.06] hover:bg-white/12 text-gray-200 border border-white/10 flex items-center gap-1 transition-all active:scale-95 disabled:opacity-40 whitespace-nowrap"
                                >
                                    <Maximize2 size={13} className="text-purple-400" /> 4K
                                </button>
                            </div>
                        </div>

                        {/* Evaluation / Retouch Report */}
                        <div>
                            <h3 className="text-xs font-bold text-gray-400 uppercase tracking-wider mb-2">
                                {isMasterpiece ? t('detail.masterpieceAnalysis') : t('detail.aiEvaluation')}
                            </h3>
                            <div className="bg-[#161619] rounded-xl p-4 border border-white/[0.06] text-xs leading-relaxed text-gray-300">
                                <p>{photo.reason || t('detail.analysisPending')}</p>
                            </div>
                        </div>
                    </div>

                    <div className="px-4 py-3 border-t border-white/[0.06] bg-[#141417] flex justify-between items-center text-[10px] text-gray-500 font-mono">
                        <span>ID: {photo.id.slice(0, 10)}</span>
                        <span>{photo.size ? `${(photo.size / 1024 / 1024).toFixed(2)} MB` : 'RAW / Local'}</span>
                    </div>
                </div>
            </div>
        </div>
    );
}

function MetricPill({ label, value }: { label: string; value?: number }) {
    return (
        <div className="px-2 py-1.5 rounded-lg bg-black/40 border border-white/5 min-w-[46px]">
            <div className="text-[10px] text-gray-500">{label}</div>
            <div className="text-xs font-mono font-bold text-gray-200 mt-0.5">
                {value !== undefined ? value.toFixed(0) : '—'}
            </div>
        </div>
    );
}

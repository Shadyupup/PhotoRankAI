import { useEffect, useRef, useState } from 'react';
import { db } from '@/lib/db';
import {
    Sparkles,
    Send,
    ChevronDown,
    ChevronUp,
    Check,
    RotateCcw,
    Loader2,
    AlertTriangle,
    Layers,
    Wand2,
    FileCode2,
    Smile,
    SlidersHorizontal,
    Brain,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { useTranslation } from '@/i18n';
import type { ChatMessage } from '@/lib/photo-agent';
import type { BurstGroupInfo, CullPlanResult } from '@/lib/local-scorer';
import type { PhotoMetadata } from '@/lib/db';
import { LOCAL_SCORER_URL } from '@/lib/local-scorer';

interface FloatingChatBarProps {
    messages: ChatMessage[];
    isThinking: boolean;
    selectedCount: number;
    totalPhotos: number;
    photosById: Map<string, PhotoMetadata>;
    onSendPrompt: (text: string) => void;
    onApplyCullPlan: (messageId: string, plan: CullPlanResult) => void;
    onAdjustCullCount: (messageId: string, newCount: number, originalPlan: CullPlanResult) => void;
    onPickBurstWinner: (group: BurstGroupInfo, winnerId: string) => void;
    onConfirmRetouch: (
        messageId: string,
        targetIds: string[],
        tier: 'tier0' | 'tier1' | 'tier1-combo' | 'tier2' | 'upscale-4k',
        instruction?: string
    ) => void;
    onUndo: () => void;
    onViewPhoto: (id: string) => void;
}

const FLAG_NAMES_ZH: Record<string, string> = {
    eyes_closed: '闭眼',
    eye_out_of_focus: '眼部虚焦',
    blurry: '画面模糊',
    utility_image: '截图/非摄影',
    underexposed: '欠曝',
    overexposed: '过曝',
    burst_duplicate: '连拍重复',
    quota_cut: '配额截断',
    no_face: '无人像',
    not_smiling: '非微笑',
    below_min_score: '低于阈值',
};

const FLAG_NAMES_EN: Record<string, string> = {
    eyes_closed: 'Blink',
    eye_out_of_focus: 'Soft Eye',
    blurry: 'Blurry',
    utility_image: 'Utility',
    underexposed: 'Underexp',
    overexposed: 'Overexp',
    burst_duplicate: 'Burst Dup',
    quota_cut: 'Quota Cut',
    no_face: 'No Face',
    not_smiling: 'No Smile',
    below_min_score: 'Low Score',
};

function BurstThumb({ photo, mid, objPos }: { photo?: PhotoMetadata; mid: string; objPos: string }) {
    const [src, setSrc] = useState<string | null>(null);

    useEffect(() => {
        let revoke: string | null = null;
        let cancelled = false;
        if (photo?.filePath) {
            setSrc(`${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(photo.filePath)}`);
            return;
        }
        (async () => {
            const record = await db.photos.get(photo?.id || mid);
            if (cancelled || !record) return;
            const blob = record.previewBlob
                ? new Blob([record.previewBlob], { type: 'image/jpeg' })
                : (record.file instanceof Blob ? record.file : undefined);
            if (blob) {
                const url = URL.createObjectURL(blob);
                revoke = url;
                setSrc(url);
            }
        })();
        return () => {
            cancelled = true;
            if (revoke) URL.revokeObjectURL(revoke);
        };
    }, [photo?.id, photo?.filePath, mid]);

    if (!src) {
        return (
            <div className="w-full h-full flex items-center justify-center text-[10px] text-gray-500">
                {photo?.name?.slice(0, 10) || mid.slice(0, 6)}
            </div>
        );
    }
    return (
        <img
            src={src}
            alt={photo?.name || mid}
            style={{ objectPosition: objPos }}
            className="w-full h-full object-cover"
        />
    );
}

export function FloatingChatBar({
    messages,
    isThinking,
    selectedCount,
    totalPhotos,
    photosById,
    onSendPrompt,
    onApplyCullPlan,
    onAdjustCullCount,
    onPickBurstWinner,
    onConfirmRetouch,
    onUndo,
    onViewPhoto,
}: FloatingChatBarProps) {
    const { t, locale } = useTranslation();
    const [input, setInput] = useState('');
    const [expanded, setExpanded] = useState(false);
    const inputRef = useRef<HTMLInputElement>(null);
    const scrollRef = useRef<HTMLDivElement>(null);

    const isZh = locale === 'zh';
    const flagLabels = isZh ? FLAG_NAMES_ZH : FLAG_NAMES_EN;

    // Auto-expand when new messages arrive
    useEffect(() => {
        if (messages.length > 0) {
            setExpanded(true);
            setTimeout(() => {
                scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' });
            }, 50);
        }
    }, [messages.length, isThinking]);

    // Cmd/Ctrl+K focuses floating chat bar
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
                e.preventDefault();
                inputRef.current?.focus();
            }
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, []);

    const handleSubmit = (e: React.FormEvent) => {
        e.preventDefault();
        if (!input.trim() || isThinking) return;
        onSendPrompt(input.trim());
        setInput('');
    };

    const quickPrompts = isZh
        ? [
            { icon: <SlidersHorizontal size={11} />, label: '选前 30%（去闭眼连拍）', prompt: '选出前 30%，去掉闭眼、虚焦和重复连拍' },
            { icon: <Smile size={11} />, label: '微笑人像', prompt: '挑出所有微笑且没闭眼的人像' },
            { icon: <Wand2 size={11} />, label: '人像保毛孔精修', prompt: '给选中照片做 Tier 0 保毛孔自然磨皮精修' },
            { icon: <Brain size={11} />, label: '学习我的审美', prompt: '学习我的审美偏好并重排' },
            { icon: <FileCode2 size={11} />, label: '导出 XMP', prompt: '导出 Lightroom XMP' },
        ]
        : [
            { icon: <SlidersHorizontal size={11} />, label: 'Top 30% (no blinks)', prompt: 'Pick top 30%, remove blinks and burst duplicates' },
            { icon: <Smile size={11} />, label: 'Smiling portraits', prompt: 'Pick all smiling portraits without closed eyes' },
            { icon: <Wand2 size={11} />, label: 'Tier 0 Portrait', prompt: 'Retouch selected portraits with Tier 0 natural skin texture' },
            { icon: <Brain size={11} />, label: 'Learn My Taste', prompt: 'Train my personal aesthetic preference and rerank' },
            { icon: <FileCode2 size={11} />, label: 'Export XMP', prompt: 'Export XMP for Lightroom' },
        ];

    return (
        <div className="pointer-events-none fixed inset-x-0 bottom-5 z-40 flex flex-col items-center px-4">
            <div className="pointer-events-auto w-full max-w-2xl flex flex-col gap-2">
                {/* Expanded Conversation Drawer */}
                {expanded && messages.length > 0 && (
                    <div className="bg-[#121214]/95 backdrop-blur-xl border border-white/10 rounded-2xl shadow-2xl overflow-hidden flex flex-col max-h-[46vh]">
                        <div className="flex items-center justify-between px-4 py-2 border-b border-white/5 bg-white/[0.02]">
                            <div className="flex items-center gap-2 text-xs font-semibold text-gray-300">
                                <Sparkles size={13} className="text-blue-400" />
                                <span>PhotoRank Agent · Gemini 4 Neon</span>
                            </div>
                            <button
                                onClick={() => setExpanded(false)}
                                className="p-1 text-gray-500 hover:text-white rounded-md hover:bg-white/10 transition-colors"
                                title="Minimize"
                            >
                                <ChevronDown size={14} />
                            </button>
                        </div>

                        <div ref={scrollRef} className="overflow-y-auto p-3.5 space-y-3 custom-scrollbar">
                            {messages.map((msg) => (
                                <div key={msg.id} className={cn("flex flex-col gap-2", msg.role === 'user' ? "items-end" : "items-start")}>
                                    <div
                                        className={cn(
                                            "px-3.5 py-2 rounded-2xl text-xs leading-relaxed max-w-[88%]",
                                            msg.role === 'user'
                                                ? "bg-blue-600/90 text-white rounded-br-sm"
                                                : "bg-white/[0.06] text-gray-200 border border-white/5 rounded-bl-sm"
                                        )}
                                    >
                                        {msg.text}
                                    </div>

                                    {/* Card Type 1: Cull Plan Summary + Quota Slider */}
                                    {msg.card?.type === 'cull_plan' && (
                                        <div className="w-full bg-[#18181B] border border-white/10 rounded-xl p-3.5 space-y-3">
                                            <div className="flex items-center justify-between">
                                                <div className="flex items-center gap-2">
                                                    <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                                                        {isZh ? `入选 ${msg.card.plan.picked_count} 张` : `Keep ${msg.card.plan.picked_count}`}
                                                    </span>
                                                    <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-red-500/10 text-red-400 border border-red-500/20">
                                                        {isZh ? `淘汰 ${msg.card.plan.rejected_count} 张` : `Reject ${msg.card.plan.rejected_count}`}
                                                    </span>
                                                </div>
                                                <button
                                                    onClick={() => onApplyCullPlan(msg.id, msg.card!.type === 'cull_plan' ? msg.card!.plan : msg.card as never)}
                                                    disabled={msg.card.applied}
                                                    className={cn(
                                                        "flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-bold transition-all",
                                                        msg.card.applied
                                                            ? "bg-emerald-600/20 text-emerald-400 border border-emerald-500/30 cursor-default"
                                                            : "bg-blue-600 hover:bg-blue-500 text-white active:scale-95"
                                                    )}
                                                >
                                                    <Check size={12} />
                                                    {msg.card.applied ? t('chat.applied') : t('chat.applyPlan')}
                                                </button>
                                            </div>

                                            {/* Rejection Reason Chips */}
                                            {Object.keys(msg.card.plan.rejection_breakdown).length > 0 && (
                                                <div className="flex flex-wrap gap-1.5">
                                                    {Object.entries(msg.card.plan.rejection_breakdown).map(([reason, count]) => (
                                                        <span
                                                            key={reason}
                                                            className="px-2 py-0.5 rounded-md text-[10px] font-medium bg-white/5 text-gray-400 border border-white/5"
                                                        >
                                                            {flagLabels[reason] || reason}: {count}
                                                        </span>
                                                    ))}
                                                </div>
                                            )}

                                            {/* Interactive Quota Slider */}
                                            {msg.card.plan.total_input > 2 && !msg.card.applied && (
                                                <div className="flex items-center gap-3 pt-1">
                                                    <span className="text-[10px] text-gray-400 whitespace-nowrap">
                                                        {isZh ? '微调入选数' : 'Target Quota'}
                                                    </span>
                                                    <input
                                                        type="range"
                                                        min={1}
                                                        max={msg.card.plan.total_input}
                                                        value={msg.card.plan.picked_count}
                                                        onChange={(e) => {
                                                            if (msg.card?.type === 'cull_plan') {
                                                                onAdjustCullCount(msg.id, Number(e.target.value), msg.card.plan);
                                                            }
                                                        }}
                                                        className="flex-1 accent-blue-500 h-1 bg-white/10 rounded-lg cursor-pointer"
                                                    />
                                                    <span className="text-[11px] font-mono text-white w-8 text-right">
                                                        {msg.card.plan.picked_count}
                                                    </span>
                                                </div>
                                            )}
                                        </div>
                                    )}

                                    {/* Card Type 2: Burst Micro-Expression Comparison */}
                                    {msg.card?.type === 'burst_review' && msg.card.groups.length > 0 && (
                                        <div className="w-full bg-[#18181B] border border-amber-500/20 rounded-xl p-3 space-y-2.5">
                                            <div className="flex items-center gap-1.5 text-[11px] font-semibold text-amber-400">
                                                <Layers size={12} />
                                                <span>
                                                    {isZh
                                                        ? `${msg.card.groups.length} 组连拍分数接近，可点选微表情更佳的一张`
                                                        : `${msg.card.groups.length} close-tie burst groups to compare`}
                                                </span>
                                            </div>
                                            {msg.card.groups.slice(0, 3).map((grp) => (
                                                <div key={grp.group_id} className="grid grid-cols-3 gap-2">
                                                    {grp.member_ids.slice(0, 3).map((mid) => {
                                                        const p = photosById.get(mid);
                                                        const isBest = mid === grp.best_id;
                                                        const face = p?.faceBoxes?.[0];
                                                        const objPos = face
                                                            ? `${Math.round((face.x + face.w / 2) * 100)}% ${Math.round((face.y + face.h / 2) * 100)}%`
                                                            : 'center';

                                                        return (
                                                            <div
                                                                key={mid}
                                                                className={cn(
                                                                    "relative rounded-lg overflow-hidden border cursor-pointer group",
                                                                    isBest ? "border-emerald-500 ring-1 ring-emerald-500/40" : "border-white/10 hover:border-blue-400"
                                                                )}
                                                                onClick={() => onPickBurstWinner(grp, mid)}
                                                                onDoubleClick={() => onViewPhoto(mid)}
                                                            >
                                                                <div className="aspect-square bg-black/60">
                                                                    <BurstThumb photo={p} mid={mid} objPos={objPos} />
                                                                </div>
                                                                <div className="absolute top-1 right-1 px-1.5 py-0.5 rounded bg-black/75 text-[10px] font-mono text-white">
                                                                    {(grp.scores[mid] ?? 0).toFixed(0)}
                                                                </div>
                                                                {isBest && (
                                                                    <div className="absolute bottom-1 left-1 px-1.5 py-0.5 rounded bg-emerald-600/90 text-[9px] font-bold text-white">
                                                                        BEST
                                                                    </div>
                                                                )}
                                                            </div>
                                                        );
                                                    })}
                                                </div>
                                            ))}
                                        </div>
                                    )}

                                    {/* Card Type 3: Cloud / ComfyUI Retouch Confirmation */}
                                    {msg.card?.type === 'confirm_retouch' && (
                                        <div className="w-full bg-[#18181B] border border-purple-500/30 rounded-xl p-3.5 space-y-2.5">
                                            <div className="flex items-center justify-between">
                                                <div className="flex items-center gap-2 text-xs font-semibold text-purple-300">
                                                    <AlertTriangle size={13} className="text-amber-400" />
                                                    <span>
                                                        {isZh
                                                            ? `将对 ${msg.card.targetIds.length} 张照片执行 ${msg.card.tier.toUpperCase()} 精修`
                                                            : `Run ${msg.card.tier.toUpperCase()} retouch on ${msg.card.targetIds.length} photo(s)`}
                                                    </span>
                                                </div>
                                                <span className="text-[10px] text-gray-400">{msg.card.estimatedCost}</span>
                                            </div>
                                            {msg.card.instruction && (
                                                <p className="text-[11px] text-gray-400 italic">“{msg.card.instruction}”</p>
                                            )}
                                            <div className="flex justify-end gap-2">
                                                <button
                                                    disabled={msg.card.executed}
                                                    onClick={() => {
                                                        if (msg.card?.type === 'confirm_retouch') {
                                                            onConfirmRetouch(msg.id, msg.card.targetIds, msg.card.tier, msg.card.instruction);
                                                        }
                                                    }}
                                                    className={cn(
                                                        "px-3 py-1 rounded-lg text-xs font-bold transition-all",
                                                        msg.card.executed
                                                            ? "bg-emerald-600/20 text-emerald-400 cursor-default"
                                                            : "bg-purple-600 hover:bg-purple-500 text-white active:scale-95"
                                                    )}
                                                >
                                                    {msg.card.executed ? t('chat.applied') : t('chat.confirmRun')}
                                                </button>
                                            </div>
                                        </div>
                                    )}

                                    {/* Card Type 4: Undo Banner */}
                                    {msg.card?.type === 'undo_banner' && (
                                        <div className="flex items-center gap-2.5 bg-white/[0.04] border border-white/10 rounded-xl px-3 py-1.5 text-[11px] text-gray-300">
                                            <span>{msg.card.summary}</span>
                                            <button
                                                onClick={onUndo}
                                                className="flex items-center gap-1 text-blue-400 hover:text-blue-300 font-semibold"
                                            >
                                                <RotateCcw size={11} /> {t('chat.undo')}
                                            </button>
                                        </div>
                                    )}
                                </div>
                            ))}

                            {isThinking && (
                                <div className="flex items-center gap-2 text-xs text-blue-400 pl-1">
                                    <Loader2 size={13} className="animate-spin" />
                                    <span>{isZh ? '正在规划并调用本地视觉引擎...' : 'Planning & running local vision engine...'}</span>
                                </div>
                            )}
                        </div>
                    </div>
                )}

                {/* Quick Intent Chips (only when collapsed & photos exist) */}
                {!expanded && totalPhotos > 0 && (
                    <div className="flex items-center justify-center gap-1.5 flex-wrap">
                        {quickPrompts.map((qp) => (
                            <button
                                key={qp.label}
                                onClick={() => onSendPrompt(qp.prompt)}
                                disabled={isThinking}
                                className="flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-medium bg-[#141416]/85 hover:bg-[#1E1E24] text-gray-300 hover:text-white border border-white/10 backdrop-blur-md transition-all shadow-md"
                            >
                                <span className="text-blue-400">{qp.icon}</span>
                                {qp.label}
                            </button>
                        ))}
                    </div>
                )}

                {/* Main Floating Command Input */}
                <form
                    onSubmit={handleSubmit}
                    className="flex items-center gap-2 bg-[#141416]/95 backdrop-blur-xl border border-white/15 focus-within:border-blue-500/60 focus-within:ring-2 focus-within:ring-blue-500/20 rounded-2xl px-3.5 py-2.5 shadow-[0_12px_40px_rgba(0,0,0,0.65)] transition-all"
                >
                    <Sparkles size={16} className="text-blue-400 shrink-0" />

                    {selectedCount > 0 && (
                        <span className="px-2 py-0.5 rounded-md text-[11px] font-semibold bg-blue-500/20 text-blue-300 border border-blue-500/30 shrink-0">
                            {isZh ? `已选 ${selectedCount} 张` : `${selectedCount} sel`}
                        </span>
                    )}

                    <input
                        ref={inputRef}
                        type="text"
                        value={input}
                        onChange={(e) => setInput(e.target.value)}
                        placeholder={t('chat.placeholder')}
                        disabled={isThinking}
                        className="flex-1 bg-transparent text-sm text-white placeholder-gray-500 outline-none"
                    />

                    {messages.length > 0 && (
                        <button
                            type="button"
                            onClick={() => setExpanded((v) => !v)}
                            className="p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-white/10 transition-colors"
                            title={expanded ? 'Collapse' : 'Expand history'}
                        >
                            {expanded ? <ChevronDown size={15} /> : <ChevronUp size={15} />}
                        </button>
                    )}

                    <button
                        type="submit"
                        disabled={!input.trim() || isThinking}
                        className="flex items-center gap-1 px-3 py-1.5 rounded-xl text-xs font-bold bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:hover:bg-blue-600 text-white transition-all active:scale-95 shrink-0"
                    >
                        {isThinking ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}
                        <span className="hidden sm:inline">{t('chat.send')}</span>
                    </button>
                </form>
            </div>
        </div>
    );
}

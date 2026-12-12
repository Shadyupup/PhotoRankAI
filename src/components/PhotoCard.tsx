import { useEffect, useState, memo } from 'react';
import { PhotoMetadata, db } from '@/lib/db';
import { cn } from '@/lib/utils';
import { Check, X, EyeOff, AlertTriangle, Sparkles, Star, Flag } from 'lucide-react';
import { motion } from 'framer-motion';
import { ScoreBadge } from './ScoreBadge';
import { LOCAL_SCORER_URL } from '@/lib/local-scorer';
import { useTranslation } from '@/i18n';

interface PhotoCardProps {
    photo: PhotoMetadata;
    style?: React.CSSProperties;
    className?: string;
    selected?: boolean;
    onToggleSelect?: (id: string) => void;
    onView?: (photo: PhotoMetadata) => void;
    onReject?: (id: string) => void;
}

export const PhotoCard = memo(({ photo, style, className, selected, onToggleSelect, onView, onReject }: PhotoCardProps) => {
    const [src, setSrc] = useState<string | null>(null);
    const [loadFailed, setLoadFailed] = useState<boolean>(false);
    const { t, locale } = useTranslation();
    const isZh = locale === 'zh';

    useEffect(() => {
        let revoke: string | null = null;
        let cancelled = false;

        (async () => {
            const record = await db.photos.get(photo.id);
            if (cancelled || !record) return;

            const absolutePath = record.filePath || (record.file as { path?: string } | undefined)?.path;
            const isRaw = /\.(cr2|cr3|nef|arw|dng|raf|orf|rw2)$/i.test(record.name);

            if (isRaw && absolutePath && !record.previewBlob) {
                setSrc(`${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(absolutePath)}`);
                setLoadFailed(false);
                return;
            }

            let blob: Blob | undefined;
            if (record.previewBlob) {
                blob = new Blob([record.previewBlob], { type: 'image/jpeg' });
            } else if (record.analysisBlob) {
                blob = new Blob([record.analysisBlob], { type: 'image/jpeg' });
            }

            if (!blob) {
                try {
                    if (record.handle) {
                        blob = await record.handle.getFile();
                    }
                } catch { /* permission lost */ }
            }

            if (cancelled) return;

            if (!blob) {
                if (absolutePath) {
                    setSrc(`${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(absolutePath)}`);
                    setLoadFailed(false);
                    return;
                }
                setLoadFailed(true);
                return;
            }

            const url = URL.createObjectURL(blob);
            revoke = url;
            setSrc(url);
            setLoadFailed(false);
        })();

        return () => {
            cancelled = true;
            if (revoke) URL.revokeObjectURL(revoke);
        };
    }, [photo.id, photo.status, photo.enhancedFilePath]);

    const flags = photo.flags || [];
    const hasBlink = flags.includes('eyes_closed');
    const hasBlur = flags.includes('eye_out_of_focus') || flags.includes('blurry');
    const isPicked = photo.pickStatus === 'picked';
    const isRetouched = Boolean(photo.enhancedFilePath || photo.retouchTier);

    return (
        <motion.div
            layout
            initial={{ opacity: 0, scale: 0.92 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.85 }}
            transition={{ type: "spring", stiffness: 320, damping: 28, layout: { duration: 0.3 } }}
            style={style}
            className={cn("relative group", className)}
        >
            <div
                className={cn(
                    "relative w-full aspect-square rounded-xl overflow-hidden bg-[#161618] border shadow-sm transition-all duration-200 cursor-pointer",
                    selected
                        ? "border-blue-500 ring-2 ring-blue-500/30"
                        : isPicked
                            ? "border-emerald-500/60"
                            : "border-white/[0.08] group-hover:border-white/25"
                )}
                onClick={(e) => {
                    if (loadFailed) {
                        e.stopPropagation();
                        window.dispatchEvent(new CustomEvent('request-fs-permission'));
                        return;
                    }
                    onView?.(photo);
                }}
            >
                {src ? (
                    <img
                        src={src}
                        alt={photo.name}
                        className="w-full h-full object-cover transition-transform duration-500 group-hover:scale-105"
                        loading="lazy"
                    />
                ) : loadFailed ? (
                    <div
                        className="w-full h-full flex flex-col items-center justify-center text-gray-400 bg-[#1B1B1E] hover:bg-[#25252A] transition-colors"
                        onClick={(e) => {
                            e.stopPropagation();
                            window.dispatchEvent(new CustomEvent('request-fs-permission'));
                        }}
                    >
                        <X className="w-7 h-7 mb-2 opacity-50 text-red-400" />
                        <span className="text-xs font-medium text-center px-4">
                            {t('card.fileMissing')}<br />
                            <span className="text-blue-400 underline mt-1 block">{t('card.clickToRelink')}</span>
                        </span>
                    </div>
                ) : (
                    <div className="w-full h-full flex items-center justify-center text-gray-700">
                        <div className="w-7 h-7 rounded-full border-2 border-current border-t-transparent animate-spin" />
                    </div>
                )}

                <div className="absolute inset-0 bg-gradient-to-t from-black/75 via-transparent to-black/20 opacity-70 pointer-events-none" />

                {/* Selection Checkbox */}
                <div
                    className={cn(
                        "absolute top-2.5 left-2.5 z-10 transition-all duration-200",
                        selected ? "opacity-100 scale-100" : "opacity-0 scale-90 group-hover:opacity-100 group-hover:scale-100"
                    )}
                    onClick={(e) => {
                        e.stopPropagation();
                        onToggleSelect?.(photo.id);
                    }}
                >
                    <div className={cn(
                        "w-6 h-6 rounded-md border flex items-center justify-center shadow-lg",
                        selected ? "bg-blue-500 border-blue-500 text-white" : "bg-black/50 border-white/30 hover:bg-black/70 backdrop-blur-md"
                    )}>
                        {selected && <Check size={14} />}
                    </div>
                </div>

                {/* Top-Right: Score Badge */}
                <div className="absolute top-2.5 right-2.5 z-10">
                    <ScoreBadge score={photo.score} status={photo.status} />
                </div>

                {/* Bottom-Left: v2 Micro Status Badges (Picked / Stars / Retouched / Defect Warnings) */}
                <div className="absolute bottom-2.5 left-2.5 z-10 flex items-center gap-1 flex-wrap max-w-[78%] group-hover:opacity-0 transition-opacity">
                    {isPicked && (
                        <span className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-emerald-500/85 text-white text-[10px] font-bold backdrop-blur-sm">
                            <Flag size={9} /> {isZh ? '入选' : 'PICK'}
                        </span>
                    )}
                    {isRetouched && (
                        <span className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-purple-500/85 text-white text-[10px] font-bold backdrop-blur-sm">
                            <Sparkles size={9} /> {photo.retouchTier === 'tier0' ? 'T0' : photo.retouchTier === 'tier2' ? 'IC' : 'AI'}
                        </span>
                    )}
                    {photo.rating && photo.rating > 0 ? (
                        <span className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-black/70 text-amber-400 text-[10px] font-bold">
                            <Star size={9} className="fill-amber-400" /> {photo.rating}
                        </span>
                    ) : null}
                    {hasBlink && (
                        <span className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-red-600/85 text-white text-[10px] font-bold">
                            <EyeOff size={9} /> {isZh ? '闭眼' : 'Blink'}
                        </span>
                    )}
                    {!hasBlink && hasBlur && (
                        <span className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-600/85 text-white text-[10px] font-bold">
                            <AlertTriangle size={9} /> {isZh ? '虚焦' : 'Soft'}
                        </span>
                    )}
                </div>

                {/* Reject (Soft Delete) Button */}
                <div
                    className="absolute bottom-2.5 right-2.5 z-20 opacity-0 scale-90 group-hover:opacity-100 group-hover:scale-100 transition-all duration-200"
                    onClick={(e) => {
                        e.stopPropagation();
                        onReject?.(photo.id);
                    }}
                >
                    <div className="w-7 h-7 rounded-full bg-red-500/85 hover:bg-red-500 backdrop-blur-md border border-red-400/30 flex items-center justify-center shadow-lg cursor-pointer transition-colors">
                        <X size={14} className="text-white" />
                    </div>
                </div>

                {/* Reason on Hover */}
                {photo.reason && (
                    <div className="absolute inset-x-0 bottom-0 p-2.5 pr-11 translate-y-full group-hover:translate-y-0 transition-transform duration-200 ease-out bg-black/85 backdrop-blur-sm border-t border-white/10">
                        <p className="text-[11px] leading-snug text-gray-200 font-medium line-clamp-2">
                            {photo.reason}
                        </p>
                    </div>
                )}
            </div>
        </motion.div>
    );
}, (prevProps, nextProps) => {
    return (
        prevProps.photo.id === nextProps.photo.id &&
        prevProps.photo.status === nextProps.photo.status &&
        prevProps.photo.score === nextProps.photo.score &&
        prevProps.photo.rejected === nextProps.photo.rejected &&
        prevProps.photo.pickStatus === nextProps.photo.pickStatus &&
        prevProps.photo.rating === nextProps.photo.rating &&
        prevProps.photo.enhancedFilePath === nextProps.photo.enhancedFilePath &&
        prevProps.photo.flags?.length === nextProps.photo.flags?.length &&
        prevProps.selected === nextProps.selected &&
        prevProps.className === nextProps.className
    );
});

import { FolderOpen, Settings, ImagePlus, Pause, Play, RefreshCw, Download, FileCode2, RotateCcw } from 'lucide-react';
import { motion } from 'framer-motion';
import { useTranslation } from '@/i18n';

interface HeaderProps {
    onOpenFolder: () => void;
    onOpenFiles: () => void;
    onOpenAdmin?: () => void;
    onOpenSettings?: () => void;
    onRetry?: () => void;
    onRescoreAll?: () => void;
    total: number;
    processed: number;
    analyzed: number;
    pickedCount?: number;
    eyesClosedCount?: number;
    queueLength: number;
    analyzingCount: number;
    errorCount: number;
    supportsFileSystemAccess?: boolean;
    pausePreprocessing: boolean;
    onTogglePausePreprocessing: () => void;
    pauseAnalysis: boolean;
    onTogglePauseAnalysis: () => void;
    onExport?: () => void;
    onExportXmp?: () => void;
    onUndo?: () => void;
    canUndo?: boolean;
    isExporting?: boolean;
}

export function Header({
    onOpenFolder,
    onOpenFiles,
    onOpenSettings,
    onRetry,
    onRescoreAll,
    total,
    processed,
    analyzed,
    pickedCount = 0,
    eyesClosedCount = 0,
    queueLength,
    analyzingCount,
    errorCount,
    supportsFileSystemAccess = true,
    pauseAnalysis,
    onTogglePauseAnalysis,
    onExport,
    onExportXmp,
    onUndo,
    canUndo = false,
    isExporting,
}: HeaderProps) {
    const processingProgress = total > 0 ? (processed / total) * 100 : 0;
    const analysisProgress = total > 0 ? (analyzed / total) * 100 : 0;
    const isAllComplete = total > 0 && processingProgress >= 100 && analysisProgress >= 100;
    const { t, locale } = useTranslation();
    const isZh = locale === 'zh';

    const isElectron = typeof window !== 'undefined' && Boolean(window.electronAPI?.isElectron);

    return (
        <header
            className={`h-14 ${isElectron ? 'pl-20' : 'pl-5'} pr-5 border-b border-white/[0.06] bg-[#0B0B0D] flex items-center justify-between gap-3 z-30 relative overflow-x-auto`}
            style={{ WebkitAppRegion: 'drag' } as React.CSSProperties}
        >
            {/* Left: Minimal Brand */}
            <div className="flex items-center gap-2.5 whitespace-nowrap shrink-0">
                <div className="w-7 h-7 rounded-lg bg-gradient-to-br from-blue-500 to-purple-600 flex items-center justify-center text-xs font-black text-white shadow-lg shadow-blue-500/20">
                    PR
                </div>
                <div className="flex items-baseline gap-1.5">
                    <h1 className="text-sm font-bold text-white tracking-tight">
                        PhotoRank <span className="text-blue-400">AI</span>
                    </h1>
                    <span className="text-[10px] font-mono text-gray-500 px-1.5 py-0.5 rounded bg-white/5">v2</span>
                </div>
            </div>

            {/* Center: Single-Line Minimal Status Pill */}
            {total > 0 && (
                <div
                    className="flex items-center gap-3 px-3.5 py-1.5 rounded-full bg-white/[0.04] border border-white/[0.07] text-xs whitespace-nowrap shrink-0"
                    style={{ WebkitAppRegion: 'no-drag' } as React.CSSProperties}
                >
                    {isAllComplete ? (
                        <>
                            <span className="text-emerald-400 font-semibold">
                                ● {t('header.allScored').replace('{count}', String(total))}
                            </span>
                            {pickedCount > 0 && (
                                <span className="text-blue-300 font-medium">
                                    · {isZh ? `已选 ${pickedCount}` : `${pickedCount} picked`}
                                </span>
                            )}
                            {eyesClosedCount > 0 && (
                                <span className="text-amber-400/90 font-medium">
                                    · {isZh ? `闭眼 ${eyesClosedCount}` : `${eyesClosedCount} blinks`}
                                </span>
                            )}
                            {errorCount > 0 && onRetry && (
                                <button onClick={onRetry} className="text-red-400 hover:text-red-300 underline">
                                    {t('header.retryErrors').replace('{count}', String(errorCount))}
                                </button>
                            )}
                            {onRescoreAll && (
                                <button
                                    onClick={onRescoreAll}
                                    title={t('header.rescore')}
                                    className="p-1 rounded-md text-gray-500 hover:text-white hover:bg-white/10 transition-colors"
                                >
                                    <RefreshCw size={12} />
                                </button>
                            )}
                        </>
                    ) : (
                        <>
                            <span className="text-gray-300 font-medium">
                                {pauseAnalysis ? t('header.paused') : t('header.aiAnalysis')}
                            </span>
                            <div className="w-36 h-1.5 bg-white/10 rounded-full overflow-hidden">
                                <motion.div
                                    className={`h-full ${pauseAnalysis ? 'bg-amber-500' : 'bg-gradient-to-r from-blue-500 to-purple-500'}`}
                                    initial={{ width: 0 }}
                                    animate={{ width: `${analysisProgress}%` }}
                                    transition={{ ease: 'easeInOut' }}
                                />
                            </div>
                            <span className="font-mono text-gray-400">{analyzed}/{total}</span>
                            {(queueLength > 0 || analyzingCount > 0) && (
                                <button
                                    onClick={onTogglePauseAnalysis}
                                    title={pauseAnalysis ? t('header.resume') : t('header.pause')}
                                    className="p-1 rounded-md text-gray-400 hover:text-white hover:bg-white/10"
                                >
                                    {pauseAnalysis ? <Play size={11} /> : <Pause size={11} />}
                                </button>
                            )}
                            {errorCount > 0 && onRetry && (
                                <button onClick={onRetry} className="text-red-400 hover:text-red-300 underline">
                                    {errorCount} {t('header.retry')}
                                </button>
                            )}
                        </>
                    )}
                </div>
            )}

            {/* Right: Minimal Action Cluster */}
            <div className="flex items-center gap-2 shrink-0" style={{ WebkitAppRegion: 'no-drag' } as React.CSSProperties}>
                {canUndo && onUndo && (
                    <button
                        onClick={onUndo}
                        title={t('chat.undo')}
                        className="flex items-center gap-1 px-2.5 py-1.5 bg-white/[0.05] text-gray-300 hover:text-white border border-white/10 rounded-lg text-xs font-medium hover:bg-white/10 transition-colors whitespace-nowrap shrink-0"
                    >
                        <RotateCcw size={13} />
                        <span className="hidden md:inline">{t('chat.undo')}</span>
                    </button>
                )}

                {total > 0 && (
                    <>
                        <button
                            onClick={onOpenFiles}
                            title={t('header.selectPhotos')}
                            className="p-2 bg-white/[0.05] text-gray-300 hover:text-white border border-white/10 rounded-lg hover:bg-white/10 transition-colors shrink-0"
                        >
                            <ImagePlus size={15} className="text-blue-400" />
                        </button>

                        {supportsFileSystemAccess && (
                            <button
                                onClick={onOpenFolder}
                                title={t('header.importFolder')}
                                className="flex items-center gap-1.5 px-3 py-1.5 bg-white text-black rounded-lg text-xs font-semibold hover:bg-gray-200 transition-colors active:scale-95 whitespace-nowrap shrink-0"
                            >
                                <FolderOpen size={14} />
                                <span className="hidden sm:inline">{t('header.importFolder')}</span>
                            </button>
                        )}

                        {isAllComplete && onExportXmp && (
                            <button
                                onClick={onExportXmp}
                                title={t('header.exportXmpTip')}
                                className="flex items-center gap-1.5 px-3 py-1.5 bg-indigo-600/20 text-indigo-300 border border-indigo-500/30 rounded-lg text-xs font-semibold hover:bg-indigo-600/30 transition-colors active:scale-95 whitespace-nowrap shrink-0"
                            >
                                <FileCode2 size={14} />
                                <span className="hidden md:inline">{t('header.exportXmp')}</span>
                            </button>
                        )}

                        {isAllComplete && onExport && (
                            <button
                                onClick={onExport}
                                disabled={isExporting}
                                title={t('header.exportPhotos')}
                                className="flex items-center gap-1.5 px-3 py-1.5 bg-emerald-600 text-white rounded-lg text-xs font-semibold hover:bg-emerald-500 transition-colors active:scale-95 disabled:opacity-50 whitespace-nowrap shrink-0"
                            >
                                <Download size={14} />
                                {isExporting ? t('header.exporting') : t('header.export')}
                            </button>
                        )}
                    </>
                )}

                <button
                    onClick={onOpenSettings}
                    title={t('header.settings')}
                    className="p-2 bg-white/[0.05] text-gray-400 border border-white/10 rounded-lg hover:text-white hover:bg-white/10 transition-all active:scale-95"
                >
                    <Settings size={15} />
                </button>
            </div>
        </header>
    );
}

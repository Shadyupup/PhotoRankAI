import { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { useLiveQuery } from 'dexie-react-hooks';
import { db, type PhotoMetadata, type PickStatus } from '@/lib/db';
import { useDirectoryLoader } from '@/hooks/useDirectoryLoader';
import { useAIPipeline } from '@/hooks/useAIPipeline';
import { useAutoOptimizer } from '@/hooks/useAutoOptimizer';
import { PhotoGrid } from '@/components/PhotoGrid';
import { Header } from '@/components/Header';
import { PhotoDetailModal } from '@/components/PhotoDetailModal';
import { FloatingChatBar } from '@/components/FloatingChatBar';
import { AdminDashboard } from '@/components/AdminDashboard';
import { SettingsModal } from '@/components/SettingsModal';
import { Toaster, toast } from 'sonner';
import {
  Upload,
  FolderOpen,
  ImagePlus,
  ArrowDownWideNarrow,
  Calendar,
  EyeOff,
  Layers,
  CheckSquare,
  Square,
  Flag,
  X,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { logger } from '@/lib/logger';
import {
  type AIEngine,
  type BurstGroupInfo,
  type CullPlanResult,
  LOCAL_SCORER_URL,
  applyCullV2,
  exportXmpSidecars,
  planCullV2,
  searchCatalogV2,
  trainPreferencesV2,
  undoLastV2,
} from '@/lib/local-scorer';
import { planMultiStepAgentCommand, type ChatMessage } from '@/lib/photo-agent';
import { useTranslation } from '@/i18n';

declare global {
  interface Window {
    electronAPI?: {
      isElectron: boolean;
      platform: string;
      selectExportFolder: () => Promise<string | null>;
      selectPhotos: () => Promise<string[] | null>;
      selectPhotoFolder: () => Promise<string[] | null>;
      readFile: (filePath: string) => Promise<{ success: boolean; name: string; path: string; size: number; lastModified: number; data: Uint8Array; error?: string }>;
      copyFile: (srcPath: string, destDir: string, fileName: string) => Promise<{ success: boolean; error?: string }>;
      writeFileData: (destDir: string, fileName: string, data: Uint8Array | number[]) => Promise<{ success: boolean; error?: string }>;
      saveEnhancedFile: (originalPath: string, data: number[]) => Promise<{ success: boolean; path?: string; error?: string }>;
    };
  }
}

function App() {
  const { loadFiles, files, supportsFileSystemAccess } = useDirectoryLoader();
  const { startOptimization } = useAutoOptimizer();
  const { t, locale } = useTranslation();
  const isZh = locale === 'zh';

  // v2 default engine: Calibrated Local SigLIP2 + MediaPipe + Apple Vision (fast, private, zero Ollama blocker)
  const aiEngine: AIEngine = 'local-fast';

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [sortMode, setSortMode] = useState<'date' | 'score'>('score');
  const [minScore, setMinScore] = useState<number>(0);
  const [hideDefects, setHideDefects] = useState<boolean>(false);
  const [pickFilter, setPickFilter] = useState<'all' | 'picked' | 'rejected'>('all');
  const [semanticMatchIds, setSemanticMatchIds] = useState<Set<string> | null>(null);
  const [activeFilterLabel, setActiveFilterLabel] = useState<string>('');

  const [isDragOver, setIsDragOver] = useState(false);
  const [viewingPhotoId, setViewingPhotoId] = useState<string | null>(null);
  const [isAdminOpen, setIsAdminOpen] = useState(false);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);

  const [pausePreprocessing, setPausePreprocessing] = useState(false);
  const [pauseAnalysis, setPauseAnalysis] = useState(false);
  const [isDeduping, setIsDeduping] = useState(false);
  const [showGrouped, setShowGrouped] = useState(false);
  const [isExporting, setIsExporting] = useState(false);
  const [isImporting, setIsImporting] = useState(false);

  // Floating Chat Harness State
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [isAgentThinking, setIsAgentThinking] = useState(false);
  const [canUndo, setCanUndo] = useState(false);

  useAIPipeline(pauseAnalysis, aiEngine);

  // Electron-native file import (supports RAW + JPEG via backend /api/preview)
  const importFromPaths = useCallback(async (filePaths: string[]) => {
    if (!window.electronAPI) return;
    setIsImporting(true);
    logger.info(`[Electron Import] Starting import of ${filePaths.length} files via native paths`);

    const IMAGE_EXTENSIONS = /\.(jpg|jpeg|png|webp|avif|tiff|tif|bmp|cr2|cr3|nef|arw|dng|raf|orf|rw2|heic)$/i;
    const imageOnly = filePaths.filter(p => IMAGE_EXTENSIONS.test(p));
    const skippedCount = filePaths.length - imageOnly.length;

    if (imageOnly.length === 0) {
      toast.error('No supported image files found in the selected folder.');
      setIsImporting(false);
      return;
    }

    let backendAvailable = false;
    try {
      const healthResp = await fetch(`${LOCAL_SCORER_URL}/health`, { signal: AbortSignal.timeout(2000) });
      backendAvailable = healthResp.ok;
    } catch { backendAvailable = false; }

    try {
      const BATCH_SIZE = 10;
      let dbBatch: PhotoMetadata[] = [];
      let imported = 0;
      let failed = 0;
      let firstError = '';

      for (let i = 0; i < imageOnly.length; i++) {
        const filePath = imageOnly[i];
        const fileName = filePath.split('/').pop() || filePath.split('\\').pop() || filePath;
        try {
          const existing = await db.photos.where('name').equals(fileName).first();
          if (existing && existing.status === 'scored') {
            if (!existing.filePath) {
              await db.photos.update(existing.id, { filePath });
            }
            imported++;
            continue;
          }

          let imageBlob: Blob;
          if (backendAvailable) {
            const previewUrl = `${LOCAL_SCORER_URL}/api/preview?path=${encodeURIComponent(filePath)}`;
            const response = await fetch(previewUrl);
            if (!response.ok) throw new Error(`Preview HTTP ${response.status}`);
            imageBlob = await response.blob();
          } else {
            const result = await window.electronAPI.readFile(filePath);
            if (!result.success) throw new Error(result.error || 'Failed to read file');
            const bytes = new Uint8Array(result.data);
            imageBlob = new Blob([bytes.slice().buffer], { type: 'image/jpeg' });
          }

          const bitmap = await createImageBitmap(imageBlob);

          const previewScale = Math.min(768 / bitmap.width, 768 / bitmap.height, 1);
          const previewCanvas = new OffscreenCanvas(Math.round(bitmap.width * previewScale), Math.round(bitmap.height * previewScale));
          previewCanvas.getContext('2d')!.drawImage(bitmap, 0, 0, previewCanvas.width, previewCanvas.height);
          const previewBuf = await (await previewCanvas.convertToBlob({ type: 'image/jpeg', quality: 0.88 })).arrayBuffer();

          const analysisScale = Math.min(1024 / bitmap.width, 1024 / bitmap.height, 1);
          const analysisCanvas = new OffscreenCanvas(Math.round(bitmap.width * analysisScale), Math.round(bitmap.height * analysisScale));
          analysisCanvas.getContext('2d')!.drawImage(bitmap, 0, 0, analysisCanvas.width, analysisCanvas.height);
          const analysisBuf = await (await analysisCanvas.convertToBlob({ type: 'image/jpeg', quality: 0.90 })).arrayBuffer();
          bitmap.close();

          dbBatch.push({
            id: `drop-${crypto.randomUUID()}`,
            name: fileName,
            size: 0,
            type: 'image/jpeg',
            lastModified: Date.now(),
            webkitRelativePath: fileName,
            filePath,
            previewBlob: previewBuf,
            analysisBlob: analysisBuf,
            status: 'done',
            pickStatus: 'unflagged',
            createdAt: Date.now(),
          });
          imported++;
        } catch (err: unknown) {
          const errMsg = err instanceof Error ? err.message : String(err);
          if (!firstError) firstError = `${fileName}: ${errMsg}`;
          failed++;
        }

        if (dbBatch.length >= BATCH_SIZE || i === imageOnly.length - 1) {
          if (dbBatch.length > 0) {
            await db.transaction('rw', db.photos, async () => {
              await db.photos.bulkPut(dbBatch);
            });
            dbBatch = [];
          }
        }
        if (i % 5 === 4) await new Promise(r => setTimeout(r, 0));
      }

      const msg = skippedCount > 0
        ? `Imported ${imported} photos (skipped ${skippedCount} non-image files${failed > 0 ? `, ${failed} failed` : ''})`
        : `Imported ${imported} photos${failed > 0 ? ` (${failed} failed)` : ''}`;

      if (failed > 0 && imported === 0) {
        toast.error(`Import failed: ${failed} photos`, { description: firstError.slice(0, 180) });
      } else {
        toast.success(msg, {
          description: !backendAvailable
            ? 'Backend offline — start backend/server.py for RAW & AI scoring.'
            : t('toast.startingAnalysis'),
        });
      }
    } catch (err: unknown) {
      toast.error(`Import failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setIsImporting(false);
    }
  }, [t]);

  const handleSelectPhotos = useCallback(async () => {
    if (window.electronAPI) {
      const paths = await window.electronAPI.selectPhotos();
      if (paths && paths.length > 0) await importFromPaths(paths);
    } else {
      document.getElementById('target-file-input')?.click();
    }
  }, [importFromPaths]);

  const handleSelectFolder = useCallback(async () => {
    if (window.electronAPI) {
      const paths = await window.electronAPI.selectPhotoFolder();
      if (paths && paths.length > 0) await importFromPaths(paths);
    } else {
      document.getElementById('folder-input')?.click();
    }
  }, [importFromPaths]);

  // Pipeline Stats
  const stats = useLiveQuery(async () => ({
    new: await db.photos.where('status').equals('new').count(),
    processing: await db.photos.where('status').equals('processing').count(),
    done: await db.photos.where('status').equals('done').count(),
    queued: await db.photos.where('status').equals('queued').count(),
    analyzing: await db.photos.where('status').equals('analyzing').count(),
    scored: await db.photos.where('status').equals('scored').count(),
    error: await db.photos.where('status').equals('error').count(),
    total: await db.photos.count(),
  }), []) || { new: 0, processing: 0, done: 0, queued: 0, analyzing: 0, scored: 0, error: 0, total: 0 };

  const preprocessed = stats.total - stats.new - stats.processing;
  const aiComplete = stats.scored + stats.error;

  // Lightweight polled photo list (prevents OOM on 3000+ shoots)
  const [photos, setPhotos] = useState<PhotoMetadata[]>([]);
  const lastFingerprintRef = useRef<string>('');

  const refreshPhotosNow = useCallback(async () => {
    try {
      const results: PhotoMetadata[] = [];
      await db.photos.each(record => {
        results.push({
          id: record.id,
          name: record.name,
          size: record.size,
          type: record.type,
          lastModified: record.lastModified,
          webkitRelativePath: record.webkitRelativePath,
          handle: record.handle,
          filePath: record.filePath,
          enhancedFilePath: record.enhancedFilePath,
          score: record.score,
          originalScore: record.originalScore,
          techScore: record.techScore,
          aesScore: record.aesScore,
          faceScore: record.faceScore,
          faceCount: record.faceCount,
          faceBoxes: record.faceBoxes,
          eyeBlinkScore: record.eyeBlinkScore,
          smileScore: record.smileScore,
          eyeSharpness: record.eyeSharpness,
          isUtility: record.isUtility,
          flags: record.flags,
          reason: record.reason,
          tags: record.tags,
          groupId: record.groupId,
          status: record.status,
          pickStatus: record.pickStatus,
          rating: record.rating,
          retouchTier: record.retouchTier,
          createdAt: record.createdAt,
          updatedAt: record.updatedAt,
          rejected: record.rejected,
        });
      });

      const fingerprint = results
        .map(r => `${r.id}:${r.status}:${r.score}:${r.groupId}:${r.rejected}:${r.pickStatus}:${r.rating}:${r.enhancedFilePath}:${r.flags?.length || 0}`)
        .join('|');
      if (fingerprint !== lastFingerprintRef.current) {
        lastFingerprintRef.current = fingerprint;
        setPhotos(results);
      }
    } catch (e) {
      console.error('[Photos Poll] Error:', e);
    }
  }, []);

  useEffect(() => {
    refreshPhotosNow();
    const intervalId = setInterval(refreshPhotosNow, 2000);
    return () => clearInterval(intervalId);
  }, [refreshPhotosNow]);

  const photosById = useMemo(() => new Map(photos.map(p => [p.id, p])), [photos]);
  const pickedCount = useMemo(() => photos.filter(p => p.pickStatus === 'picked').length, [photos]);
  const eyesClosedCount = useMemo(() => photos.filter(p => p.flags?.includes('eyes_closed')).length, [photos]);

  const displayedJobs = useMemo(() => {
    let result = [...photos];

    if (pickFilter === 'picked') {
      result = result.filter(p => p.pickStatus === 'picked' && !p.rejected);
    } else if (pickFilter === 'rejected') {
      result = result.filter(p => p.rejected || p.pickStatus === 'rejected');
    } else {
      result = result.filter(p => !p.rejected && p.pickStatus !== 'rejected');
    }

    if (hideDefects) {
      result = result.filter(p => {
        const fl = p.flags || [];
        return !fl.some(f => ['eyes_closed', 'eye_out_of_focus', 'blurry', 'utility_image'].includes(f));
      });
    }

    if (semanticMatchIds) {
      result = result.filter(p => semanticMatchIds.has(p.id));
    }

    if (showGrouped) {
      const groupBestMap = new Map<string, PhotoMetadata>();
      for (const p of result) {
        if (p.groupId) {
          const existing = groupBestMap.get(p.groupId);
          if (!existing || Number(p.score || 0) > Number(existing.score || 0)) {
            groupBestMap.set(p.groupId, p);
          }
        }
      }
      result = result.filter(p => !p.groupId || p.enhancedFilePath || groupBestMap.get(p.groupId)?.id === p.id);
    }

    if (minScore > 0) {
      result = result.filter(p => p.enhancedFilePath || p.status !== 'scored' || (Number(p.score) || 0) >= minScore);
    }

    result.sort((a, b) => {
      if (sortMode === 'score') {
        const diff = (Number(b.score) || 0) - (Number(a.score) || 0);
        if (diff !== 0) return diff;
      }
      return (b.createdAt || 0) - (a.createdAt || 0);
    });

    return result;
  }, [photos, pickFilter, hideDefects, semanticMatchIds, showGrouped, minScore, sortMode]);

  const hasPhotos = stats.total > 0;

  useEffect(() => {
    if (hasPhotos && isImporting) setIsImporting(false);
  }, [hasPhotos, isImporting]);

  useEffect(() => {
    if (files.length > 0) {
      toast.success(t('toast.imported').replace('{count}', String(files.length)), {
        description: t('toast.thumbnailsDone'),
      });
    }
  }, [files, t]);

  // Auto-Queue preprocessed photos
  useEffect(() => {
    if (stats.done > 0) {
      (async () => {
        const doneList = await db.photos.where('status').equals('done').toArray();
        if (doneList.length > 0) {
          await db.transaction('rw', db.photos, async () => {
            for (const p of doneList) {
              await db.photos.update(p.id, { status: 'queued' });
            }
          });
          window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
        }
      })();
    }
  }, [stats.done]);

  // Undo handler (synced with SQLite op_log + Dexie)
  const handleUndo = useCallback(async () => {
    try {
      const res = await undoLastV2();
      if (!res.undone) {
        toast.info(isZh ? '没有可撤销的操作' : 'Nothing to undo');
        setCanUndo(false);
        return;
      }
      if (res.restored_items && res.restored_items.length > 0) {
        await db.transaction('rw', db.photos, async () => {
          for (const item of res.restored_items!) {
            await db.photos.update(item.id, {
              pickStatus: item.pick_status as PickStatus,
              rejected: item.pick_status === 'rejected',
              rating: item.rating,
              groupId: item.burst_group_id || undefined,
            });
          }
        });
      }
      await refreshPhotosNow();
      toast.success(isZh ? `已撤销：${res.summary || res.reverted_action}` : `Undone: ${res.summary || res.reverted_action}`);
    } catch (e) {
      toast.error(isZh ? '撤销失败' : 'Undo failed');
      console.error(e);
    }
  }, [isZh, refreshPhotosNow]);

  // Photographer Keyboard Shortcuts (P=Pick, X=Reject, 1-5=Star Rating, Cmd+Z=Undo, Option+Shift+A=Admin)
  useEffect(() => {
    const handleKeyDown = async (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const inInput = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);

      if (e.altKey && e.shiftKey && e.code === 'KeyA') {
        setIsAdminOpen(prev => !prev);
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z' && !inInput) {
        e.preventDefault();
        handleUndo();
        return;
      }
      if (inInput || isSettingsOpen || isAdminOpen) return;

      const targets = viewingPhotoId ? [viewingPhotoId] : [...selectedIds];
      if (targets.length === 0) return;

      const key = e.key.toLowerCase();
      if (key === 'p') {
        e.preventDefault();
        await db.transaction('rw', db.photos, async () => {
          for (const id of targets) await db.photos.update(id, { pickStatus: 'picked', rejected: false });
        });
        applyCullV2({ action: 'keyboard_pick', summary: `Picked ${targets.length} photo(s)`, picked_ids: targets }).catch(() => {});
        setCanUndo(true);
        refreshPhotosNow();
        toast.success(isZh ? `已标入选 (${targets.length} 张)` : `Picked ${targets.length} photo(s)`);
      } else if (key === 'x') {
        e.preventDefault();
        await db.transaction('rw', db.photos, async () => {
          for (const id of targets) await db.photos.update(id, { pickStatus: 'rejected', rejected: true });
        });
        applyCullV2({ action: 'keyboard_reject', summary: `Rejected ${targets.length} photo(s)`, rejected_ids: targets }).catch(() => {});
        setSelectedIds(new Set());
        setCanUndo(true);
        refreshPhotosNow();
        toast.info(isZh ? `已标淘汰 (${targets.length} 张 · Cmd+Z 可撤销)` : `Rejected ${targets.length} photo(s) (Cmd+Z to undo)`);
      } else if (/^[1-5]$/.test(key)) {
        const stars = Number(key);
        const ratings: Record<string, number> = {};
        await db.transaction('rw', db.photos, async () => {
          for (const id of targets) {
            ratings[id] = stars;
            await db.photos.update(id, { rating: stars });
          }
        });
        applyCullV2({ action: 'keyboard_rate', summary: `Rated ${targets.length} photo(s) ${stars}★`, ratings }).catch(() => {});
        setCanUndo(true);
        refreshPhotosNow();
        toast.success(`${'★'.repeat(stars)} (${targets.length})`);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [selectedIds, viewingPhotoId, isSettingsOpen, isAdminOpen, handleUndo, refreshPhotosNow, isZh]);

  // Drag & Drop handlers
  const handleDragOver = (e: React.DragEvent) => { e.preventDefault(); setIsDragOver(true); };
  const handleDragLeave = (e: React.DragEvent) => { e.preventDefault(); setIsDragOver(false); };
  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    const items = e.dataTransfer.items;
    if (!items) return;

    const droppedFiles: File[] = [];
    async function traverse(item: FileSystemEntry) {
      if (item.isFile) {
        const file = await new Promise<File>(res => (item as FileSystemFileEntry).file(res));
        droppedFiles.push(file);
      } else if (item.isDirectory) {
        const entries = await new Promise<FileSystemEntry[]>(res => (item as FileSystemDirectoryEntry).createReader().readEntries(res));
        for (const entry of entries) await traverse(entry);
      }
    }

    const promises = [];
    for (const item of items) {
      const entry = item.webkitGetAsEntry();
      if (entry) promises.push(traverse(entry));
    }
    await Promise.all(promises);
    if (droppedFiles.length > 0) await loadFiles(droppedFiles);
  };

  const handleToggleSelect = (id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleReject = async (id: string) => {
    await db.photos.update(id, { rejected: true, pickStatus: 'rejected' });
    applyCullV2({ action: 'reject_single', summary: 'Rejected 1 photo', rejected_ids: [id] }).catch(() => {});
    setCanUndo(true);
    setSelectedIds(prev => { const next = new Set(prev); next.delete(id); return next; });
    refreshPhotosNow();
  };

  const handleRetryErrors = async () => {
    await db.transaction('rw', db.photos, async () => {
      const errorPhotos = await db.photos.where('status').equals('error').toArray();
      for (const p of errorPhotos) await db.photos.update(p.id, { status: 'queued' });
    });
    window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
  };

  const handleRescoreAll = async () => {
    toast.success(t('toast.rescoring'));
    await db.transaction('rw', db.photos, async () => {
      const allPhotos = await db.photos.toArray();
      const eligible = allPhotos.filter(p => ['scored', 'error'].includes(p.status) && (p.previewBlob || p.filePath));
      for (const p of eligible) {
        await db.photos.update(p.id, {
          status: 'queued',
          score: undefined,
          reason: undefined,
          ...(p.previewBlob ? { analysisBlob: p.previewBlob } : {}),
        });
      }
    });
    window.dispatchEvent(new CustomEvent('pipeline-wakeup'));
  };

  const handleDeduplicate = useCallback(async () => {
    if (showGrouped) {
      setShowGrouped(false);
      toast.info(t('toast.groupDisabled'));
      return;
    }
    if (photos.some(p => p.groupId)) {
      setShowGrouped(true);
      toast.success(t('toast.groupEnabled'));
      return;
    }
    setIsDeduping(true);
    try {
      const allScored = await db.photos.where('status').equals('scored').toArray();
      const withEmbeddings = allScored.filter(p => p.clip_embedding && p.clip_embedding.length > 0);
      if (withEmbeddings.length === 0) {
        toast.error(t('toast.noEmbeddings'));
        return;
      }
      const response = await fetch(`${LOCAL_SCORER_URL}/api/cluster`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: withEmbeddings.map(p => ({ id: p.id, embedding: p.clip_embedding })),
          threshold: 0.91,
        }),
      });
      if (!response.ok) throw new Error("Clustering API failed");
      const data = await response.json();
      const actualBursts: string[][] = (data.clusters || []).filter((c: string[]) => c.length > 1);

      await db.transaction('rw', db.photos, async () => {
        const existing = await db.photos.filter(p => !!p.groupId).toArray();
        for (const p of existing) await db.photos.update(p.id, { groupId: undefined });
        for (let i = 0; i < actualBursts.length; i++) {
          const gid = `burst_${i}_${Date.now()}`;
          for (const id of actualBursts[i]) await db.photos.update(id, { groupId: gid });
        }
      });
      setShowGrouped(true);
      refreshPhotosNow();
      toast.success(t('toast.groupResult').replace('{count}', String(actualBursts.length)));
    } catch (e) {
      console.error(e);
      toast.error(t('toast.dedupFailed'));
    } finally {
      setIsDeduping(false);
    }
  }, [showGrouped, photos, refreshPhotosNow, t]);

  // Export Standard Adobe XMP Sidecars (works on desktop & web)
  const handleExportXmp = useCallback(async () => {
    const targets = selectedIds.size > 0
      ? photos.filter(p => selectedIds.has(p.id))
      : photos.filter(p => p.status === 'scored');

    if (targets.length === 0) {
      toast.info(t('toast.exportNoPhotos'));
      return;
    }

    let outputDir: string | undefined;
    if (window.electronAPI) {
      const picked = await window.electronAPI.selectExportFolder();
      if (!picked) return;
      outputDir = picked;
    }

    try {
      const res = await exportXmpSidecars({
        output_dir: outputDir,
        photos: targets.map(p => ({
          id: p.id,
          name: p.name,
          file_path: p.filePath,
          score: p.score,
          pick_status: p.pickStatus || (p.rejected ? 'rejected' : 'unflagged'),
          rating: p.rating,
          flags: p.flags,
          tags: p.tags,
          reason: p.reason,
        })),
      });
      toast.success(
        isZh
          ? `已导出 ${res.written_count} 个标准 XMP 文件！`
          : `Exported ${res.written_count} Adobe XMP sidecars!`,
        {
          description: outputDir
            ? `${outputDir} (Lightroom / Capture One Ready)`
            : (isZh ? '已写入原片同目录，可直接导入 Lightroom' : 'Saved alongside original files for Lightroom'),
        }
      );
    } catch (e) {
      toast.error(isZh ? `XMP 导出失败: ${e instanceof Error ? e.message : e}` : 'XMP export failed');
    }
  }, [selectedIds, photos, isZh, t]);

  // File copy export (Electron)
  const handleExport = useCallback(async () => {
    if (!window.electronAPI) {
      toast.error(t('toast.exportOnlyDesktop'));
      return;
    }
    const destDir = await window.electronAPI.selectExportFolder();
    if (!destDir) return;

    setIsExporting(true);
    try {
      let qualified: PhotoMetadata[];
      if (selectedIds.size > 0) {
        const selected = await db.photos.bulkGet([...selectedIds]);
        qualified = selected.filter((p): p is PhotoMetadata => !!p && !p.rejected);
      } else {
        const allScored = await db.photos.where('status').equals('scored').toArray();
        const hasPicked = allScored.some(p => p.pickStatus === 'picked');
        qualified = allScored.filter(p =>
          !p.rejected &&
          p.pickStatus !== 'rejected' &&
          (!hasPicked || p.pickStatus === 'picked') &&
          (minScore === 0 || (Number(p.score) || 0) >= minScore)
        );
      }

      if (qualified.length === 0) {
        toast.info(t('toast.exportNoPhotos'));
        setIsExporting(false);
        return;
      }

      toast.info(t('toast.exportProgress').replace('{count}', String(qualified.length)));
      let success = 0;
      let fail = 0;

      for (const photo of qualified) {
        try {
          let result: { success: boolean; error?: string };
          if (photo.enhancedFilePath) {
            const enhancedName = photo.enhancedFilePath.split('/').pop()!;
            result = await window.electronAPI.copyFile(photo.enhancedFilePath, destDir, enhancedName);
          } else if (photo.filePath) {
            result = await window.electronAPI.copyFile(photo.filePath, destDir, photo.name);
          } else {
            fail++;
            continue;
          }
          if (result.success) success++;
          else fail++;
        } catch {
          fail++;
        }
      }

      toast.success(t('toast.exportDone').replace('{count}', String(success)), {
        description: fail > 0 ? `${fail} failed.` : destDir,
      });
    } catch {
      toast.error(t('toast.exportFailed'));
    } finally {
      setIsExporting(false);
    }
  }, [selectedIds, minScore, t]);

  // =========================================================================
  // Floating Chat Harness Execution
  // =========================================================================

  const handleApplyCullPlan = useCallback(async (messageId: string, plan: CullPlanResult) => {
    try {
      await db.transaction('rw', db.photos, async () => {
        for (const id of plan.picked_ids) {
          await db.photos.update(id, { pickStatus: 'picked', rejected: false });
        }
        for (const id of plan.rejected_ids) {
          await db.photos.update(id, { pickStatus: 'rejected', rejected: true });
        }
        for (const grp of plan.burst_groups || []) {
          for (const mid of grp.member_ids) {
            await db.photos.update(mid, { groupId: grp.group_id });
          }
        }
      });

      await applyCullV2({
        action: 'cull_plan_apply',
        summary: isZh ? `AI 选片：入选 ${plan.picked_count} 张，淘汰 ${plan.rejected_count} 张` : `AI Cull: Keep ${plan.picked_count}, Reject ${plan.rejected_count}`,
        picked_ids: plan.picked_ids,
        rejected_ids: plan.rejected_ids,
        burst_groups: plan.burst_groups,
      });

      setCanUndo(true);
      setPickFilter('picked');
      setChatMessages(prev =>
        prev.map(m =>
          m.id === messageId && m.card?.type === 'cull_plan'
            ? { ...m, card: { ...m.card, applied: true } }
            : m
        )
      );
      await refreshPhotosNow();
      toast.success(isZh ? `已应用选片：保留 ${plan.picked_count} 张（Cmd+Z 可一键撤销）` : `Applied cull: ${plan.picked_count} kept`);
    } catch (e) {
      toast.error(isZh ? '应用选片方案失败' : 'Failed to apply cull plan');
      console.error(e);
    }
  }, [isZh, refreshPhotosNow]);

  const handleAdjustCullCount = useCallback(async (messageId: string, newCount: number, originalPlan: CullPlanResult) => {
    try {
      const updatedPlan = await planCullV2({
        target_count: newCount,
        dedupe_bursts: true,
      });
      setChatMessages(prev =>
        prev.map(m =>
          m.id === messageId && m.card?.type === 'cull_plan'
            ? { ...m, card: { ...m.card, plan: updatedPlan.total_input > 0 ? updatedPlan : originalPlan } }
            : m
        )
      );
    } catch {
      // Ignore transient slider drag error
    }
  }, []);

  const handlePickBurstWinner = useCallback(async (group: BurstGroupInfo, winnerId: string) => {
    const losers = group.member_ids.filter(id => id !== winnerId);
    await db.transaction('rw', db.photos, async () => {
      await db.photos.update(winnerId, { pickStatus: 'picked', rejected: false });
      for (const lid of losers) {
        await db.photos.update(lid, { pickStatus: 'rejected', rejected: true });
      }
    });
    await applyCullV2({
      action: 'burst_override',
      summary: `Swapped burst winner in ${group.group_id}`,
      picked_ids: [winnerId],
      rejected_ids: losers,
    }).catch(() => {});
    setCanUndo(true);
    refreshPhotosNow();
    toast.success(isZh ? '已将该照片设为本组连拍最佳' : 'Set as best shot in burst group');
  }, [isZh, refreshPhotosNow]);

  const runRetouchBatch = useCallback(async (
    targetIds: string[],
    tier: 'tier0' | 'tier1' | 'tier1-combo' | 'tier2' | 'upscale-4k',
    instruction?: string
  ) => {
    for (const id of targetIds) {
      const record = await db.photos.get(id);
      if (record) {
        await startOptimization(record, tier, { instruction });
      }
    }
    await refreshPhotosNow();
  }, [startOptimization, refreshPhotosNow]);

  const handleConfirmRetouch = useCallback(async (
    messageId: string,
    targetIds: string[],
    tier: 'tier0' | 'tier1' | 'tier1-combo' | 'tier2' | 'upscale-4k',
    instruction?: string
  ) => {
    setChatMessages(prev =>
      prev.map(m =>
        m.id === messageId && m.card?.type === 'confirm_retouch'
          ? { ...m, card: { ...m.card, executed: true } }
          : m
      )
    );
    await runRetouchBatch(targetIds, tier, instruction);
  }, [runRetouchBatch]);

  const handleSendChatPrompt = useCallback(async (text: string) => {
    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      text,
      timestamp: Date.now(),
    };
    setChatMessages(prev => [...prev, userMsg]);
    setIsAgentThinking(true);

    try {
      const ctx = {
        totalPhotos: photos.length,
        scoredPhotos: stats.scored,
        pickedCount,
        rejectedCount: photos.filter(p => p.rejected || p.pickStatus === 'rejected').length,
        eyesClosedCount,
        blurryCount: photos.filter(p => p.flags?.includes('blurry') || p.flags?.includes('eye_out_of_focus')).length,
        facePhotoCount: photos.filter(p => (p.faceCount || 0) > 0).length,
        selectedIds: [...selectedIds],
        locale,
      };

      const plans = await planMultiStepAgentCommand(text, ctx);

      for (let stepIdx = 0; stepIdx < plans.length; stepIdx++) {
        const plan = plans[stepIdx];
        const replyId = `a-${Date.now()}-${stepIdx}`;

        switch (plan.action) {
          case 'undo':
            await handleUndo();
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            break;

          case 'reset_filters':
            setMinScore(0);
            setHideDefects(false);
            setPickFilter('all');
            setSemanticMatchIds(null);
            setActiveFilterLabel('');
            setShowGrouped(false);
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            break;

          case 'train_preferences': {
            const prefRes = await trainPreferencesV2();
            if (!prefRes.trained) {
              setChatMessages(prev => [
                ...prev,
                {
                  id: replyId,
                  role: 'assistant',
                  text: isZh
                    ? `样本还不够哦：请先用快捷键 P（入选）/ X（淘汰）或 1–5 星至少标注 4 张包含正负例的照片（当前已有 ${prefRes.sample_count} 张标注）。`
                    : (prefRes.reason || 'Need at least 4 positive + negative feedback photos to train personal taste.'),
                  timestamp: Date.now(),
                },
              ]);
            } else {
              if (prefRes.reranked && prefRes.reranked.length > 0) {
                await db.transaction('rw', db.photos, async () => {
                  for (const item of prefRes.reranked!) {
                    await db.photos.update(item.id, { score: item.personalized_score });
                  }
                });
                setSortMode('score');
                await refreshPhotosNow();
              }
              setChatMessages(prev => [
                ...prev,
                {
                  id: replyId,
                  role: 'assistant',
                  text: isZh
                    ? `已基于你的 ${prefRes.sample_count} 条反馈（+${prefRes.positive_count}/-${prefRes.negative_count}，拟合度 ${Math.round((prefRes.train_accuracy || 0) * 100)}%）训练本地个人审美模型，并已按你的风格重新排序画布！`
                    : `Trained local personal taste model on ${prefRes.sample_count} samples (${Math.round((prefRes.train_accuracy || 0) * 100)}% fit) and reranked your canvas!`,
                  timestamp: Date.now(),
                },
              ]);
            }
            break;
          }

          case 'upscale_selected': {
            const targetIds = selectedIds.size > 0 ? [...selectedIds] : displayedJobs.slice(0, 1).map(p => p.id);
            if (targetIds.length === 0) {
              setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: isZh ? '请先选中要 4K 放大的照片。' : 'Select a photo to upscale first.', timestamp: Date.now() }]);
              break;
            }
            setChatMessages(prev => [
              ...prev,
              {
                id: replyId,
                role: 'assistant',
                text: plan.assistantMessage,
                timestamp: Date.now(),
                card: {
                  type: 'confirm_retouch',
                  targetIds,
                  tier: 'upscale-4k',
                  estimatedCost: plan.estimatedCostHint || 'Nano Banana 3 · 4K',
                },
              },
            ]);
            break;
          }

          case 'export_xmp':
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            await handleExportXmp();
            break;

          case 'export_files':
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            await handleExport();
            break;

          case 'group_bursts':
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            await handleDeduplicate();
            break;

          case 'filter_view':
            if (plan.params?.minScore !== undefined) setMinScore(plan.params.minScore);
            if (plan.params?.sortMode) setSortMode(plan.params.sortMode);
            if (plan.params?.hideDefects !== undefined) setHideDefects(plan.params.hideDefects);
            if (plan.params?.pickFilter) setPickFilter(plan.params.pickFilter);
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
            break;

          case 'search_semantic': {
            const query = plan.params?.intentQuery || text;
            const res = await searchCatalogV2({
              query,
              has_face: plan.params?.hasFace,
              min_smile: plan.params?.minSmile,
              exclude_flags: plan.params?.excludeFlags,
              min_score: plan.params?.minScore,
              top_k: 80,
            });
            setSemanticMatchIds(new Set(res.photos.map(p => p.id)));
            setActiveFilterLabel(query);
            setChatMessages(prev => [
              ...prev,
              {
                id: replyId,
                role: 'assistant',
                text: isZh
                  ? `通过本地 SigLIP2 检索到 ${res.count} 张与“${query}”高度匹配的照片，已在画布中高亮过滤。`
                  : `Found ${res.count} photos matching "${query}" via local SigLIP2 search.`,
                timestamp: Date.now(),
              },
            ]);
            break;
          }

          case 'cull_plan': {
            const cullRes = await planCullV2({
              photo_ids: selectedIds.size > 1 ? [...selectedIds] : undefined,
              target_count: plan.params?.targetCount,
              target_ratio: plan.params?.targetRatio,
              min_score: plan.params?.minScore ?? 0,
              exclude_flags: plan.params?.excludeFlags,
              dedupe_bursts: plan.params?.dedupeBursts ?? true,
              has_face: plan.params?.hasFace,
              min_smile: plan.params?.minSmile,
              intent_query: plan.params?.intentQuery,
            });
            const newMsgs: ChatMessage[] = [
              {
                id: replyId,
                role: 'assistant',
                text: plan.assistantMessage,
                timestamp: Date.now(),
                card: { type: 'cull_plan', plan: cullRes, intentLabel: text },
              },
            ];
            if (cullRes.needs_review_groups.length > 0) {
              newMsgs.push({
                id: `${replyId}-burst`,
                role: 'assistant',
                text: isZh ? '以下连拍组分数极为接近，建议快速核对微表情：' : 'Close-tie burst groups ready for quick micro-expression review:',
                timestamp: Date.now(),
                card: { type: 'burst_review', groups: cullRes.needs_review_groups },
              });
            }
            setChatMessages(prev => [...prev, ...newMsgs]);
            break;
          }

          case 'retouch_selected': {
            const targetIds = selectedIds.size > 0
              ? [...selectedIds]
              : displayedJobs.slice(0, 1).map(p => p.id);

            if (targetIds.length === 0) {
              setChatMessages(prev => [
                ...prev,
                {
                  id: replyId,
                  role: 'assistant',
                  text: isZh ? '请先在画布中勾选至少一张要精修的照片。' : 'Please select at least one photo on the canvas first.',
                  timestamp: Date.now(),
                },
              ]);
              break;
            }

            const tier = plan.params?.retouchTier || 'tier0';
            if (tier === 'tier0' && !plan.requiresConfirmation && targetIds.length <= 5) {
              setChatMessages(prev => [
                ...prev,
                {
                  id: replyId,
                  role: 'assistant',
                  text: isZh
                    ? `正在为 ${targetIds.length} 张照片执行本地 Tier 0 保毛孔自然精修（免费、全分辨率不改脸）...`
                    : `Running local Tier 0 natural portrait retouch on ${targetIds.length} photo(s)...`,
                  timestamp: Date.now(),
                },
              ]);
              await runRetouchBatch(targetIds, 'tier0');
            } else {
              setChatMessages(prev => [
                ...prev,
                {
                  id: replyId,
                  role: 'assistant',
                  text: plan.assistantMessage,
                  timestamp: Date.now(),
                  card: {
                    type: 'confirm_retouch',
                    targetIds,
                    tier,
                    instruction: plan.params?.retouchInstruction,
                    estimatedCost: plan.estimatedCostHint || (tier === 'tier0' ? 'Local Free' : 'API / Local GPU'),
                  },
                },
              ]);
            }
            break;
          }

          default:
            setChatMessages(prev => [...prev, { id: replyId, role: 'assistant', text: plan.assistantMessage, timestamp: Date.now() }]);
        }
      }
    } catch (e) {
      setChatMessages(prev => [
        ...prev,
        {
          id: `err-${Date.now()}`,
          role: 'assistant',
          text: isZh
            ? `执行指令时出错：${e instanceof Error ? e.message : String(e)}`
            : `Command failed: ${e instanceof Error ? e.message : String(e)}`,
          timestamp: Date.now(),
        },
      ]);
    } finally {
      setIsAgentThinking(false);
    }
  }, [
    photos,
    stats.scored,
    pickedCount,
    eyesClosedCount,
    selectedIds,
    locale,
    displayedJobs,
    isZh,
    handleUndo,
    handleExportXmp,
    handleExport,
    handleDeduplicate,
    runRetouchBatch,
  ]);

  return (
    <div className="flex flex-col h-screen bg-[#0B0B0D] text-white overflow-hidden font-sans selection:bg-blue-500/30">
      <Toaster position="top-right" theme="dark" />
      <SettingsModal isOpen={isSettingsOpen} onClose={() => setIsSettingsOpen(false)} onOpenAdmin={() => setIsAdminOpen(true)} />

      <Header
        onOpenFolder={handleSelectFolder}
        onOpenFiles={handleSelectPhotos}
        onOpenSettings={() => setIsSettingsOpen(true)}
        onRetry={handleRetryErrors}
        onRescoreAll={handleRescoreAll}
        total={stats.total}
        processed={preprocessed}
        analyzed={aiComplete}
        pickedCount={pickedCount}
        eyesClosedCount={eyesClosedCount}
        queueLength={stats.queued}
        analyzingCount={stats.analyzing}
        errorCount={stats.error}
        supportsFileSystemAccess={supportsFileSystemAccess}
        pausePreprocessing={pausePreprocessing}
        onTogglePausePreprocessing={() => setPausePreprocessing(p => !p)}
        pauseAnalysis={pauseAnalysis}
        onTogglePauseAnalysis={() => setPauseAnalysis(p => !p)}
        onExport={handleExport}
        onExportXmp={handleExportXmp}
        onUndo={handleUndo}
        canUndo={canUndo}
        isExporting={isExporting}
      />

      {/* Ultra-Slim Contextual Chip Strip (replaces heavy legacy toolbar) */}
      {hasPhotos && (
        <div className="h-11 px-5 bg-[#0E0E11] border-b border-white/[0.06] flex items-center justify-between gap-3 text-xs shrink-0">
          <div className="flex items-center gap-1.5 overflow-x-auto">
            {/* Pick Status Chips */}
            {(['all', 'picked', 'rejected'] as const).map(tab => (
              <button
                key={tab}
                onClick={() => setPickFilter(tab)}
                className={cn(
                  "px-2.5 py-1 rounded-md font-medium transition-colors flex items-center gap-1",
                  pickFilter === tab
                    ? "bg-white/12 text-white"
                    : "text-gray-500 hover:text-gray-300"
                )}
              >
                {tab === 'picked' && <Flag size={11} className="text-emerald-400" />}
                {tab === 'all'
                  ? (isZh ? `全部 (${photos.filter(p => !p.rejected).length})` : `All (${photos.filter(p => !p.rejected).length})`)
                  : tab === 'picked'
                    ? (isZh ? `已选 (${pickedCount})` : `Picked (${pickedCount})`)
                    : (isZh ? '已淘汰' : 'Rejected')}
              </button>
            ))}

            <span className="h-3.5 w-px bg-white/10 mx-1" />

            <button
              onClick={() => setHideDefects(v => !v)}
              className={cn(
                "px-2.5 py-1 rounded-md font-medium flex items-center gap-1 transition-colors border",
                hideDefects
                  ? "bg-amber-500/15 border-amber-500/40 text-amber-300"
                  : "border-transparent text-gray-400 hover:text-white hover:bg-white/5"
              )}
            >
              <EyeOff size={12} />
              {isZh ? '隐藏闭眼/虚焦' : 'Hide Blinks/Blur'}
            </button>

            <button
              onClick={handleDeduplicate}
              disabled={isDeduping}
              className={cn(
                "px-2.5 py-1 rounded-md font-medium flex items-center gap-1 transition-colors border",
                showGrouped
                  ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                  : "border-transparent text-gray-400 hover:text-white hover:bg-white/5"
              )}
            >
              <Layers size={12} />
              {showGrouped ? t('toolbar.grouped') : t('toolbar.groupSimilar')}
            </button>

            {activeFilterLabel && (
              <span className="flex items-center gap-1 px-2.5 py-1 rounded-full bg-blue-500/15 text-blue-300 border border-blue-500/30">
                “{activeFilterLabel}”
                <button onClick={() => { setSemanticMatchIds(null); setActiveFilterLabel(''); }} className="hover:text-white">
                  <X size={11} />
                </button>
              </span>
            )}
          </div>

          {/* Right Quick Controls */}
          <div className="flex items-center gap-2 shrink-0">
            <button
              onClick={() => setSortMode(m => m === 'score' ? 'date' : 'score')}
              className="flex items-center gap-1 px-2.5 py-1 rounded-md text-gray-400 hover:text-white hover:bg-white/5 transition-colors"
            >
              {sortMode === 'score' ? <ArrowDownWideNarrow size={12} className="text-blue-400" /> : <Calendar size={12} />}
              <span>{sortMode === 'score' ? t('toolbar.sortScore') : t('toolbar.sortDate')}</span>
            </button>

            <button
              onClick={() =>
                selectedIds.size > 0
                  ? setSelectedIds(new Set())
                  : setSelectedIds(new Set(displayedJobs.map(p => p.id)))
              }
              className={cn(
                "flex items-center gap-1 px-2.5 py-1 rounded-md transition-colors",
                selectedIds.size > 0 ? "bg-blue-500/15 text-blue-300" : "text-gray-400 hover:text-white hover:bg-white/5"
              )}
            >
              {selectedIds.size > 0 ? <CheckSquare size={12} /> : <Square size={12} />}
              <span>{selectedIds.size > 0 ? `${selectedIds.size} ${t('toolbar.selected')}` : t('toolbar.selectAll')}</span>
            </button>
          </div>
        </div>
      )}

      {/* Main Visual Canvas */}
      <div className="flex-1 relative overflow-hidden">
        {!hasPhotos ? (
          isImporting ? (
            <div className="absolute inset-0 m-8 rounded-3xl border border-blue-500/30 bg-[#121215] flex flex-col items-center justify-center">
              <div className="relative w-20 h-20 mb-6">
                <div className="absolute inset-0 rounded-full border-4 border-white/10" />
                <div className="absolute inset-0 rounded-full border-4 border-transparent border-t-blue-500 animate-spin" />
                <div className="absolute inset-0 flex items-center justify-center">
                  <FolderOpen className="text-blue-400" size={24} />
                </div>
              </div>
              <h2 className="text-lg font-bold text-white mb-1.5">{t('scanning.title')}</h2>
              <p className="text-gray-400 text-xs max-w-sm text-center">{t('scanning.description')}</p>
            </div>
          ) : (
            <div
              className={cn(
                "absolute inset-0 m-8 rounded-3xl border-2 border-dashed flex flex-col items-center justify-center transition-all duration-200",
                isDragOver ? "border-blue-500 bg-blue-500/5 scale-[0.99]" : "border-white/10 bg-[#111114]"
              )}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
            >
              <div className="w-16 h-16 rounded-2xl bg-white/[0.04] flex items-center justify-center mb-5 border border-white/10">
                <Upload className={cn("transition-colors", isDragOver ? "text-blue-400" : "text-gray-400")} size={26} />
              </div>
              <h2 className="text-xl font-bold mb-2 text-white">{t('empty.title')}</h2>
              <p className="text-gray-400 text-xs max-w-md text-center mb-7 leading-relaxed">
                {t('empty.description')}
              </p>
              <div className="flex gap-3">
                <button
                  onClick={handleSelectPhotos}
                  className="flex items-center gap-2 bg-white/[0.06] hover:bg-white/10 text-white border border-white/10 px-5 py-2.5 rounded-xl text-sm font-semibold transition-all active:scale-95"
                >
                  <ImagePlus size={16} className="text-blue-400" /> {t('empty.selectPhotos')}
                </button>
                <button
                  onClick={handleSelectFolder}
                  className="flex items-center gap-2 bg-blue-600 hover:bg-blue-500 text-white px-5 py-2.5 rounded-xl text-sm font-semibold shadow-lg shadow-blue-600/20 transition-all active:scale-95"
                >
                  <FolderOpen size={16} /> {t('empty.selectFolder')}
                </button>
              </div>
              <p className="mt-6 text-[11px] text-gray-600 font-mono">
                {isZh ? '快捷键：P 入选 · X 淘汰 · 1-5 星标 · Cmd+K 唤起 AI · Cmd+Z 撤销' : 'Shortcuts: P Pick · X Reject · 1-5 Rate · Cmd+K AI Chat · Cmd+Z Undo'}
              </p>
            </div>
          )
        ) : (
          <PhotoGrid
            photos={displayedJobs}
            selectedIds={selectedIds}
            onToggleSelect={handleToggleSelect}
            onView={(p) => setViewingPhotoId(p.id)}
            onReject={handleReject}
          />
        )}
      </div>

      {/* Floating Minimal Chat-First Command Bar */}
      {hasPhotos && (
        <FloatingChatBar
          messages={chatMessages}
          isThinking={isAgentThinking}
          selectedCount={selectedIds.size}
          totalPhotos={photos.length}
          photosById={photosById}
          onSendPrompt={handleSendChatPrompt}
          onApplyCullPlan={handleApplyCullPlan}
          onAdjustCullCount={handleAdjustCullCount}
          onPickBurstWinner={handlePickBurstWinner}
          onConfirmRetouch={handleConfirmRetouch}
          onUndo={handleUndo}
          onViewPhoto={(id) => setViewingPhotoId(id)}
        />
      )}

      {viewingPhotoId && (
        <PhotoDetailModal
          photoId={viewingPhotoId}
          onClose={() => setViewingPhotoId(null)}
        />
      )}

      {isAdminOpen && (
        <AdminDashboard
          onClose={() => setIsAdminOpen(false)}
          onRetry={handleRetryErrors}
        />
      )}

      {/* Hidden inputs for Web mode */}
      <input
        id="target-file-input"
        type="file"
        multiple
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          if (e.target.files && e.target.files.length > 0) {
            setIsImporting(true);
            loadFiles(Array.from(e.target.files));
            e.target.value = '';
          }
        }}
      />
      <input
        id="folder-input"
        type="file"
        /* @ts-expect-error webkitdirectory is non-standard */
        webkitdirectory="true"
        directory="true"
        multiple
        className="hidden"
        onChange={(e) => {
          if (e.target.files && e.target.files.length > 0) {
            setIsImporting(true);
            loadFiles(Array.from(e.target.files));
            e.target.value = '';
          }
        }}
      />
    </div>
  );
}

export default App;

import Dexie, { type Table } from 'dexie';

// Define photo editing parameters structure
export interface EditConfig {
    crop: { x: number; y: number; width: number; height: number };
    filters: {
        brightness: number;
        contrast: number;
        saturate: number;
        grayscale: number;
        sepia: number;
    };
    predictedScore: number;
    fixReason: string;
}

export interface FaceBox {
    x: number;
    y: number;
    w: number;
    h: number;
}

export type PickStatus = 'picked' | 'rejected' | 'unflagged';
export type RetouchTier = 'tier0' | 'tier1' | 'tier1-combo' | 'tier2' | 'upscale-4k' | 'instant' | 'iterative';

export interface PhotoMetadata {
    id: string;
    file?: File;
    name: string;
    size: number;
    type: string;
    lastModified: number;
    webkitRelativePath: string;

    // Binary data stored as ArrayBuffer (WebKit-safe)
    analysisBlob?: ArrayBuffer;
    previewBlob?: ArrayBuffer;
    originalBlob?: ArrayBuffer;

    handle?: FileSystemFileHandle;
    filePath?: string;
    enhancedFilePath?: string;

    // v2.0 Calibrated AI Results
    score?: number;
    originalScore?: number;
    techScore?: number;
    aesScore?: number;
    faceScore?: number | null;
    faceCount?: number;
    faceBoxes?: FaceBox[];
    eyeBlinkScore?: number;
    smileScore?: number;
    eyeSharpness?: number;
    isUtility?: boolean;
    flags?: string[]; // e.g. 'eyes_closed', 'eye_out_of_focus', 'blurry', 'underexposed', 'overexposed', 'utility_image'
    reason?: string;
    tags?: string[];
    clip_embedding?: number[];
    groupId?: string;
    status: 'new' | 'processing' | 'queued' | 'analyzing' | 'scored' | 'error' | 'done';

    // Culling workflow state
    pickStatus?: PickStatus;
    rating?: number; // 0-5 stars (synced to XMP)
    retouchTier?: RetouchTier;

    createdAt?: number;
    updatedAt?: number;

    // Legacy soft-delete mirror (kept in sync with pickStatus === 'rejected')
    rejected?: boolean;
    magicEdits?: EditConfig;
}

export interface LogEntry {
    id?: number;
    timestamp: number;
    level: 'info' | 'warn' | 'error' | 'success';
    message: string;
    data?: unknown;
}

export class PhotoRankDB extends Dexie {
    photos!: Table<PhotoMetadata>;
    logs!: Table<LogEntry>;

    constructor() {
        super('PhotoRankDB');
        this.version(28).stores({
            photos: 'id, status, score, name, *tags, createdAt',
            logs: '++id, timestamp, level'
        });
        this.version(29).stores({
            photos: 'id, status, score, name, pickStatus, rating, *tags, *flags, createdAt',
            logs: '++id, timestamp, level'
        });
    }
}

export const db = new PhotoRankDB();

export async function resetDatabase() {
    try {
        await db.delete();
        return true;
    } catch (e) {
        console.error("Failed to delete database", e);
        return false;
    }
}

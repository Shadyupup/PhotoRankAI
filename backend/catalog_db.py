"""
SQLite Catalog & Vector Index for PhotoRank AI v2.0.
Moves heavy embeddings and photo indexing out of browser IndexedDB (Dexie)
into a persistent, crash-resistant local SQLite store with undoable op_log.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)


def default_catalog_db_path() -> str:
    env_path = os.environ.get("PHOTORANK_CATALOG_DB")
    if env_path:
        return env_path
    base = Path.home() / ".cache" / "photorank"
    base.mkdir(parents=True, exist_ok=True)
    return str(base / "catalog.db")


class CatalogDB:
    """Thread-safe local SQLite photo catalog with float32 vector search and undo log."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or default_catalog_db_path()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS photos (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    file_path TEXT,
                    enhanced_path TEXT,
                    capture_time REAL DEFAULT 0.0,
                    score REAL DEFAULT 0.0,
                    tech_score REAL DEFAULT 0.0,
                    aes_score REAL DEFAULT 0.0,
                    face_score REAL,
                    face_count INTEGER DEFAULT 0,
                    eye_blink_score REAL DEFAULT 0.0,
                    smile_score REAL DEFAULT 0.0,
                    eye_sharpness REAL DEFAULT 0.0,
                    is_utility INTEGER DEFAULT 0,
                    flags_json TEXT DEFAULT '[]',
                    face_boxes_json TEXT DEFAULT '[]',
                    reason TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    burst_group_id TEXT,
                    pick_status TEXT DEFAULT 'unflagged',
                    rating INTEGER DEFAULT 0,
                    embedding BLOB,
                    updated_at REAL DEFAULT 0.0
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_photos_score ON photos(score DESC);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_photos_pick ON photos(pick_status);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_photos_capture ON photos(capture_time);")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS op_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    before_state_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _encode_embedding(emb: Optional[List[float]]) -> Optional[bytes]:
        if not emb:
            return None
        arr = np.asarray(emb, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        if norm > 0:
            arr = arr / norm
        return arr.tobytes()

    @staticmethod
    def _decode_embedding(blob: Optional[bytes]) -> Optional[np.ndarray]:
        if not blob:
            return None
        return np.frombuffer(blob, dtype=np.float32)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, include_embedding: bool = False) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": row["id"],
            "name": row["name"],
            "file_path": row["file_path"],
            "enhanced_path": row["enhanced_path"],
            "capture_time": row["capture_time"],
            "score": row["score"],
            "tech_score": row["tech_score"],
            "aes_score": row["aes_score"],
            "face_score": row["face_score"],
            "face_count": row["face_count"],
            "eye_blink_score": row["eye_blink_score"],
            "smile_score": row["smile_score"],
            "eye_sharpness": row["eye_sharpness"],
            "is_utility": bool(row["is_utility"]),
            "flags": json.loads(row["flags_json"] or "[]"),
            "face_boxes": json.loads(row["face_boxes_json"] or "[]"),
            "reason": row["reason"] or "",
            "tags": json.loads(row["tags_json"] or "[]"),
            "burst_group_id": row["burst_group_id"],
            "pick_status": row["pick_status"] or "unflagged",
            "rating": row["rating"] or 0,
            "updated_at": row["updated_at"],
        }
        if include_embedding and row["embedding"]:
            d["embedding"] = np.frombuffer(row["embedding"], dtype=np.float32).tolist()
        return d

    def upsert_photos(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            for r in records:
                emb_blob = self._encode_embedding(r.get("embedding") or r.get("clip_embedding"))
                cur.execute(
                    """
                    INSERT INTO photos (
                        id, name, file_path, enhanced_path, capture_time,
                        score, tech_score, aes_score, face_score, face_count,
                        eye_blink_score, smile_score, eye_sharpness, is_utility,
                        flags_json, face_boxes_json, reason, tags_json,
                        burst_group_id, pick_status, rating, embedding, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?, ?
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        name = COALESCE(excluded.name, photos.name),
                        file_path = COALESCE(excluded.file_path, photos.file_path),
                        enhanced_path = COALESCE(excluded.enhanced_path, photos.enhanced_path),
                        capture_time = CASE WHEN excluded.capture_time > 0 THEN excluded.capture_time ELSE photos.capture_time END,
                        score = excluded.score,
                        tech_score = excluded.tech_score,
                        aes_score = excluded.aes_score,
                        face_score = excluded.face_score,
                        face_count = excluded.face_count,
                        eye_blink_score = excluded.eye_blink_score,
                        smile_score = excluded.smile_score,
                        eye_sharpness = excluded.eye_sharpness,
                        is_utility = excluded.is_utility,
                        flags_json = excluded.flags_json,
                        face_boxes_json = excluded.face_boxes_json,
                        reason = excluded.reason,
                        tags_json = CASE WHEN excluded.tags_json != '[]' THEN excluded.tags_json ELSE photos.tags_json END,
                        burst_group_id = COALESCE(excluded.burst_group_id, photos.burst_group_id),
                        embedding = COALESCE(excluded.embedding, photos.embedding),
                        updated_at = excluded.updated_at;
                    """,
                    (
                        r["id"],
                        r.get("name") or r["id"],
                        r.get("file_path"),
                        r.get("enhanced_path"),
                        float(r.get("capture_time") or 0.0),
                        float(r.get("score") or 0.0),
                        float(r.get("tech_score") or 0.0),
                        float(r.get("aes_score") or 0.0),
                        r.get("face_score"),
                        int(r.get("face_count") or 0),
                        float(r.get("eye_blink_score") or 0.0),
                        float(r.get("smile_score") or 0.0),
                        float(r.get("eye_sharpness") or 0.0),
                        1 if r.get("is_utility") else 0,
                        json.dumps(r.get("flags") or [], ensure_ascii=False),
                        json.dumps(r.get("face_boxes") or [], ensure_ascii=False),
                        r.get("reason") or "",
                        json.dumps(r.get("tags") or [], ensure_ascii=False),
                        r.get("burst_group_id"),
                        r.get("pick_status") or "unflagged",
                        int(r.get("rating") or 0),
                        emb_blob,
                        now,
                    ),
                )
            self._conn.commit()
            return len(records)

    def list_photos(
        self,
        ids: Optional[List[str]] = None,
        min_score: Optional[float] = None,
        pick_status: Optional[str] = None,
        exclude_flags: Optional[List[str]] = None,
        has_face: Optional[bool] = None,
        min_smile: Optional[float] = None,
        include_embedding: bool = False,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.cursor()
            sql = "SELECT * FROM photos WHERE 1=1"
            params: List[Any] = []
            if ids:
                placeholders = ",".join("?" for _ in ids)
                sql += f" AND id IN ({placeholders})"
                params.extend(ids)
            if min_score is not None:
                sql += " AND score >= ?"
                params.append(float(min_score))
            if pick_status:
                sql += " AND pick_status = ?"
                params.append(pick_status)
            if has_face is True:
                sql += " AND face_count > 0"
            elif has_face is False:
                sql += " AND face_count = 0"
            if min_smile is not None:
                sql += " AND smile_score >= ?"
                params.append(float(min_smile))
            sql += " ORDER BY score DESC, capture_time ASC"

            rows = cur.execute(sql, params).fetchall()
            items = [self._row_to_dict(r, include_embedding=include_embedding) for r in rows]

            if exclude_flags:
                excl = set(exclude_flags)
                items = [it for it in items if not (set(it["flags"]) & excl)]
            return items

    def semantic_rank(
        self,
        query_embedding: np.ndarray,
        candidate_ids: Optional[List[str]] = None,
        top_k: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Rank photos by cosine similarity against a normalized SigLIP2 text/image query embedding."""
        q = np.asarray(query_embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q))
        if q_norm > 0:
            q = q / q_norm

        with self._lock:
            cur = self._conn.cursor()
            if candidate_ids:
                placeholders = ",".join("?" for _ in candidate_ids)
                rows = cur.execute(
                    f"SELECT * FROM photos WHERE embedding IS NOT NULL AND id IN ({placeholders})",
                    candidate_ids,
                ).fetchall()
            else:
                rows = cur.execute("SELECT * FROM photos WHERE embedding IS NOT NULL").fetchall()

        if not rows:
            return []

        vecs = []
        valid_rows = []
        for r in rows:
            v = self._decode_embedding(r["embedding"])
            if v is not None and v.shape[0] == q.shape[0]:
                vecs.append(v)
                valid_rows.append(r)

        if not valid_rows:
            return []

        mat = np.vstack(vecs)
        sims = mat @ q
        order = np.argsort(sims)[::-1]
        if top_k is not None:
            order = order[:top_k]

        results = []
        for idx in order:
            d = self._row_to_dict(valid_rows[int(idx)], include_embedding=False)
            d["semantic_similarity"] = round(float(sims[int(idx)]), 4)
            results.append(d)
        return results

    def apply_updates_with_undo(
        self,
        action: str,
        summary: str,
        updates: List[Dict[str, Any]],
    ) -> int:
        """
        Apply updates to pick_status / rating / burst_group_id / enhanced_path
        while atomically saving prior state to `op_log` for non-destructive undo.
        """
        if not updates:
            return 0
        now = time.time()
        allowed_fields = {"pick_status", "rating", "burst_group_id", "enhanced_path"}

        with self._lock:
            cur = self._conn.cursor()
            target_ids = [u["id"] for u in updates if "id" in u]
            if not target_ids:
                return 0

            placeholders = ",".join("?" for _ in target_ids)
            existing_rows = cur.execute(
                f"SELECT id, pick_status, rating, burst_group_id, enhanced_path FROM photos WHERE id IN ({placeholders})",
                target_ids,
            ).fetchall()
            before_state = [dict(r) for r in existing_rows]

            cur.execute(
                "INSERT INTO op_log (action, summary, before_state_json, created_at) VALUES (?, ?, ?, ?)",
                (action, summary, json.dumps(before_state, ensure_ascii=False), now),
            )

            applied = 0
            for u in updates:
                pid = u.get("id")
                if not pid:
                    continue
                cols = {k: v for k, v in u.items() if k in allowed_fields}
                if not cols:
                    continue
                set_clause = ", ".join(f"{k} = ?" for k in cols.keys()) + ", updated_at = ?"
                vals = list(cols.values()) + [now, pid]
                cur.execute(f"UPDATE photos SET {set_clause} WHERE id = ?", vals)
                applied += 1

            self._conn.commit()
            return applied

    def undo_last(self) -> Optional[Dict[str, Any]]:
        """Revert the most recent logged operation."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            row = cur.execute("SELECT * FROM op_log ORDER BY id DESC LIMIT 1").fetchone()
            if not row:
                return None

            before_state = json.loads(row["before_state_json"])
            for prev in before_state:
                cur.execute(
                    """
                    UPDATE photos
                    SET pick_status = ?, rating = ?, burst_group_id = ?, enhanced_path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        prev.get("pick_status", "unflagged"),
                        int(prev.get("rating") or 0),
                        prev.get("burst_group_id"),
                        prev.get("enhanced_path"),
                        now,
                        prev["id"],
                    ),
                )

            cur.execute("DELETE FROM op_log WHERE id = ?", (row["id"],))
            self._conn.commit()
            return {
                "reverted_action": row["action"],
                "summary": row["summary"],
                "affected_count": len(before_state),
                "restored_items": before_state,
            }

    def get_summary_stats(self) -> Dict[str, Any]:
        with self._lock:
            cur = self._conn.cursor()
            total = cur.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            picked = cur.execute("SELECT COUNT(*) FROM photos WHERE pick_status = 'picked'").fetchone()[0]
            rejected = cur.execute("SELECT COUNT(*) FROM photos WHERE pick_status = 'rejected'").fetchone()[0]
            with_faces = cur.execute("SELECT COUNT(*) FROM photos WHERE face_count > 0").fetchone()[0]
            undo_depth = cur.execute("SELECT COUNT(*) FROM op_log").fetchone()[0]
            flag_rows = cur.execute("SELECT flags_json FROM photos").fetchall()

        flag_counts: Dict[str, int] = {}
        for r in flag_rows:
            for fl in json.loads(r[0] or "[]"):
                flag_counts[fl] = flag_counts.get(fl, 0) + 1

        return {
            "total": total,
            "picked": picked,
            "rejected": rejected,
            "with_faces": with_faces,
            "flag_counts": flag_counts,
            "undo_depth": undo_depth,
        }

    def save_preference_model(self, model_data: Dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO preferences (key, value_json, updated_at)
                VALUES ('personal_head_v1', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (json.dumps(model_data, ensure_ascii=False), now),
            )
            self._conn.commit()

    def get_preference_model(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.cursor()
            row = cur.execute("SELECT value_json FROM preferences WHERE key = 'personal_head_v1'").fetchone()
            if not row:
                return None
            return json.loads(row[0])

    def clear_all(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("DELETE FROM photos")
            cur.execute("DELETE FROM op_log")
            cur.execute("DELETE FROM preferences")
            self._conn.commit()

"""
Comprehensive unit & integration tests for PhotoRank AI v2.0 backend:
  - Cross-batch score comparability (no per-batch RRF distortion)
  - SigLIP2 + Apple Vision + MediaPipe FaceLandmarker scoring
  - SQLite CatalogDB + semantic vector search + atomic Undo
  - Constraint culling (target_count, defect filtering, burst dedup, MMR diversity)
  - Tier 0 full-res deterministic portrait retouching & face-lock compositing
  - Standard Adobe XMP Sidecar export
  - FastAPI v1-compatible and v2 endpoints
"""
from __future__ import annotations

import io
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from catalog_db import CatalogDB
from image_io import load_image_from_bytes
from retouch_tier0 import Tier0RetouchParams, composite_with_face_lock, retouch_portrait_tier0
from scorer import CombinedScorer, cluster_bursts, plan_smart_cull
from xmp_exporter import build_xmp_xml, score_to_star_rating, write_xmp_for_photos


def create_test_image(width=320, height=320, color="blue") -> Image.Image:
    return Image.new("RGB", (width, height), color)


def create_sharp_pattern_image(width=320, height=320) -> Image.Image:
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    for y in range(height):
        for x in range(width):
            checker = 40 if ((x // 16 + y // 16) % 2 == 0) else 0
            arr[y, x] = [
                min(255, int(180 * x / width) + checker),
                min(255, int(180 * y / height) + checker),
                min(255, int(110 + 60 * np.sin(x / 18.0)) + checker),
            ]
    return Image.fromarray(arr)


def image_to_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


@pytest.fixture(scope="module")
def shared_scorer():
    return CombinedScorer()


class TestScorerV2:
    def test_single_and_batch_scores_are_cross_batch_comparable(self, shared_scorer):
        """A photo MUST get the exact same score whether scored alone or inside any batch (fixes v1 RRF distortion)."""
        img_a = create_sharp_pattern_image()
        img_b = create_test_image(color="black")

        single_res = shared_scorer.score(img_a, lang="en")
        batch_res = shared_scorer.score_batch([("a", img_a), ("b", img_b)], lang="en")

        assert len(batch_res) == 2
        assert batch_res[0]["file_id"] == "a"
        assert abs(batch_res[0]["score"] - single_res["score"]) < 0.01
        assert 0.0 <= batch_res[0]["score"] <= 100.0
        assert "tech_score" in batch_res[0]
        assert "aes_score" in batch_res[0]
        assert "flags" in batch_res[0]
        assert len(batch_res[0]["clip_embedding"]) >= 512

    def test_bilingual_reason_generation(self, shared_scorer):
        img = create_sharp_pattern_image()
        res_zh = shared_scorer.score(img, lang="zh")
        res_en = shared_scorer.score(img, lang="en")
        assert "综合" in res_zh["reason"]
        assert "Score" in res_en["reason"]

    def test_dark_blurry_image_flagged_as_defective(self, shared_scorer):
        dark = create_test_image(color=(2, 2, 2))
        res = shared_scorer.score(dark, lang="en")
        assert "underexposed" in res["flags"]
        assert "blurry" in res["flags"]
        assert res["score"] < 40.0

    def test_real_sample_image_if_present(self, shared_scorer):
        sample = Path(__file__).parent.parent / "test_images" / "sample.jpg"
        if sample.is_file():
            img = Image.open(sample).convert("RGB")
            res = shared_scorer.score(img, lang="zh")
            assert 0.0 <= res["score"] <= 100.0
            assert len(res["clip_embedding"]) >= 512


class TestCatalogDBAndUndo:
    def test_upsert_semantic_rank_and_undo(self):
        db = CatalogDB(":memory:")
        db.upsert_photos(
            [
                {
                    "id": "p1",
                    "name": "img1.jpg",
                    "file_path": "/tmp/img1.jpg",
                    "score": 88.0,
                    "tech_score": 85.0,
                    "aes_score": 90.0,
                    "face_count": 1,
                    "smile_score": 0.72,
                    "flags": [],
                    "embedding": [1.0, 0.0, 0.0, 0.0],
                },
                {
                    "id": "p2",
                    "name": "img2.jpg",
                    "file_path": "/tmp/img2.jpg",
                    "score": 42.0,
                    "tech_score": 60.0,
                    "aes_score": 70.0,
                    "face_count": 1,
                    "eye_blink_score": 0.85,
                    "flags": ["eyes_closed"],
                    "embedding": [0.0, 1.0, 0.0, 0.0],
                },
            ]
        )

        # Exclude closed eyes
        clean = db.list_photos(exclude_flags=["eyes_closed"])
        assert [p["id"] for p in clean] == ["p1"]

        # Semantic search ranks p1 first for [1, 0, 0, 0]
        ranked = db.semantic_rank(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32))
        assert ranked[0]["id"] == "p1"
        assert ranked[0]["semantic_similarity"] == pytest.approx(1.0, abs=1e-3)

        # Apply cull decision & undo atomically
        applied = db.apply_updates_with_undo(
            action="cull_apply",
            summary="Pick p1, reject p2",
            updates=[
                {"id": "p1", "pick_status": "picked", "rating": 5},
                {"id": "p2", "pick_status": "rejected", "rating": 1},
            ],
        )
        assert applied == 2
        assert db.get_summary_stats()["picked"] == 1
        assert db.get_summary_stats()["rejected"] == 1

        undone = db.undo_last()
        assert undone is not None
        assert undone["reverted_action"] == "cull_apply"
        assert db.get_summary_stats()["picked"] == 0
        assert db.get_summary_stats()["rejected"] == 0
        db.close()


class TestSmartCullingAndMMR:
    def test_target_count_defect_filter_and_burst_dedup(self):
        photos = [
            {"id": "a1", "score": 90.0, "flags": [], "embedding": [1.0, 0.0, 0.0]},
            {"id": "a2", "score": 88.0, "flags": [], "embedding": [0.99, 0.05, 0.0]},  # Burst dup of a1
            {"id": "b1", "score": 82.0, "flags": [], "embedding": [0.0, 1.0, 0.0]},
            {"id": "c1", "score": 78.0, "flags": [], "embedding": [0.0, 0.0, 1.0]},
            {"id": "bad", "score": 95.0, "flags": ["eyes_closed"], "embedding": [0.5, 0.5, 0.0]},
        ]
        plan = plan_smart_cull(photos, target_count=2, dedupe_bursts=True, burst_threshold=0.92)
        assert "bad" in plan["rejected_ids"]
        assert plan["rejection_breakdown"]["eyes_closed"] == 1
        assert plan["rejection_breakdown"]["burst_duplicate"] == 1
        assert plan["picked_count"] == 2
        assert "a1" in plan["picked_ids"]
        assert "a2" not in plan["picked_ids"]
        # Close tie between a1 (90) and a2 (88) should be surfaced for human review
        assert len(plan["needs_review_groups"]) == 1


class TestTier0RetouchAndXMP:
    def test_tier0_preserves_full_resolution(self):
        img = create_sharp_pattern_image(640, 480)
        out, meta = retouch_portrait_tier0(img, face_landmarks_list=[], params=Tier0RetouchParams())
        assert out.size == (640, 480)
        assert meta["identity_preserved"] is True

    def test_composite_with_face_lock_preserves_original_resolution(self):
        orig = create_sharp_pattern_image(800, 600)
        small_edit = create_test_image(256, 192, color="green")
        merged = composite_with_face_lock(orig, small_edit, face_landmarks_list=[], protect_faces=True)
        assert merged.size == (800, 600)

    def test_xmp_sidecar_export(self, tmp_path: Path):
        photo_file = tmp_path / "DSC0001.ARW"
        photo_file.write_bytes(b"fake-raw")
        res = write_xmp_for_photos(
            [
                {
                    "id": "p1",
                    "name": "DSC0001.ARW",
                    "file_path": str(photo_file),
                    "score": 91.2,
                    "pick_status": "picked",
                    "flags": [],
                    "reason": "Sharp eyes & warm golden hour",
                }
            ]
        )
        assert res["written_count"] == 1
        xmp_path = tmp_path / "DSC0001.xmp"
        assert xmp_path.is_file()
        xml = xmp_path.read_text(encoding="utf-8")
        assert 'xmp:Rating="5"' in xml
        assert 'xmp:Label="Green"' in xml
        assert "Sharp eyes" in xml
        assert score_to_star_rating(92.0) == 5
        assert "PhotoRank AI 2.0" in build_xmp_xml(rating=4, label="Green")


@pytest.fixture
def api_client(shared_scorer, tmp_path: Path):
    from httpx import ASGITransport, AsyncClient
    import server as server_module

    server_module.scorer = shared_scorer
    server_module.catalog = CatalogDB(str(tmp_path / "test_catalog.db"))
    transport = ASGITransport(app=server_module.app)
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_v2_end_to_end_api(api_client, tmp_path: Path):
    img1 = image_to_bytes(create_sharp_pattern_image())
    img2 = image_to_bytes(create_test_image(color="black"))

    async with api_client as c:
        # 1. Health
        h = await c.get("/health")
        assert h.status_code == 200
        assert h.json()["version"] == "2.0.0"

        # 2. Score batch (persists to SQLite catalog automatically)
        resp = await c.post(
            "/api/score",
            files=[
                ("files", ("good.jpg", img1, "image/jpeg")),
                ("files", ("dark.jpg", img2, "image/jpeg")),
            ],
            data={"file_ids": ["p-good", "p-dark"], "lang": "zh"},
        )
        assert resp.status_code == 200
        results = resp.json()["results"]
        assert len(results) == 2
        assert "综合" in results[0]["reason"]

        # 3. Semantic search
        s_resp = await c.post("/api/v2/catalog/search", json={"query": "bright colorful pattern", "min_similarity": -1.0})
        assert s_resp.status_code == 200
        assert s_resp.json()["count"] >= 1

        # 4. Cull plan + apply + undo
        plan_resp = await c.post("/api/v2/cull/plan", json={"target_count": 1})
        assert plan_resp.status_code == 200
        plan = plan_resp.json()
        assert plan["picked_count"] == 1

        apply_resp = await c.post(
            "/api/v2/cull/apply",
            json={"picked_ids": plan["picked_ids"], "rejected_ids": plan["rejected_ids"]},
        )
        assert apply_resp.status_code == 200
        assert apply_resp.json()["stats"]["picked"] == 1

        undo_resp = await c.post("/api/v2/history/undo")
        assert undo_resp.status_code == 200
        assert undo_resp.json()["undone"] is True
        assert undo_resp.json()["stats"]["picked"] == 0

        # 5. Tier 0 local portrait retouch
        r0 = await c.post("/api/v2/retouch/tier0", files={"file": ("good.jpg", img1, "image/jpeg")})
        assert r0.status_code == 200
        assert r0.headers["content-type"] == "image/jpeg"
        assert len(r0.content) > 1000

        # 6. XMP Export to temp dir
        xmp_resp = await c.post(
            "/api/v2/export/xmp",
            json={"output_dir": str(tmp_path / "xmp_out")},
        )
        assert xmp_resp.status_code == 200
        assert xmp_resp.json()["written_count"] == 2


class TestPreferenceLearnerAndMCP:
    def test_ridge_preference_flywheel_learns_user_taste(self):
        from preference_learner import apply_preference_rerank, train_preference_head

        # User prefers [1, 0, 0, 0] warm portraits over [0, 1, 0, 0] dark shots
        photos = [
            {"id": "p1", "score": 70.0, "pick_status": "picked", "rating": 5, "flags": [], "embedding": [1.0, 0.0, 0.0, 0.0]},
            {"id": "p2", "score": 72.0, "pick_status": "picked", "rating": 4, "flags": [], "embedding": [0.95, 0.1, 0.0, 0.0]},
            {"id": "n1", "score": 75.0, "pick_status": "rejected", "rating": 1, "flags": [], "embedding": [0.0, 1.0, 0.0, 0.0]},
            {"id": "n2", "score": 74.0, "pick_status": "rejected", "rating": 1, "flags": [], "embedding": [0.1, 0.95, 0.0, 0.0]},
            {"id": "u_good", "score": 70.0, "pick_status": "unflagged", "rating": 0, "flags": [], "embedding": [0.98, 0.05, 0.0, 0.0]},
            {"id": "u_bad", "score": 70.0, "pick_status": "unflagged", "rating": 0, "flags": [], "embedding": [0.05, 0.98, 0.0, 0.0]},
        ]
        trained = train_preference_head(photos)
        assert trained["trained"] is True
        assert trained["train_accuracy"] == 1.0

        reranked = apply_preference_rerank(photos, trained["weights"], trained["bias"])
        by_id = {r["id"]: r for r in reranked}
        assert by_id["u_good"]["personalized_score"] > by_id["u_bad"]["personalized_score"]
        assert by_id["u_good"]["preference_delta"] > 0
        assert by_id["u_bad"]["preference_delta"] < 0

    def test_mcp_stdio_server_protocol(self, tmp_path: Path):
        import json
        import subprocess
        import sys

        mcp_script = Path(__file__).parent / "mcp_server.py"
        env = dict(os.environ)
        env["PHOTORANK_CATALOG_DB"] = str(tmp_path / "mcp_test.db")

        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "photorank_status", "arguments": {}}},
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(mcp_script)],
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        assert proc.returncode == 0, proc.stderr
        lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        assert len(lines) == 3
        assert lines[0]["result"]["serverInfo"]["name"] == "photorank-ai-mcp"
        tool_names = [t["name"] for t in lines[1]["result"]["tools"]]
        assert "photorank_cull_plan" in tool_names
        assert "photorank_retouch_tier0" in tool_names
        assert "photorank_export_xmp" in tool_names
        status_payload = json.loads(lines[2]["result"]["content"][0]["text"])
        assert status_payload["catalog"]["total"] == 0

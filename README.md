# PhotoRank AI v2.0 📸

[📖 简体中文文档 (Chinese Readme)](README_zh.md)

**Intent-Driven Local-First AI Photo Culling, Retouching & Delivery Workspace**

PhotoRank AI v2.0 combines a **private local vision engine** (SigLIP2 + MediaPipe blink/eye-focus + Apple Vision native aesthetics + SQLite vector catalog) with a **Minimal Visual Canvas + Floating Chat Harness** powered by **Google Gemini 4 Neon**, **Nano Banana 3**, and an optional local **ComfyUI** plugin.

![screenshot](docs/landing.png)

---

## ✨ What's New in v2.0

### 🎯 Local Visual Culling Engine v2 (Cross-Batch Calibrated · Native RAW)
- **Native RAW Fast Ingestion** — `rawpy` extracts embedded JPEG previews (10× faster than full decode) across CR2, CR3, NEF, ARW, DNG, RAF, ORF, RW2.
- **Globally Calibrated Scoring** — Replaces v1's per-batch RRF with cross-batch comparable scores powered by **SigLIP2** (`google/siglip2-base-patch16-224`), **macOS Apple Vision Aesthetics** (`VNCalculateImageAestheticsScoresRequest`), and **OpenCV** technical quality metrics.
- **Blink & Eye-Focus Detection** — **MediaPipe FaceLandmarker** (478 landmarks + ARKit blendshapes) detects closed eyes, natural smiles, face boxes, and localized eye sharpness.
- **Scene-Quota & MMR Diversity Culling** — Hit exact delivery targets (e.g., *"pick top 30% without blinks or burst duplicates"*) with non-destructive preview plans and atomic `Undo`.
- **Personal Aesthetic Flywheel** — Learns your taste locally via L2-regularized Ridge Regression on SigLIP2 embeddings from your `P` / `X` / `1–5★` history.
- **Adobe XMP Sidecar Export** — Writes standard `.xmp` sidecars (ratings, Green/Red labels, AI notes) for seamless handoff to **Lightroom Classic** & **Capture One**.

### 💬 Minimal Canvas + Floating Chat Harness
- **Chat-First, Never Chat-Only** — Full-screen photo canvas remains the single source of truth with classic photographer shortcuts (`P` Pick · `X` Reject · `1–5` Stars · `Cmd+K` AI Chat · `Cmd+Z` Undo).
- **Zero-Cost Fast Router + Gemini 4 Neon Planner** — Common commands execute locally in milliseconds at zero token cost; complex free-form intents route through **`gemini-4-neon`** (`@google/genai`, configurable `ThinkingLevel`).
- **4 Rich Interactive Cards** — Cull Plan & Quota Slider · Burst Micro-Expression Comparison · Cloud Retouch Confirmation · One-Click Undo.
- **Standard MCP Server (`backend/mcp_server.py`)** — Expose the entire local culling, semantic search, Tier 0 retouch, and XMP engine to any MCP host (Antigravity, Claude Code, Codex CLI, OpenCode, Goose).

### 🪄 Three-Tier Portrait & Background Retouching
| Tier | Engine | Best For | Key Guarantee |
|------|--------|----------|---------------|
| **Tier 0 (Default)** | Local OpenCV + MediaPipe FaceParse | Skin smoothing, blemish D&B, tone evening, eye clarity | **Free · Full-resolution (45MP+) · 100% zero face drift · real pore texture preserved** |
| **Tier 1** | **Google Nano Banana 3** (`gemini-nano-banana-3`) / Qwen | Bystander/distraction removal, background cleanup, **4K Upscale** | **Face-Lock Composite** preserves original facial pixels & megapixels |
| **Portrait + Bg Combo** | Tier 0 + Tier 1 | One-click magazine portrait + clean background | Retouches face locally first, then cleans background with locked face |
| **Tier 2 (Optional)** | Local **ComfyUI** (`:8188`) | **IC-Light** directional sunset/studio relighting | Strictly optional plugin — never bundled in the app installer |

---

## 🚀 Getting Started

### 1. Clone & Install Frontend
```bash
git clone https://github.com/Shadyupup/PhotoRankAI.git
cd PhotoRankAI
npm install
```

### 2. Set Up Python 3.12 Backend
```bash
python3.12 -m venv backend/venv
backend/venv/bin/pip install -r backend/requirements.txt
```

### 3. Run Both Frontend & Backend
```bash
# Web mode (http://localhost:5173 + backend http://127.0.0.1:8100)
npm run dev:all

# Desktop app (Electron)
npm run backend:dev   # Terminal 1
npm run electron:dev  # Terminal 2
```

### 4. (Optional) API Keys & Local ComfyUI
- **Local scoring, semantic search, Tier 0 portrait retouch, personal taste training, and XMP export require NO API key.**
- Open ⚙️ **Settings** in the app to configure:
  - **Gemini API Key** (unlocks `gemini-4-neon` complex chat planning & `gemini-nano-banana-3` background editing / 4K upscale)
  - **DashScope API Key** (optional Alibaba Qwen provider)
  - **Local ComfyUI URL** (default `http://127.0.0.1:8188`, with built-in IC-Light node probe)

---

## 🔌 Connecting External AI Agents via MCP

Add PhotoRank AI v2 to any MCP-compatible host (Antigravity, Claude Code, Codex, Goose, OpenCode):

```json
{
  "mcpServers": {
    "photorank-ai": {
      "command": "/path/to/PhotoRankAI/backend/venv/bin/python",
      "args": ["/path/to/PhotoRankAI/backend/mcp_server.py"]
    }
  }
}
```

Exposed tools: `photorank_status`, `photorank_import_and_score`, `photorank_search`, `photorank_cull_plan`, `photorank_cull_apply`, `photorank_undo`, `photorank_train_preferences`, `photorank_retouch_tier0`, `photorank_comfyui_relight`, `photorank_export_xmp`.

---

## 📦 Standalone macOS Packaging (`.app` / `.dmg`)

```bash
npm run package:mac
```
Uses `PyInstaller --onedir` (fast cold start) + `electron-builder` to output a standalone Apple Silicon `.dmg` in `release/`. Vision weights lazy-download on first launch to keep the installer lean.

---

## 🧪 Tests

```bash
# Frontend (TypeScript + Vite + Vitest)
npm run build && npx vitest run

# Backend (SigLIP2 + MediaPipe + Tier 0 + SQLite + Preference Learner + MCP + XMP)
cd backend && ./venv/bin/pytest test_scorer.py -v
```

---

## 📄 License

[MIT](LICENSE) © 2026 PhotoRank AI

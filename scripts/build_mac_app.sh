#!/usr/bin/env bash
# PhotoRank AI v2.0 — Standalone macOS (.app / .dmg) Build Pipeline
# Compiles the Python v2 FastAPI backend with PyInstaller (--onedir for instant startup),
# builds the React/Vite bundle, and packages a self-contained Electron macOS app.
# Note: SigLIP2 & MediaPipe weights lazy-download to ~/.cache on first launch to keep DMG lean.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
VENV_PY="$BACKEND_DIR/venv/bin/python"
VENV_PIP="$BACKEND_DIR/venv/bin/pip"

echo "==> [1/4] Checking Python 3.12 virtualenv..."
if [[ ! -x "$VENV_PY" ]]; then
  echo "ERROR: $VENV_PY not found. Run: python3.12 -m venv backend/venv && backend/venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi

if ! "$VENV_PY" -c "import PyInstaller" 2>/dev/null; then
  echo "==> Installing PyInstaller into backend/venv..."
  "$VENV_PIP" install pyinstaller
fi

echo "==> [2/4] Compiling Python v2 backend sidecar (PyInstaller --onedir)..."
cd "$BACKEND_DIR"
rm -rf build dist
"$VENV_PY" -m PyInstaller \
  --noconfirm \
  --onedir \
  --name photorank-server \
  --hidden-import uvicorn.logging \
  --hidden-import uvicorn.loops \
  --hidden-import uvicorn.loops.auto \
  --hidden-import uvicorn.protocols \
  --hidden-import uvicorn.protocols.http \
  --hidden-import uvicorn.protocols.http.auto \
  --hidden-import uvicorn.lifespan \
  --hidden-import uvicorn.lifespan.on \
  --hidden-import rawpy \
  --hidden-import mediapipe \
  --hidden-import sentencepiece \
  --hidden-import huggingface_hub \
  --collect-binaries rawpy \
  --collect-binaries torchvision \
  --collect-submodules torchvision \
  --collect-submodules mediapipe \
  --collect-binaries mediapipe \
  --collect-data mediapipe \
  --collect-all kernels \
  --copy-metadata kernels \
  --collect-data tokenizers \
  --collect-submodules Vision \
  --collect-binaries Vision \
  --collect-submodules Quartz \
  --collect-binaries Quartz \
  --collect-submodules Foundation \
  --collect-binaries Foundation \
  --collect-submodules CoreFoundation \
  --collect-binaries CoreFoundation \
  --collect-submodules objc \
  --collect-binaries objc \
  --collect-submodules transformers.models.siglip2 \
  --collect-submodules transformers.models.siglip \
  --collect-submodules transformers.models.clip \
  --collect-submodules transformers.models.auto \
  --collect-submodules transformers.models.gemma \
  --collect-data transformers \
  --copy-metadata torch \
  --copy-metadata torchvision \
  --copy-metadata transformers \
  --copy-metadata tokenizers \
  --copy-metadata huggingface-hub \
  --copy-metadata safetensors \
  --copy-metadata regex \
  --copy-metadata httpx \
  --copy-metadata tqdm \
  --copy-metadata packaging \
  --copy-metadata filelock \
  --copy-metadata numpy \
  server.py

echo "==> [3/4] Building React + TypeScript frontend..."
cd "$ROOT_DIR"
npm run build

echo "==> [4/4] Packaging standalone macOS .app & .dmg via electron-builder..."
npx electron-builder --mac --arm64

echo ""
echo "✅ Build complete! Standalone artifacts are in: $ROOT_DIR/release"
ls -lh "$ROOT_DIR/release"

# PhotoRank AI v2.0 📸

[🌍 Read this in English](README.md)

**意图驱动的本地优先 AI 摄影选片、人景分修与交付工作台**

PhotoRank AI v2.0 将**隐私优先的本地视觉引擎**（SigLIP2 + MediaPipe 闭眼/眼部对焦检测 + Apple Vision 原生美学 + SQLite 向量库）与 **极简视觉画布 + 底部悬浮 Chat Harness** 融为一体，全面接入 **Google Gemini 4 Neon**、**Nano Banana 3** 及可选本地 **ComfyUI** 插件。

![screenshot](docs/landing.png)

---

## ✨ v2.0 全新特性

### 🎯 本地视觉选片引擎 v2（跨批可比 · 原生支持 RAW）
- **原生 RAW 极速预览** — 通过 `rawpy` 优先提取内嵌 JPEG 预览（提速 10×+），原生支持 CR2 / CR3 / NEF / ARW / DNG / RAF / ORF / RW2。
- **跨批可比全局评分** — 彻底取代 v1 的未训练 NIMA 与批内 RRF 失真，结合 **SigLIP2**（`google/siglip2-base-patch16-224`）、**macOS Apple Vision 原生美学分**（零体积自动识别截图/非摄影废图）与 **OpenCV** 技术质量评估。
- **闭眼与眼部对焦检测** — **MediaPipe FaceLandmarker**（478 点人脸网格 + ARKit 表情系数）自动识别闭眼、微笑度、人脸框与眼区局部锐度。
- **目标张数配额 + MMR 多样性选片** — 支持一句话“选出前 30% 去掉闭眼与重复连拍”，先出非破坏性预览方案，支持一键 `Cmd+Z` 原子撤销。
- **本地个人审美偏好飞轮** — 基于你的 `P` 入选 / `X` 淘汰 / `1–5★` 历史，在 768 维 SigLIP2 嵌入上本地毫秒级训练正则化岭回归模型，越用越懂你的审美。
- **标准 Adobe XMP 导出** — 非破坏性生成 `.xmp` 附属文件（星级、绿/红颜色标签、AI 评语），无缝衔接 **Lightroom Classic** 与 **Capture One**。

### 💬 极简画布 + 底部悬浮 Chat Harness
- **Chat-First，但绝不 Chat-Only** — 全屏照片网格是唯一状态主体，完整保留摄影师肌肉记忆快捷键（`P` 入选 · `X` 淘汰 · `1–5` 星标 · `Cmd+K` 唤起 AI · `Cmd+Z` 撤销）。
- **零延迟本地直通 + Gemini 4 Neon 编排** — 常规选片/筛闭眼/磨皮/导出 XMP/多步组合指令零 Token 本地秒执行；复杂自然语言意图交由 **`gemini-4-neon`**（`@google/genai` 分级思考）规划。
- **4 类结构化富交互卡片** — 选片计划与目标张数滑块卡 · 连拍人脸微表情并排对比卡 · 云端精修确认卡 · 一键撤销条。
- **开放标准 MCP Server (`backend/mcp_server.py`)** — 可直接接入 Antigravity、Claude Code、Codex CLI、OpenCode、Goose，让任意外部 Agent 一句话驱动你的本地图库。

### 🪄 人景分离三层一键美图（含 ComfyUI 可选插件）
| 层级 | 执行引擎 | 擅长任务 | 核心保障 |
|------|----------|----------|----------|
| **Tier 0（默认）** | 本地 OpenCV + MediaPipe 人脸解析 | 高低频磨皮、局部去瑕（D&B）、匀肤色去红、眼神提亮（含可折叠微调滑块） | **本地免费 · 全分辨率（45MP 无损）· 100% 不改脸 · 保留真实毛孔质感** |
| **Tier 1** | **Google Nano Banana 3** (`gemini-nano-banana-3`) / 千问 | 去路人、去杂物、背景清理、**保构图 4K 放大** | 经后端 **人脸像素锁定融合** 无损贴回全分辨率原图，五官零漂移 |
| **人景分修组合** | Tier 0 + Tier 1 | 一键人物保毛孔精修 + 背景智能清理 | 先本地无损修人，再云端修景并锁脸融合 |
| **Tier 2（可选）** | 本地 **ComfyUI** (`:8188`) | **IC-Light** 戏剧化日落/影棚重打光 | 纯可选插件，绝不打进安装包，设置中一键探测连接 |

---

## 🚀 快速开始

### 1. 克隆并安装前端依赖
```bash
git clone https://github.com/Shadyupup/PhotoRankAI.git
cd PhotoRankAI
npm install
```

### 2. 配置 Python 3.12 虚拟环境
```bash
python3.12 -m venv backend/venv
backend/venv/bin/pip install -r backend/requirements.txt
```

### 3. 一键启动前后端
```bash
# 网页开发模式（前端 http://localhost:5173 + 后端 http://127.0.0.1:8100）
npm run dev:all

# Electron 桌面客户端
npm run backend:dev   # 终端 1
npm run electron:dev  # 终端 2
```

### 4. （可选）配置 API Key 与本地 ComfyUI
- **本地选片、语义搜索、Tier 0 保毛孔人像精修、个人审美训练、导出 XMP 均无需任何 API Key。**
- 点击右上角 ⚙️ **设置** 可按需配置：
  - **Gemini API Key**（解锁 `gemini-4-neon` 复杂编排与 `gemini-nano-banana-3` 背景清理 / 4K 放大）
  - **DashScope API Key**（可选切换阿里千问图像编辑）
  - **本地 ComfyUI 地址**（默认 `http://127.0.0.1:8188`，内置 `IC-Light` 节点连通检测）

---

## 🔌 通过 MCP 接入外部 Agent

在 Antigravity、Claude Code、Codex CLI、OpenCode 或 Goose 中配置：

```json
{
  "mcpServers": {
    "photorank-ai": {
      "command": "/你的路径/PhotoRankAI/backend/venv/bin/python",
      "args": ["/你的路径/PhotoRankAI/backend/mcp_server.py"]
    }
  }
}
```

暴露的 10 个意图级工具：`photorank_status`, `photorank_import_and_score`, `photorank_search`, `photorank_cull_plan`, `photorank_cull_apply`, `photorank_undo`, `photorank_train_preferences`, `photorank_retouch_tier0`, `photorank_comfyui_relight`, `photorank_export_xmp`。

---

## 📦 打包商业化开箱即用 Mac 安装包（`.app` / `.dmg`）

```bash
npm run package:mac
```
脚本会自动使用 `PyInstaller --onedir` 编译 Python 后端并由 `electron-builder` 打包为 Apple Silicon 独立 `.dmg`（输出至 `release/`；轻量视觉模型在用户首次启动时自动按需懒下载至 `~/.cache`，保持安装包精简）。

---

## 🧪 运行测试

```bash
# 前端（TypeScript 编译 + Vite 构建 + Vitest 单元测试）
npm run build && npx vitest run

# 后端（SigLIP2 + MediaPipe + Tier 0 + SQLite + 偏好学习 + MCP + XMP）
cd backend && ./venv/bin/pytest test_scorer.py -v
```

---

## 📄 许可协议

[MIT](LICENSE) © 2026 PhotoRank AI

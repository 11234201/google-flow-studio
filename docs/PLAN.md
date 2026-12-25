# Google Flow Studio 实施方案（v1）

> **定位**：基于你现有的 **Google Flow**（`flow.google`）与 **Google Flow Music**（`flowmusic.google`）网页订阅额度，打造一个本地化、可断点续跑、支持角色与画风一致性的 **“图 + 视 + 音 + 成片”** 全链路工作流引擎，并通过 **Antigravity 全局插件（Skill + MCP Server）** 与 **本地 HTTP REST API** 让其他任意项目直接调用。

---

## 一、开源实现调研与场景覆盖分析

在动手自建之前，调研了社区目前最成熟的一批 Google Flow / Flow Music 开源自动化项目：

| 开源项目 | 覆盖平台 | 核心技术 | 已覆盖能力 | 主要缺口 |
| :--- | :--- | :--- | :--- | :--- |
| **`ffroliva/gflow-cli`** | Google Flow (`flow.google`) | Python + Playwright / Chrome 会话 + 内置 MCP / HTTP (`gflow serve`) | 文生图 / 批量图 / 放大（Nano Banana/Imagen）、文生视频 / 图生视频 / 视频延长（Veo 3.1/Omni）、**角色库 `@Name` 锁脸**、场景拼接（`gflow scene`）、`movie.toml` 多镜头流水线（`gflow movie`）、本地 Edge TTS 配音 | **未集成 Google Flow Music 原生配乐**；偏向 CLI 个人使用，缺少面向跨项目服务的统一异步 REST 任务中心与复杂混音 Ducking 模板 |
| **`ByteLandTechnology/flow-music-mcp`** | Google Flow Music (`flowmusic.google`) | Chrome CDP + MCP Server | 通过已登录 Chrome 生成完整歌曲/纯音乐（Lyria）、歌词控制、分轨（Stems）、下载管理、单任务队列保护 | 仅覆盖音乐，无图/视频/成片编排 |
| **`jonahmarc/google-ai-flow`** | Google Flow | FastAPI + Playwright CDP (`--remote-debugging-port`) | 本地常驻 Chrome Profile 复用登录态、FastAPI 异步触发生成 | 功能较基础，无角色一致性与音画后期 |
| **`miyakejima/google-flow-mcp`** | Google Flow | Playwright / Chromium + MCP | 多账号会话管理、高清放大、工作区边界校验、Agent 调用 | 无 Flow Music 与成片合成 |

### 开源实现 + 完整工作流可覆盖的 6 大典型场景

既然你暂时还没限定具体业务方向，这套架构按“**通用素材原子能力 + 场景模板**”设计，后续做任何项目都能直接套用：

1. **单素材按需生成（原子模式）**：在其他项目开发或内容创作中，随手生成封面图、插画、角色立绘、单段 B-roll 空镜视频、背景纯音乐或旁白音频。
2. **多镜头短片 / 漫剧 / 动画短剧**：通过 `storyboard.yaml` 定义角色卡与分镜表，自动锁脸生成关键帧 -> 图生视频 -> 生成角色旁白与 Flow Music 配乐 -> FFmpeg 自动剪辑加字幕出成片。
3. **音乐 MV / 氛围视频**：先用 Flow Music 生成原创歌曲与节奏风格 -> 按段落生成视觉一致的分镜与 Veo 动态镜头 -> 音画合片输出。
4. **产品展示 / 电商宣传短片**：输入产品实拍图作为参考 -> 生成多场景海报图 -> 图生运镜视频 -> 自动叠加广告口播配音与背景音乐。
5. **独立游戏 / 应用资产管线**：固定画风前缀（Style Preset）与角色设定，批量生成人物立绘、过场 CG、场景 BGM 并直接落盘到目标项目的 `assets/` 目录。
6. **自动化内容工作流对接（n8n / Dify / 自研脚本）**：通过本地 HTTP API 将媒体生成接入定时任务或外部应用后端。

---

## 二、总体架构设计

采用 **“复用成熟开源内核 + 自建统一编排与服务层”** 策略，避免从零硬扛 Google Flow 网页 DOM 频繁变动：

```text
                       其他项目调用入口（双入口）
        ┌──────────────────────────┴──────────────────────────┐
        ▼                                                     ▼
[Antigravity 全局插件]                              [本地 HTTP REST API]
 Skill + MCP Server (stdio)                         FastAPI (:8765 + Swagger)
 (跨项目对话直接调用)                                (前端/脚本/n8n/Dify 调用)
        └──────────────────────────┬──────────────────────────┘
                                   ▼
                 ┌───────────────────────────────────┐
                 │      Google Flow Studio Core      │
                 │  • Storyboard 声明式流水线引擎      │
                 │  • 角色与画风一致性注册表           │
                 │  • 单任务串行队列 & 异步状态机      │
                 │  • 缓存/断点续跑 (manifest.json)   │
                 │  • FFmpeg 后期合片 & 音频闪避       │
                 └──────┬──────────────┬──────┬──────┘
                        ▼              ▼      ▼
               [Flow Adapter]  [Music Adapter] [Voice Adapter]
               集成 gflow-cli   Flow Music CDP   Edge TTS (免Key)
               • 图像/放大       • BGM/歌曲生成    • 中文/多语旁白
               • Veo 视频/延长   • 分轨/下载       • 字幕时间轴(SRT)
               • 角色库 @Name
               • Scene 拼接
                        │              │
                        ▼              ▼
             [本地用户已登录的 Chrome 持久化 Profile]
             (复用 Google Flow / Flow Music 订阅积分)
```

### 认证与安全边界（重要原则）
- **完全合规的用户态会话**：首次使用时由你自己在可见的本地 Chrome 窗口登录 Google 账号（保存于本地隔离的 `chrome-profile/` 目录，已加入 `.gitignore`）。
- **串行队列防冲突**：同一时间仅向 Flow / Flow Music 提交一个浏览器生成任务，避免并发触发限流或状态错乱。
- **人工接管暂停机制**：如果 Google 弹出重新登录、二次验证或人机验证，任务自动置为 `WAITING_FOR_USER` 状态并提示你在可见浏览器窗口手动完成，**绝不做任何验证码绕过或反风控对抗**。

---

## 三、核心数据契约与接口设计

### 1. 声明式工作流（`storyboard.yaml`）
已在仓库预置完整模板：[templates/storyboard.example.yaml](../templates/storyboard.example.yaml)，核心包含 6 个区块：
- `project`：项目 ID、画幅（`16:9` / `9:16` / `1:1`）、分辨率、输出目录
- `style`：全局画风前缀与负向提示，确保全片视觉统一
- `characters`：角色列表（支持外部参考图，或自动生成定妆图并注册为 `@id`）
- `audio`：BGM（Flow Music）+ 旁白（Edge TTS，自动生成 `.srt` 字幕）+ 音量与闪避参数
- `scenes`：分镜数组（关联角色、首帧图提示词、运镜提示词、时长、旁白文案、转场）
- `assembly`：字幕烧录、保留中间素材、导出 `manifest.json`

### 2. 本地 HTTP REST API（`http://127.0.0.1:8765`）
- `GET /health`：检查服务、Chrome 会话、gflow-cli、FFmpeg 就绪状态
- `POST /api/v1/characters` / `GET /api/v1/characters`：创建/查询一致性角色库
- `POST /api/v1/generate/image`：文生图 / 参考图生成
- `POST /api/v1/generate/video`：文生视频 / 图生视频 / 视频延长
- `POST /api/v1/generate/music`：Google Flow Music 配乐/歌曲生成
- `POST /api/v1/generate/voice`：旁白配音 + SRT 字幕生成
- `POST /api/v1/pipelines/run`：提交 `storyboard.yaml` 或 JSON 启动全流程（支持指定 `resume_from` / `only_scenes` 局部重跑）
- `POST /api/v1/assemble`：独立调用 FFmpeg 音画合成
- `GET /api/v1/jobs/{job_id}`：查询任务进度、状态（`queued` / `running` / `waiting_for_user` / `completed` / `failed`）及产物路径

### 3. Antigravity MCP Server 工具集（前缀 `gfs_`）
注册到全局插件 `~/.gemini/config/plugins/google-flow-studio/` 后，在任意其他项目中可直接调用：
- `gfs_status`：检查登录态与依赖环境
- `gfs_create_character` / `gfs_list_characters`：管理角色一致性资产
- `gfs_generate_image` / `gfs_generate_video` / `gfs_generate_music` / `gfs_generate_voice`：原子生成
- `gfs_run_storyboard`：一键执行或续跑完整分镜流程
- `gfs_assemble_video`：将已有素材合成为最终成片
- `gfs_get_job`：查看异步任务与产物清单

---

## 四、本机环境检查与前置依赖

当前环境检测结果：
- ✅ **Git** `2.46.2`（已就绪）
- ✅ **Python** `3.14.0`（已就绪，建议使用独立 `.venv` 隔离依赖；若部分库对 3.14 尚无预编译 wheel，将按需兼容）
- ✅ **Node.js** `v24.12.0`（已就绪，可用于需要 Node 的 Flow Music CDP 适配）
- ⚠️ **FFmpeg** 未检测到（阶段 1 初始化环境时安装，或通过 `winget install Gyan.FFmpeg` / Python `imageio-ffmpeg` 提供）
- ⚠️ **`uv`** 未检测到（可选，用 `pip` 或自动安装 `uv` 均可）

---

## 五、分阶段实施与验证计划

> **存储规范**：所有项目文件、Python `.venv`、Playwright 浏览器目录（`PLAYWRIGHT_BROWSERS_PATH`）、依赖缓存、`.runtime/`（`chrome-profile/` 与 `gflow-home/`）以及生成的图片/视频/音频产物默认自包含在仓库根目录（或 `FLOW_STUDIO_ROOT`）内，避免污染系统盘。

### 阶段 1：环境底座 + 核心引擎 + Google Flow 图像/视频/角色打通
1. 创建 `.venv`，安装 `gflow-cli`、FastAPI、MCP SDK、Edge TTS、FFmpeg。
2. 编写 `core/`：配置加载、角色与画风注册表（`AssetRegistry`）、串行任务队列（`JobQueue`）、`manifest.json` 缓存与断点续跑机制。
3. 编写 `adapters/flow_adapter.py`：封装 `gflow-cli`（登录态检测、文生图、角色创建与 `@Name` 复用、图生视频、产物归档）。
4. **阶段验收**：完成一次 Google 账号登录自检，成功生成 1 个角色定妆图 + 1 张引用角色的分镜图 + 1 段 Veo 图生视频，验证二次执行命中缓存不重复扣积分。

### 阶段 2：Flow Music 音乐 + 配音字幕 + FFmpeg 全自动合片
1. 编写 `adapters/music_adapter.py`：基于本地 Chrome CDP 对接 `flowmusic.google`（生成纯音乐/歌曲、下载音频，遇验证自动暂停提示）。
2. 编写 `adapters/voice_adapter.py`：集成 Edge TTS，同时产出配音音频（`.mp3/.wav`）与精准字幕（`.srt`）。
3. 编写 `core/assembler.py`：基于 FFmpeg 实现视频拼接、淡入淡出转场、旁白触发 BGM 自动压低音量（sidechaincompress/ducking）、中文字幕烧录。
4. 编写 `core/pipeline.py`：串联 `storyboard.yaml` 5 阶段全流程并支持 `--only-scenes` 局部重生成。
5. **阶段验收**：跑通 `templates/storyboard.example.yaml` 端到端示例，产出带配乐、旁白与字幕的完整 MP4 及 `manifest.json`。

### 阶段 3：跨项目复用封装（HTTP API + MCP Server + 全局插件上线）
1. 编写 `api/server.py`（FastAPI REST API + OpenAPI 文档 + 启停脚本 `scripts/start_server.ps1`）。
2. 编写 `mcp/server.py`（stdio MCP Server，暴露全部 `gfs_*` 工具）。
3. 完善全局插件 `~/.gemini/config/plugins/google-flow-studio/`：加入 `mcp_config.json` 并更新 `SKILL.md` 调用指引，补充跨项目调用示例（Python / curl / n8n）。
4. **阶段验收**：
   - 运行单元测试（Mock Adapter 测流水线、缓存、队列、API 契约与 FFmpeg 命令组装）。
   - 启动本地 HTTP 服务验证 `/health` 与 `/docs`。
   - 验证其他项目通过 Antigravity 全局插件直接发现并调用本仓库能力。

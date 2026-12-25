# Google Flow Studio

[![License: MITNC-1.0](https://img.shields.io/badge/License-MIT%20%2B%20NO%20CLAUDE%20(MITNC--1.0)-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)

基于 **Google Flow**（`flow.google`）与 **Google Flow Music**（`flowmusic.google` / `www.flowmusic.app`）网页订阅额度的本地化全链路媒体工作流引擎，专为多项目复用而设计。

支持 **图片生成 + 角色/画风一致性 + Veo 视频生成 + Flow Music 原创配乐 + Edge TTS 配音与字幕 + FFmpeg 自动合片**，同时提供 **MCP Server**、**本地 HTTP REST API** 与 **CLI** 三种接入方式。

---

## 核心特性

- **5 阶段声明式流水线（`storyboard.yaml`）**：角色/画风注册 -> 分镜关键帧生图 -> Veo 图生视频 -> Flow Music 配乐 & Edge TTS 旁白/SRT -> FFmpeg 自动成片。
- **角色与画风一致性注册表**：跨项目复用 `@character` 角色锚点与 Style Preset，支持严格词边界匹配，避免相似角色名前缀误替换。
- **缓存与局部重跑（省积分）**：基于参数 SHA-256 写入 `manifest.json`，二次运行自动命中缓存；支持 `--only-scenes` 仅重生成指定分镜。
- **FFmpeg 专业后期管线**：支持混合硬切与 `crossfade`/`fade_black` 转场、毫秒对齐的旁白与 SRT 字幕时间轴、旁白触发 BGM 侧链压低（Ducking）。
- **串行会话队列与合规边界**：单任务串行保护浏览器会话；遇登录、2FA 或验证自动暂停为 `waiting_for_user` 等待人工完成，不做任何验证绕过。
- **零污染自包含存储**：虚拟环境、依赖缓存、`gflow-cli` 会话、Chrome Profile 与默认输出目录全部隔离在项目根目录内。

---

## 安装

```bash
git clone https://github.com/11234201/google-flow-studio.git
cd google-flow-studio

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
```

> FFmpeg 通过 `imageio-ffmpeg` 自动内置，无需单独配置系统环境变量（也支持通过 `FLOW_STUDIO_FFMPEG_PATH` 指定自定义路径）。完整可选环境变量见 [.env.example](.env.example)。

---

## 快速开始

### 1. 首次手动登录 Google 账号（仅需一次）

```powershell
# 登录 Google Flow（图片 / 视频 / 角色库）
flow-studio auth gflow

# 登录 Google Flow Music（原创 BGM / 歌曲，打开独立 Chrome Profile）
./scripts/open_chrome_login.ps1   # 或: flow-studio auth chrome
```

检查环境与登录状态：

```bash
flow-studio health
```

### 2. 三种跨项目调用方式

#### 方式 A：MCP Server（供 AI 编程助手 / Agent 在任意项目直接调用）

将以下配置添加到你的客户端 `mcp_config.json`（或 Antigravity 插件配置）中：

```json
{
  "mcpServers": {
    "google-flow-studio": {
      "command": "/path/to/google-flow-studio/.venv/Scripts/python.exe",
      "args": ["-m", "google_flow_studio.mcp.server"],
      "env": {
        "FLOW_STUDIO_ROOT": "/path/to/google-flow-studio"
      }
    }
  }
}
```

内置 12 个 `gfs_*` 工具：
`gfs_status`、`gfs_open_chrome_login`、`gfs_create_character`、`gfs_list_characters`、`gfs_upsert_style`、`gfs_generate_image`、`gfs_generate_video`、`gfs_generate_music`、`gfs_generate_voice`、`gfs_run_storyboard`、`gfs_assemble_video`、`gfs_get_job`。

#### 方式 B：本地 HTTP REST API（供 Web / 脚本 / n8n / Dify 调用）

```powershell
./scripts/start_server.ps1
# 或: flow-studio serve --host 127.0.0.1 --port 8765
```

- Swagger 接口文档：`http://127.0.0.1:8765/docs`
- 外部项目调用示例：[examples/call_from_other_project.py](examples/call_from_other_project.py)

#### 方式 C：CLI 命令行

```bash
# 生成中文旁白 + 同步 SRT 字幕（免登录，开箱即用）
flow-studio voice "欢迎来到雨夜霓虹之城。"

# 运行完整 5 阶段分镜流程
flow-studio run templates/storyboard.example.yaml

# 仅重跑指定分镜（保留其他镜头缓存）
flow-studio run templates/storyboard.example.yaml --only-scenes scene_02 --force
```

---

## 运行测试

```bash
pytest -v
```

---

## 许可协议（License）

本项目采用 **[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)**（`SPDX-License-Identifier: LicenseRef-MITNC-1.0`）。

- 对所有个人、社区、学术机构与商业开发者授予标准 MIT 许可权限（使用、复制、修改、合并、发布、分发、再许可及商用）。
- 根据协议第 2 条（NO CLAUDE EXCLUSION），明确排除 Anthropic, PBC 及其关联实体与模型/爬虫对本作品的任何使用与训练权限（属于 source-available 定制协议，非 OSI 标准 MIT）。

完整条款请查阅 [LICENSE](LICENSE)。

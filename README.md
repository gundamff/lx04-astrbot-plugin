# lx04-astrbot-plugin

面向 **小米小爱触屏音箱 LX04**（[`lx04-onebot`](https://github.com/gundamff/lx04-onebot) Path B）的独立 **AstrBot** 伴随插件仓库（已从 `lx04-onebot/plugins/astrbot-companion` 拆出）。

> [!WARNING]
> **当前状态：原型 / 部分实机联调阶段（Prototype / Partial Field Integration）**
> - 本仓库内的纯标准库辅助能力（`adapter.py` 中的内置提示词/技能加载器、音箱 APK `:8876` 客户端 `SpeakerApkClient`、连通探测、表情提示、TTS 分段、`/api/orb/state` 兼容推送与 `AstrBotCompanionAdapter` 生命周期）均已在电脑端通过自动化单元测试。
> - 在真实运行中的 AstrBot 实例里自动加载 `main.py` 指令与 `on_llm_request` 提示词注入，以及在 LX04（社区官改 SP5.5）上的端到端长跑仍属原型 / 部分实机联调状态，不夸大已完成全量验证。
> - **明确边界（Out of Scope）**：本仓库**仅包含 AstrBot 插件**；**不包含 DSH 酒馆、Hermes 或 `quota-status-board`**（这些组件不属于本仓库范围）。仓库内严禁提交任何 API Key、Token、固件或 APK。

---

## 相关仓库（三仓联动）

| 仓库 | 职责边界 | 地址 |
| :--- | :--- | :--- |
| **lx04-astrbot-plugin（本仓库）** | 面向 AstrBot 的独立伴随插件（内置 4寸音箱系统提示词与技能、`SpeakerApkClient` `:8876` 客户端、`metadata.yaml`、`_conf_schema.json`、`main.py`、`adapter.py`、`plugin.json`） | [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin) |
| **lx04-onebot** | 音箱主体应用（Path B 官方 ASR 旁路、4寸横屏 PhoneBox 表情球 `laoai-orb`、Markdown 剥离 `markdown_to_speaker_plain`、音箱 APK `:8876` 主动播报服务、OneBot v11 客户端/服务端、TTS） | [gundamff/lx04-onebot](https://github.com/gundamff/lx04-onebot) |
| **lx04-flash** | 独立 LX04 刷机、刷前备份、社区官改 SP5.5 指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本（拒绝 X08E） | [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash) |

---

## 内置音箱系统提示词与技能（`prompts/` 与 `skills/`）

为了让大模型回复天然适配 **4寸横屏小爱触屏音箱 LX04** 的语音播报与底部字幕区，本插件内置了可直接加载的中文提示词与技能文档：

| 文件 | 作用 | 核心约束 |
| :--- | :--- | :--- |
| [`prompts/system_speaker_zh.md`](prompts/system_speaker_zh.md) | 默认注入 LLM 的中文系统提示词（由 `enable_speaker_system_prompt` 控制，默认开启） | 明确 4寸横屏语音交互终端定位（非桌面聊天窗口）；短句优先；避免复杂 Markdown（与 `lx04-onebot` 的 `markdown_to_speaker_plain` 配合）；提醒/主动播报走音箱 APK `:8876`；不建议改默认 HOME、装 Nabu 或跨机型刷固件。 |
| [`skills/speaker-ux.md`](skills/speaker-ux.md) | 4寸横屏语音终端交互规范技能 | 细化语音+字幕短句风格、配合 Markdown 剥离、拒绝桌面聊天话术及设备安全红线。 |
| [`skills/proactive-speak.md`](skills/proactive-speak.md) | 定时提醒与主动播报调用规范技能 | 说明后端如何直连音箱 APK `http://<音箱IP>:8876` 拉起表情球与主动播报，不误用宿主机 `:8875`。 |

在 Python 中可通过 `adapter.py` 提供的包相对路径加载函数读取：

- `load_speaker_system_prompt(include_proactive_skill=False)`：读取主系统提示词（可选拼入主动播报技能）。
- `list_builtin_skills()`：列出 `skills/*.md` 标题与正文。
- `load_skill_text(name)`：按文件名/stem 读取单个技能或提示词。

---

## 通信架构与 `:8876` 主动播报契约摘要

三段通信分工明确，**切勿混淆端口职责**：

1. **主对话链路（标准 OneBot v11）**：
   - `lx04-onebot` 与 AstrBot 通过标准 OneBot v11（`aiocqhttp` 反向 WebSocket，常见 `:6199`）直连。
   - `lx04-onebot` Path B（`v0.1.0`）已在显示字幕与 TTS 前自动执行 `markdown_to_speaker_plain` 剥离 Markdown；本插件的内置提示词与其配合，从源头减少复杂排版。
2. **对外主动播报与拉起表情球（音箱 APK 局域网公开契约：`http://<音箱IP>:8876`）**：
   - 公开协议定义在音箱端 APK（`io.github.gundamff.lx04onebot` / **老爱桌面**）上，默认端口 **`8876`**。
   - 本插件内置纯标准库 `SpeakerApkClient`（不依赖把 `lx04-onebot` 作为 Python 包导入），直接调用以下端点：
     - `GET /v1/health`：健康检查与当前 `speaking` / `orb_state` / `keep_orb` 状态。
     - `POST /v1/show-orb`：拉起并保持 4寸屏 `laoai-orb` 表情球（支持 `state`、`subtitle`、`user_text`、`keep_orb`、`source`）。
     - `POST /v1/speak`：主动播报语音并拉起/保持表情球（`text` 与 `audio_url` 至少提供其一，支持 `reply_text`、`subtitle`、`user_text`、`keep_orb`、`state`、`source`）。
     - `POST /v1/stop`：停止当前主动播报并释放 `keep_orb`。
3. **宿主机协助端口的边界（`:8875` / `:8765`）**：
   - 宿主机 `lx04-onebot` 的 `:8875` **仅作内部协助**（供音箱 APK 幕后回呼 TTS 合成与 PhoneBox 切页同步），**不是**对外主动播报入口。
   - 配置项 `speaker_web_url`（默认 `http://127.0.0.1:8765`）仅保留用于宿主机 `/api/orb` 连通探测与兼容性的 `/api/orb/state` 推送。

```mermaid
flowchart LR
    SpeakerAPK["LX04 音箱 APK (老爱桌面 :8876)"]
    HostOneBot["宿主机 lx04-onebot (:8875 内部协助)"]
    AstrBot["AstrBot (aiocqhttp :6199)"]
    Plugin["lx04-astrbot-plugin (本仓库)"]

    HostOneBot <-->|"标准 OneBot v11 反向 WS"| AstrBot
    AstrBot --- Plugin
    Plugin -->|"公开主动播报 GET/POST /v1/* (:8876)"| SpeakerAPK
    SpeakerAPK -.->|"幕后回呼 TTS / PhoneBox 同步 (:8875)"| HostOneBot
    Plugin -.->|"可选 /api/orb 探测 (:8765/:8875)"| HostOneBot
```

---

## AstrBot 内置指令列表

| 指令 | 说明 | 目标接口 |
| :--- | :--- | :--- |
| `/lx04_status` | 探测音箱 APK `:8876/v1/health`、宿主机 `/api/orb`、AstrBot WebUI 与 OneBot 端口连通性，以及系统提示词状态 | `:8876/v1/health` + 探测地址 |
| `/lx04_skills` | 输出当前加载的系统提示词标题、开关状态与 `skills/*.md` 列表（调试用） | 本地内置文件 |
| `/lx04_speak <文本>` | 让音箱主动播报一段短句并拉起表情球 | `POST <speaker_apk_base_url>/v1/speak` |
| `/lx04_show_orb [state] [subtitle]` | 拉起并保持 4寸屏 `laoai-orb`（如 `thinking` / `speaking` / `listening` / `idle`） | `POST <speaker_apk_base_url>/v1/show-orb` |
| `/lx04_stop` | 停止音箱当前主动播报并释放 `keep_orb` | `POST <speaker_apk_base_url>/v1/stop` |
| `/lx04_orb <state> [subtitle]` | 兼容旧版：向宿主机 `speaker_web_url` 推送 `/api/orb/state` | `POST <speaker_web_url>/api/orb/state` |
| `/lx04_chunk <文本>` | 预览面向音箱 TTS 的情绪提示与长文本分段结果 | 本地纯函数 |

---

## 安装与配置

### 方式 A：安装到 AstrBot 插件目录（推荐）

1. 将本仓库克隆到 AstrBot 的 `data/plugins/` 目录：

```bash
cd <ASTRBOT_ROOT>/data/plugins
git clone https://github.com/gundamff/lx04-astrbot-plugin.git
```

2. 重启 AstrBot，或在 AstrBot WebUI（常见 `http://127.0.0.1:6185`）的 **「插件」** 页面点击 **「重载插件」**。
3. 在插件配置界面（由 [`_conf_schema.json`](_conf_schema.json) 生成）中配置：
   - `speaker_apk_base_url`：音箱端 APK 局域网地址（例如 `http://192.168.31.80:8876`，默认 `http://127.0.0.1:8876`）
   - `enable_speaker_system_prompt`：是否启用内置 4寸音箱系统提示词自动注入（默认 `true`）
   - `speaker_web_url`：宿主机 `lx04-onebot` `/api/orb` 探测与兼容推送地址（默认 `http://127.0.0.1:8765`，非主动播报主入口）
   - `astrbot_webui_url` / `onebot_probe_url`：连通性探测地址
   - `tts_chunk_chars`：TTS 分段预览单段上限（默认 `80`）
   - `sync_orb_state`：是否允许兼容 `/api/orb/state` 推送（默认 `false`）

> **安全提醒**：所有 LLM API Key、AstrBot 凭证与 OneBot Access Token 均由 AstrBot 或本地忽略文件管理，**切勿提交到公开仓库**。

### 方式 B：作为 `lx04-onebot` 的外部路径加载适配器（PC 联调）

`lx04-onebot` 可直接按路径加载本仓库根目录的 [`plugin.json`](plugin.json) 与 [`adapter.py`](adapter.py)：

```python
from lx04_onebot.plugins import load_plugin_adapter_from_dir

adapter = load_plugin_adapter_from_dir("../lx04-astrbot-plugin")
```

本地调试配置可复制 [`config/astrbot-companion.example.toml`](config/astrbot-companion.example.toml) 为 `config/astrbot-companion.local.toml`（已被 `.gitignore` 忽略）。

---

## 本地运行测试（无需安装 AstrBot 或连接 LX04）

纯 Python 3.11+ 标准库实现（`urllib`），无需外部 AstrBot 或真实 LX04 即可运行单元测试：

```powershell
python -m pytest -v
```

---

## 仓库目录结构

```text
lx04-astrbot-plugin/
├── .gitignore
├── README.md                             # 安装说明、内置提示词/技能、:8876 契约与原型边界
├── metadata.yaml                         # AstrBot 标准插件元数据
├── _conf_schema.json                     # AstrBot WebUI 可视化配置 Schema
├── plugin.json                           # lx04-onebot 宿主兼容插件清单
├── main.py                               # AstrBot Star 插件入口（指令 + LLM 提示词注入）
├── adapter.py                            # 提示词/技能加载器、SpeakerApkClient (:8876) 与伴随适配器
├── prompts/
│   └── system_speaker_zh.md              # 内置 4寸横屏语音终端中文系统提示词
├── skills/
│   ├── speaker-ux.md                     # 4寸横屏语音交互终端 UX 规范技能
│   └── proactive-speak.md                # 音箱 APK :8876 主动播报与表情球调用技能
├── config/
│   └── astrbot-companion.example.toml    # 无密钥示例配置
└── tests/
    └── test_astrbot_companion.py         # 单元测试（提示词/技能、:8876 mock、Star 指令、边界检查）
```

---

## 许可证状态

- **许可待定（License TBD）**：当前阶段暂不添加根目录 `LICENSE` 文件。
- 音箱端表情角色引擎基于开源 MIT 主线 [sam70361/aora-bot](https://github.com/sam70361/aora-bot)（Powered by Aora Bot），本产品与插件不命名为 “Aora Bot”。

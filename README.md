# lx04-astrbot-plugin

面向 **小米小爱触屏音箱 LX04**（[`lx04-onebot`](https://github.com/gundamff/lx04-onebot)）的独立 **AstrBot** 伴随插件仓库（已从 `lx04-onebot/plugins/astrbot-companion` 拆出）。

> [!WARNING]
> **当前状态：原型阶段（Prototype）**
> - 本仓库内的纯标准库辅助能力（`adapter.py` 中的连通探测、表情提示、TTS 分段、`/api/orb/state` 推送与 `AstrBotCompanionAdapter` 生命周期）已在电脑端通过自动化单元测试。
> - **尚未验证的部分**：在真实运行中的 AstrBot 实例里加载 `main.py` 指令，以及与真实 LX04（社区官改 SP5.5）硬件联调。绝不编造已实机验证的结果。
> - 本仓库**仅包含 AstrBot 插件**；不包含 DSH 酒馆、Hermes 或 `quota-status-board`（它们保留在 `lx04-onebot` 中，未来其他 Agent 插件可各自独立成仓）。

---

## 相关仓库（三仓联动）

| 仓库 | 职责边界 | 地址 |
| :--- | :--- | :--- |
| **lx04-astrbot-plugin（本仓库）** | 面向 AstrBot 的独立伴随插件（`metadata.yaml`、`_conf_schema.json`、`main.py`、`adapter.py`、`plugin.json`） | [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin) |
| **lx04-onebot** | 音箱主体应用（Android WebView/Kiosk 壳、表情角色 Powered by [Aora Bot](https://github.com/sam70361/aora-bot)、基础设置、三种对话模式、OneBot v11 客户端/服务端、真实 TTS、Mode 3 本地回环、额度状态采集器） | [gundamff/lx04-onebot](https://github.com/gundamff/lx04-onebot) |
| **lx04-flash** | 独立 LX04 刷机、刷前备份、社区官改 SP5.5 指南、Kiosk APK 安装授权与 SP5.5 `logcat` 采样脚本（拒绝 X08E） | [gundamff/lx04-flash](https://github.com/gundamff/lx04-flash) |

---

## 它如何与音箱主体应用 (`lx04-onebot`) 通信？

两部分通信各司其职、互不耦合：

1. **主对话链路（标准 OneBot v11，由 `lx04-onebot` 与 AstrBot 直连）**：
   - 在 AstrBot 中启用 OneBot v11（`aiocqhttp`）反向 WebSocket（常见端口 `6199`，AstrBot 管理 WebUI 常见为 `http://127.0.0.1:6185`）。
   - 在 `lx04-onebot` 的基础设置页（`/settings`）或 `config/config.local.toml` 中将对话模式设为 `onebot`、`onebot.mode = "reverse_ws"`，指向 `ws://<AstrBot宿主机IP>:6199/ws`（Access Token 仅放环境变量或未追踪的 `config/secrets.local.json`）。
   - 音箱将识别文本以标准 OneBot `message` 事件发给 AstrBot，AstrBot 通过 `send_private_msg` / `send_group_msg` 返回回复，再由 `lx04-onebot` 调用 TTS 播报。
2. **伴随增强链路（本插件提供）**：
   - **表情状态提示与推送**：根据回复文本推断情绪提示（`emotion_hint_from_text`），并可选调用 `lx04-onebot` 暴露的本地 HTTP API `POST http://<宿主机IP>:8765/api/orb/state` 切换表情状态（`idle` / `listening` / `thinking` / `speaking` / `error`）。
   - **长回复 TTS 分段**：通过 `chunk_tts_text` 按标点与目标长度拆分较长回复，便于音箱端分段播报。
   - **连通性探测**：探测 `lx04-onebot` Web API（`/api/orb`）、AstrBot WebUI 与 OneBot 端口是否可达，用于电脑联调排错。
   - **自定义指令（原型）**：在 AstrBot 内提供 `/lx04_status`、`/lx04_orb`、`/lx04_chunk` 三个原型辅助指令。

```mermaid
flowchart LR
    LX04["LX04 音箱 / lx04-onebot"] <-->|"标准 OneBot v11 反向 WS (常见 :6199)"| AstrBot["AstrBot (aiocqhttp)"]
    Plugin["lx04-astrbot-plugin (本仓库)"] -->|"可选 HTTP POST /api/orb/state & GET /api/orb (:8765)"| LX04
    AstrBot --- Plugin
```

---

## 安装到 AstrBot

### 方式 A：通过 AstrBot 插件目录安装（推荐）

1. 将本仓库克隆或复制到 AstrBot 的插件目录 `data/plugins/` 下：

```bash
cd <ASTRBOT_ROOT>/data/plugins
git clone https://github.com/gundamff/lx04-astrbot-plugin.git
```

2. 重启 AstrBot，或在 AstrBot WebUI（常见 `http://127.0.0.1:6185`）的 **「插件」** 页面点击 **「重载插件」**。
3. 在插件卡片的配置界面（由 [`_conf_schema.json`](_conf_schema.json) 自动生成）中填写：
   - `speaker_web_url`：`lx04-onebot` Web 服务地址（如 `http://127.0.0.1:8765` 或局域网 IP）
   - `astrbot_webui_url` 与 `onebot_probe_url`：用于探测连通的本地地址
   - `tts_chunk_chars`：分段播报单段字数上限（默认 `80`）
   - `sync_orb_state`：是否允许向音箱 `/api/orb/state` 推送状态（默认关闭）

> **安全提醒**：各 LLM API Key、AstrBot 登录凭证与 OneBot Access Token 均由 AstrBot 自身管理或保存在本地忽略文件中，**切勿提交到公开仓库**。

### 方式 B：作为 `lx04-onebot` 的外部路径加载适配器（PC 联调）

`lx04-onebot` 宿主可通过路径直接加载本仓库根目录的 [`plugin.json`](plugin.json) 与 [`adapter.py`](adapter.py)（无需在 `lx04-onebot` 内复制第二份插件代码）：

```python
from lx04_onebot.plugins import PluginInstallTarget, load_plugin_adapter_from_dir

adapter = load_plugin_adapter_from_dir("../lx04-astrbot-plugin")
```

如需本地配置文件，可复制 [`config/astrbot-companion.example.toml`](config/astrbot-companion.example.toml) 为 `config/astrbot-companion.local.toml`（已被 `.gitignore` 忽略）。

---

## 本地运行测试（无需安装 AstrBot 或连接 LX04）

纯 Python 3.11+ 标准库实现，不依赖外部运行中的 AstrBot 或真实 LX04 硬件即可运行单测：

```powershell
python -m pytest -v
```

---

## 仓库目录结构

```text
lx04-astrbot-plugin/
├── .gitignore
├── README.md                             # 安装说明、通信架构与原型边界
├── metadata.yaml                         # AstrBot 标准插件元数据
├── _conf_schema.json                     # AstrBot WebUI 可视化配置 Schema
├── plugin.json                           # lx04-onebot 宿主兼容插件清单
├── main.py                               # AstrBot Star 插件入口（原型）
├── adapter.py                            # 独立可测的伴随适配器与纯标准库辅助函数
├── config/
│   └── astrbot-companion.example.toml    # 无密钥示例配置
└── tests/
    └── test_astrbot_companion.py         # 独立单元测试（含本地 HTTP /api/orb/state 联调测试）
```

---

## 许可证状态

- **许可待定（License TBD）**：当前阶段暂不添加根目录 `LICENSE` 文件。
- 音箱端表情角色引擎基于开源 MIT 主线 [sam70361/aora-bot](https://github.com/sam70361/aora-bot)（Powered by Aora Bot），本产品与插件不命名为 “Aora Bot”。

# LX04 音箱主动播报与拉起表情球技能（proactive-speak）

用于定时提醒、事件播报、后台任务完成通知等**后端主动说话**场景。

## 唯一公开入口：音箱 APK `:8876`

- 公开协议定义在音箱端 APK（`io.github.gundamff.lx04onebot` / **老爱桌面**），局域网默认地址为 **`http://<音箱IP>:8876`**。
- AstrBot 或其他后端应**直接请求音箱 `:8876`**，**不要**把宿主机 `lx04-onebot` 的 `:8875` 当作对外主动播报入口（`:8875` 仅供音箱 APK 幕后回呼 TTS 合成与 PhoneBox 同步）。

## 端点速查

| 端点 | 用途 | 常用请求体字段 |
| :--- | :--- | :--- |
| `GET /v1/health` | 检查音箱 APK 在线状态、播报状态与 `orb_state` | 无 |
| `POST /v1/show-orb` | 立刻拉起并保持 4寸屏 `laoai-orb` 表情球 | `state`（`thinking`/`speaking`/`listening`/`idle`/`error`）、`subtitle`、`user_text`、`keep_orb`（默认 `true`）、`source` |
| `POST /v1/speak` | 主动播报语音并同步字幕与表情球（`text` 与 `audio_url` 至少提供一个） | `text`、`audio_url`、`reply_text`、`subtitle`、`user_text`、`keep_orb`（默认 `true`）、`state`、`source` |
| `POST /v1/stop` | 停止当前主动播报并释放 `keep_orb` | `{}` |

## 推荐调用示例

1. **纯文本提醒**（音箱 APK 自动回呼主机现有 TTS 合成，不改默认音色）：

```json
POST http://<音箱IP>:8876/v1/speak
{
  "text": "下午三点了，记得起身喝口水休息一下。",
  "user_text": "AstrBot 提醒",
  "reply_text": "下午三点了，记得起身喝口水休息一下。",
  "keep_orb": true,
  "source": "astrbot"
}
```

2. **先切思考态拉起表情球，再播报**：先 `POST /v1/show-orb`（`{"state":"thinking","subtitle":"正在整理提醒…","keep_orb":true}`），结果就绪后再调用 `POST /v1/speak`。
3. **播报文案要求**：传给 `text` / `reply_text` 的内容同样遵循短句、无复杂 Markdown 原则，适配 4寸横屏字幕与语音朗读。

## 红线提示

- 主动播报走 APK 内置 `:8876` 服务与 `STREAM_ALARM`（不屏蔽官方闹钟/提醒）；不要引导用户更改默认 HOME、安装 Nabu 或把 LX04 固件刷到其他机型。

"""AstrBot Star entrypoint for lx04-astrbot-plugin (prototype).

STATUS:
- Pure-stdlib companion helpers (`adapter.py`) are unit-tested on PC.
- Live loading inside a running AstrBot server and end-to-end LX04 hardware runs
  have NOT yet been verified on real devices.

How it talks to the speaker app (`lx04-onebot`):
1. Primary voice Q&A (Mode 2) flows over standard OneBot v11 (`aiocqhttp` Reverse WS)
   directly between `lx04-onebot` and AstrBot — no custom fork of AstrBot is required.
2. This plugin provides companion commands inside AstrBot:
   - `/lx04_status` : probe speaker Web API (`GET /api/orb`) & OneBot/WebUI reachability
   - `/lx04_orb <state> [subtitle]` : push an orb state (`idle`/`listening`/`thinking`/`speaking`)
     to `lx04-onebot`'s `POST /api/orb/state`
   - `/lx04_chunk <text>` : preview TTS chunking & emotion hint for speaker playback
"""

from __future__ import annotations

from typing import Any

from adapter import (
    chunk_tts_text,
    emotion_hint_from_text,
    load_plugin_local_config,
    normalize_speaker_orb_state,
    probe_http,
    push_orb_state,
)

try:
    from astrbot.api import logger as _astrbot_logger
    from astrbot.api.event import AstrMessageEvent, filter as event_filter
    from astrbot.api.star import Context, Star

    ASTRBOT_RUNTIME_AVAILABLE = True
except ImportError:
    import logging

    _astrbot_logger = logging.getLogger(__name__)
    ASTRBOT_RUNTIME_AVAILABLE = False

    class Context:  # type: ignore[no-redef]
        """Fallback placeholder when imported outside an AstrBot runtime."""

    class Star:  # type: ignore[no-redef]
        def __init__(self, context: Any = None, config: dict[str, Any] | None = None) -> None:
            self.context = context
            self.config = config or {}

    class AstrMessageEvent:  # type: ignore[no-redef]
        pass

    class _NoOpFilter:
        @staticmethod
        def command(_name: str):
            def _decorator(fn):
                return fn

            return _decorator

    event_filter = _NoOpFilter()  # type: ignore[assignment]


class LX04CompanionPlugin(Star):
    """Prototype AstrBot Star plugin for Xiaomi LX04 (`lx04-onebot`) companion controls."""

    def __init__(self, context: Context, config: dict[str, Any] | None = None) -> None:
        super().__init__(context)
        local_defaults = load_plugin_local_config()
        self.plugin_config: dict[str, Any] = {**local_defaults, **(config or {})}
        _astrbot_logger.info("lx04-astrbot-plugin initialized (prototype)")

    def _speaker_web_url(self) -> str:
        return str(self.plugin_config.get("speaker_web_url") or "http://127.0.0.1:8765").rstrip("/")

    def _tts_chunk_chars(self) -> int:
        return int(self.plugin_config.get("tts_chunk_chars") or 80)

    def format_status_report(self) -> str:
        speaker_url = self._speaker_web_url()
        orb_probe = probe_http(f"{speaker_url}/api/orb")
        webui_probe = probe_http(str(self.plugin_config.get("astrbot_webui_url") or "http://127.0.0.1:6185"))
        onebot_probe = probe_http(str(self.plugin_config.get("onebot_probe_url") or "http://127.0.0.1:6199/"))
        return (
            "LX04-OneBot 伴随插件探测结果（prototype）：\n"
            f"- Speaker Web ({speaker_url}/api/orb): ok={orb_probe['ok']} status={orb_probe['status']}\n"
            f"- AstrBot WebUI: ok={webui_probe['ok']} status={webui_probe['status']}\n"
            f"- OneBot Port: ok={onebot_probe['ok']} status={onebot_probe['status']}"
        )

    @event_filter.command("lx04_status")
    async def cmd_lx04_status(self, event: AstrMessageEvent):
        """检查 lx04-onebot 音箱 Web API 与 OneBot 端口连通性。"""
        yield event.plain_result(self.format_status_report())

    @event_filter.command("lx04_orb")
    async def cmd_lx04_orb(self, event: AstrMessageEvent, state: str = "idle", subtitle: str = ""):
        """向 lx04-onebot 音箱推送表情球状态（idle / listening / thinking / speaking）。"""
        normalized = normalize_speaker_orb_state(state)
        res = push_orb_state(self._speaker_web_url(), normalized, subtitle=subtitle or None)
        if res["ok"]:
            yield event.plain_result(f"已更新 LX04 表情状态为 {normalized}。")
        else:
            yield event.plain_result(
                f"推送 LX04 表情状态失败（{res['url']}）：{res.get('detail', 'unknown error')}"
            )

    @event_filter.command("lx04_chunk")
    async def cmd_lx04_chunk(self, event: AstrMessageEvent, text: str = ""):
        """预览面向音箱 TTS 播报的分段与表情提示。"""
        hint = emotion_hint_from_text(text)
        chunks = chunk_tts_text(text, max_chars=self._tts_chunk_chars())
        yield event.plain_result(
            f"表情提示：{hint}（音箱状态：{normalize_speaker_orb_state(hint)}）\n"
            f"分段数：{len(chunks)}\n"
            + "\n".join(f"{idx}. {part}" for idx, part in enumerate(chunks, start=1))
        )

    async def terminate(self) -> None:
        _astrbot_logger.info("lx04-astrbot-plugin terminated")

"""AstrBot Star entrypoint for lx04-astrbot-plugin (prototype).

STATUS:
- Pure-stdlib companion helpers (`adapter.py`), built-in speaker prompt/skills loaders,
  and the `:8876` `SpeakerApkClient` are unit-tested on PC.
- Live loading inside a running AstrBot server and full end-to-end LX04 hardware runs
  remain prototype / partial field integration.

How it talks to the LX04 stack:
1. Primary voice Q&A flows over standard OneBot v11 (`aiocqhttp` Reverse WS) directly
   between `lx04-onebot` and AstrBot — no custom fork of AstrBot is required.
2. Built-in 4" landscape speaker system prompt (`prompts/system_speaker_zh.md`) can be
   injected on LLM requests when `enable_speaker_system_prompt` is enabled.
3. Proactive announcements & show-orb calls go directly to the Speaker APK LAN API
   (`http://<speaker-ip>:8876/v1/*`), NOT host `:8875` (host `:8875` is assist-only).
4. Companion commands inside AstrBot:
   - `/lx04_status` : probe Speaker APK (`:8876/v1/health`), host orb probe (`:8765/:8875`),
     AstrBot WebUI, and OneBot port reachability
   - `/lx04_skills` : dump loaded built-in speaker prompt & skill titles for debugging
   - `/lx04_speak <text>` : call Speaker APK `POST /v1/speak` for proactive TTS + orb
   - `/lx04_show_orb [state] [subtitle]` : call Speaker APK `POST /v1/show-orb`
   - `/lx04_stop` : call Speaker APK `POST /v1/stop`
   - `/lx04_orb <state> [subtitle]` : legacy host orb push (`POST /api/orb/state`)
   - `/lx04_chunk <text>` : preview TTS chunking & emotion hint for speaker playback
"""

from __future__ import annotations

from typing import Any

from adapter import (
    DEFAULT_SPEAKER_APK_BASE_URL,
    SpeakerApkClient,
    chunk_tts_text,
    emotion_hint_from_text,
    list_builtin_skills,
    load_plugin_local_config,
    load_speaker_system_prompt,
    normalize_speaker_apk_url,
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

        @staticmethod
        def on_llm_request():
            def _decorator(fn):
                return fn

            return _decorator

    event_filter = _NoOpFilter()  # type: ignore[assignment]


def _on_llm_request_decorator():
    hook = getattr(event_filter, "on_llm_request", None)
    if callable(hook):
        return hook()

    def _passthrough(fn):
        return fn

    return _passthrough


class LX04CompanionPlugin(Star):
    """Prototype AstrBot Star plugin for Xiaomi LX04 (`lx04-onebot`) companion controls."""

    def __init__(self, context: Context, config: dict[str, Any] | None = None) -> None:
        super().__init__(context)
        local_defaults = load_plugin_local_config()
        self.plugin_config: dict[str, Any] = {**local_defaults, **(config or {})}
        _astrbot_logger.info("lx04-astrbot-plugin initialized (prototype)")

    def _speaker_apk_base_url(self) -> str:
        raw = str(self.plugin_config.get("speaker_apk_base_url") or DEFAULT_SPEAKER_APK_BASE_URL)
        return normalize_speaker_apk_url(raw)

    def _speaker_apk_client(self, *, timeout: float = 30.0) -> SpeakerApkClient:
        return SpeakerApkClient(self._speaker_apk_base_url(), timeout=timeout)

    def _speaker_web_url(self) -> str:
        return str(self.plugin_config.get("speaker_web_url") or "http://127.0.0.1:8765").rstrip("/")

    def _tts_chunk_chars(self) -> int:
        return int(self.plugin_config.get("tts_chunk_chars") or 80)

    def is_speaker_system_prompt_enabled(self) -> bool:
        return bool(self.plugin_config.get("enable_speaker_system_prompt", True))

    def get_speaker_system_prompt(self, *, include_proactive_skill: bool = False) -> str:
        if not self.is_speaker_system_prompt_enabled():
            return ""
        return load_speaker_system_prompt(include_proactive_skill=include_proactive_skill)

    def format_skills_report(self) -> str:
        skills = list_builtin_skills()
        prompt_text = load_speaker_system_prompt()
        prompt_title = (
            prompt_text.splitlines()[0].lstrip("#").strip() if prompt_text else "(未加载)"
        )
        enabled = self.is_speaker_system_prompt_enabled()
        lines = [
            "LX04 内置音箱提示词与技能：",
            f"- 系统提示词：{prompt_title}（enable_speaker_system_prompt={enabled}，{len(prompt_text)} 字符）",
            f"- 音箱 APK 主动播报地址：{self._speaker_apk_base_url()}",
        ]
        if skills:
            lines.append("- 已加载技能列表：")
            for idx, doc in enumerate(skills, start=1):
                lines.append(f"  {idx}. [{doc.skill_id}] {doc.title}")
        else:
            lines.append("- 已加载技能列表：（无）")
        return "\n".join(lines)

    def format_status_report(self) -> str:
        apk_url = self._speaker_apk_base_url()
        apk_probe = probe_http(f"{apk_url}/v1/health")
        speaker_url = self._speaker_web_url()
        orb_probe = probe_http(f"{speaker_url}/api/orb")
        webui_probe = probe_http(str(self.plugin_config.get("astrbot_webui_url") or "http://127.0.0.1:6185"))
        onebot_probe = probe_http(str(self.plugin_config.get("onebot_probe_url") or "http://127.0.0.1:6199/"))
        skills = list_builtin_skills()
        return (
            "LX04-OneBot 伴随插件探测结果（prototype）：\n"
            f"- Speaker APK ({apk_url}/v1/health): ok={apk_probe['ok']} status={apk_probe['status']}\n"
            f"- Host Orb Probe ({speaker_url}/api/orb): ok={orb_probe['ok']} status={orb_probe['status']}\n"
            f"- AstrBot WebUI: ok={webui_probe['ok']} status={webui_probe['status']}\n"
            f"- OneBot Port: ok={onebot_probe['ok']} status={onebot_probe['status']}\n"
            f"- Speaker System Prompt: enabled={self.is_speaker_system_prompt_enabled()} skills={len(skills)}"
        )

    @_on_llm_request_decorator()
    async def on_llm_request(self, event: AstrMessageEvent, req: Any) -> None:
        """Optionally append the built-in LX04 speaker system prompt to LLM requests."""
        if not self.is_speaker_system_prompt_enabled() or req is None:
            return
        prompt = self.get_speaker_system_prompt()
        if not prompt:
            return
        current = str(getattr(req, "system_prompt", "") or "")
        if prompt not in current:
            req.system_prompt = f"{current}\n\n{prompt}".strip() if current else prompt

    @event_filter.command("lx04_status")
    async def cmd_lx04_status(self, event: AstrMessageEvent):
        """检查音箱 APK (:8876)、宿主机 Web 探测与 OneBot 端口连通性。"""
        yield event.plain_result(self.format_status_report())

    @event_filter.command("lx04_skills")
    async def cmd_lx04_skills(self, event: AstrMessageEvent):
        """查看已加载的 LX04 内置系统提示词与技能标题（调试用）。"""
        yield event.plain_result(self.format_skills_report())

    @event_filter.command("lx04_speak")
    async def cmd_lx04_speak(self, event: AstrMessageEvent, text: str = ""):
        """通过音箱 APK `POST /v1/speak` (:8876) 主动播报文本并拉起表情球。"""
        cleaned = (text or "").strip()
        if not cleaned:
            yield event.plain_result("用法：/lx04_speak <要播报的短句文本>")
            return
        try:
            res = self._speaker_apk_client().speak(
                cleaned,
                reply_text=cleaned,
                user_text="AstrBot",
                keep_orb=True,
                source="astrbot",
            )
        except (RuntimeError, ValueError) as exc:
            yield event.plain_result(f"音箱主动播报失败（{self._speaker_apk_base_url()}/v1/speak）：{exc}")
            return
        orb_state = res.get("orb_state", "speaking")
        yield event.plain_result(f"已向 LX04 发送主动播报（状态：{orb_state}）：{cleaned}")

    @event_filter.command("lx04_show_orb")
    async def cmd_lx04_show_orb(
        self,
        event: AstrMessageEvent,
        state: str = "thinking",
        subtitle: str = "",
    ):
        """通过音箱 APK `POST /v1/show-orb` (:8876) 拉起并保持 4寸屏表情球。"""
        normalized = normalize_speaker_orb_state(state)
        try:
            res = self._speaker_apk_client().show_orb(
                state=normalized,
                subtitle=subtitle or None,
                user_text="AstrBot",
                keep_orb=True,
                source="astrbot",
            )
        except RuntimeError as exc:
            yield event.plain_result(f"拉起 LX04 表情球失败（{self._speaker_apk_base_url()}/v1/show-orb）：{exc}")
            return
        orb_state = res.get("orb_state", normalized)
        yield event.plain_result(f"已拉起 LX04 表情球（状态：{orb_state}）。")

    @event_filter.command("lx04_stop")
    async def cmd_lx04_stop(self, event: AstrMessageEvent):
        """通过音箱 APK `POST /v1/stop` (:8876) 停止当前主动播报。"""
        try:
            self._speaker_apk_client().stop()
        except RuntimeError as exc:
            yield event.plain_result(f"停止 LX04 播报失败（{self._speaker_apk_base_url()}/v1/stop）：{exc}")
            return
        yield event.plain_result("已发送停止播报指令到 LX04。")

    @event_filter.command("lx04_orb")
    async def cmd_lx04_orb(self, event: AstrMessageEvent, state: str = "idle", subtitle: str = ""):
        """向宿主机 lx04-onebot 兼容接口推送表情球状态（idle / listening / thinking / speaking）。"""
        normalized = normalize_speaker_orb_state(state)
        res = push_orb_state(self._speaker_web_url(), normalized, subtitle=subtitle or None)
        if res["ok"]:
            yield event.plain_result(f"已更新宿主机 LX04 表情状态为 {normalized}。")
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

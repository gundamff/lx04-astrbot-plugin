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

import asyncio
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# AstrBot imports this file as data.plugins.<name>.main from the AstrBot root,
# so a bare `adapter` import fails unless the plugin directory is on sys.path.
_PLUGIN_DIR = str(Path(__file__).resolve().parent)
if _PLUGIN_DIR not in sys.path:
    sys.path.insert(0, _PLUGIN_DIR)

try:
    from .adapter import (
        DEFAULT_SPEAKER_APK_BASE_URL,
        DEFAULT_SPEAKER_MAX_REPLY_CHARS,
        TURN_COMPLETE_MARKER,
        SpeakerApkClient,
        attach_turn_complete_marker,
        chunk_tts_text,
        emotion_hint_from_text,
        list_builtin_skills,
        load_plugin_local_config,
        load_speaker_system_prompt,
        normalize_speaker_apk_url,
        normalize_speaker_orb_state,
        probe_http,
        push_orb_state,
        sanitize_speaker_final_text,
        strip_turn_control_markers,
    )
except ImportError:  # loaded as a loose module (tests / direct path)
    from adapter import (
        DEFAULT_SPEAKER_APK_BASE_URL,
        DEFAULT_SPEAKER_MAX_REPLY_CHARS,
        TURN_COMPLETE_MARKER,
        SpeakerApkClient,
        attach_turn_complete_marker,
        chunk_tts_text,
        emotion_hint_from_text,
        list_builtin_skills,
        load_plugin_local_config,
        load_speaker_system_prompt,
        normalize_speaker_apk_url,
        normalize_speaker_orb_state,
        probe_http,
        push_orb_state,
        sanitize_speaker_final_text,
        strip_turn_control_markers,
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

        @staticmethod
        def on_agent_begin():
            def _decorator(fn):
                return fn

            return _decorator

        @staticmethod
        def on_agent_done():
            def _decorator(fn):
                return fn

            return _decorator

        @staticmethod
        def on_decorating_result():
            def _decorator(fn):
                return fn

            return _decorator

    event_filter = _NoOpFilter()  # type: ignore[assignment]


def _optional_event_hook(hook_name: str):
    hook = getattr(event_filter, hook_name, None)
    if callable(hook):
        return hook()

    def _passthrough(fn):
        return fn

    return _passthrough


def _on_llm_request_decorator():
    return _optional_event_hook("on_llm_request")


# Speaker detection must key off the concrete adapter id, never the adapter *type*.
# "aiocqhttp" is the type shared by every OneBot implementation (napcat, lx04, ...),
# so matching on it would leak the speaker prompt into ordinary QQ sessions.
_SPEAKER_PLATFORM_HINTS = ("lx04",)
_NON_SPEAKER_PLATFORMS = frozenset({"webchat"})
_TURN_STATE_TTL_SECONDS = 600.0


@dataclass
class _SpeakerTurnState:
    """Per-turn agent lifecycle state for speaker sessions (tool-loop suppression + turn_complete)."""

    turn_id: str
    agent_active: bool = True
    final_ready: bool = False
    suppressed_count: int = 0
    final_sent: bool = False
    end_reason: str = ""
    started_at: float = 0.0


class LX04CompanionPlugin(Star):
    """Prototype AstrBot Star plugin for Xiaomi LX04 (`lx04-onebot`) companion controls."""

    def __init__(self, context: Context, config: dict[str, Any] | None = None) -> None:
        super().__init__(context)
        local_defaults = load_plugin_local_config()
        self.plugin_config: dict[str, Any] = {**local_defaults, **(config or {})}
        self._turn_states: dict[str, _SpeakerTurnState] = {}
        self._turn_seq: int = 0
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

    def is_intermediate_suppression_enabled(self) -> bool:
        return bool(self.plugin_config.get("suppress_intermediate_tool_messages", True))

    def _speaker_max_reply_chars(self) -> int:
        raw = self.plugin_config.get("speaker_max_reply_chars", DEFAULT_SPEAKER_MAX_REPLY_CHARS)
        try:
            return max(80, int(raw))
        except (TypeError, ValueError):
            return DEFAULT_SPEAKER_MAX_REPLY_CHARS

    def _extract_event_platform_info(self, event: Any) -> tuple[str, str, str]:
        """Return (platform_name, platform_id, unified_msg_origin) lowercased."""
        if event is None:
            return "", "", ""
        platform_name = ""
        getter = getattr(event, "get_platform_name", None)
        if callable(getter):
            try:
                platform_name = str(getter() or "")
            except Exception:
                platform_name = ""
        if not platform_name:
            platform_name = str(getattr(event, "platform_name", "") or "")
        meta = getattr(event, "platform_meta", None)
        if not platform_name and meta is not None:
            platform_name = str(getattr(meta, "name", "") or "")
        platform_id = str(getattr(meta, "id", "") or getattr(event, "platform_id", "") or "")
        origin = str(getattr(event, "unified_msg_origin", "") or "")
        return platform_name.strip().lower(), platform_id.strip().lower(), origin.strip().lower()

    def is_speaker_session(self, event: Any) -> bool:
        """True for LX04 speaker sessions (enable_speaker_system_prompt + non-webchat OneBot path)."""
        if not self.is_speaker_system_prompt_enabled():
            return False
        platform_name, platform_id, origin = self._extract_event_platform_info(event)
        if (
            platform_name in _NON_SPEAKER_PLATFORMS
            or platform_id in _NON_SPEAKER_PLATFORMS
            or origin.startswith("webchat:")
            or origin == "webchat"
        ):
            return False
        combined = " ".join(part for part in (platform_name, platform_id, origin) if part)
        if not combined:
            # Lightweight standalone unit-test stubs without platform metadata default to speaker.
            return True
        return any(hint in combined for hint in _SPEAKER_PLATFORM_HINTS)

    def _turn_state_keys(self, event: Any) -> list[str]:
        keys: list[str] = [f"obj:{id(event)}"]
        origin = str(getattr(event, "unified_msg_origin", "") or "").strip()
        msg_obj = getattr(event, "message_obj", None)
        msg_id = str(getattr(msg_obj, "message_id", "") or getattr(event, "message_id", "") or "").strip()
        if origin and msg_id:
            keys.insert(0, f"msg:{origin}#{msg_id}")
        elif origin:
            keys.append(f"origin:{origin}")
        return keys

    def _prune_stale_turn_states(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        stale = [
            k
            for k, st in self._turn_states.items()
            if (ts - st.started_at) > _TURN_STATE_TTL_SECONDS
        ]
        for k in stale:
            self._turn_states.pop(k, None)

    def _get_turn_state(self, event: Any) -> _SpeakerTurnState | None:
        for key in self._turn_state_keys(event):
            state = self._turn_states.get(key)
            if state is not None:
                return state
        return None

    def _set_turn_state(self, event: Any, state: _SpeakerTurnState) -> None:
        for key in self._turn_state_keys(event):
            self._turn_states[key] = state

    def _clear_turn_state(self, event: Any) -> None:
        for key in self._turn_state_keys(event):
            self._turn_states.pop(key, None)

    @staticmethod
    def _extract_result_text(result: Any) -> str:
        if result is None:
            return ""
        chain = getattr(result, "chain", None)
        if isinstance(chain, list):
            parts = [
                str(comp.text)
                for comp in chain
                if hasattr(comp, "text") and isinstance(getattr(comp, "text", None), str)
            ]
            if parts:
                return "".join(parts).strip()
        for method_name in ("get_plain_text", "get_text"):
            getter = getattr(result, method_name, None)
            if callable(getter):
                try:
                    val = str(getter() or "").strip()
                    if val:
                        return val
                except Exception:
                    pass
        raw_text = getattr(result, "text", None)
        return str(raw_text or "").strip()

    @staticmethod
    def _write_result_text(result: Any, new_text: str) -> bool:
        if result is None:
            return False
        chain = getattr(result, "chain", None)
        if isinstance(chain, list):
            text_indices = [
                idx
                for idx, comp in enumerate(chain)
                if hasattr(comp, "text") and isinstance(getattr(comp, "text", None), str)
            ]
            if text_indices:
                first_idx = text_indices[0]
                chain[first_idx].text = new_text
                for extra_idx in reversed(text_indices[1:]):
                    chain.pop(extra_idx)
                return True
        setter = getattr(result, "set_text", None)
        if callable(setter):
            setter(new_text)
            return True
        if hasattr(result, "text"):
            result.text = new_text
            return True
        return False

    async def _call_onebot_action(
        self,
        event: Any,
        action: str,
        *,
        timeout: float = 1.0,
        **params: Any,
    ) -> bool:
        """Best-effort custom OneBot v11 action via aiocqhttp bot API (never fatal)."""
        if not bool(self.plugin_config.get("emit_turn_control_actions", True)):
            return False
        bot = getattr(event, "bot", None)
        if bot is None:
            return False
        api = getattr(bot, "api", None)
        call_fn = getattr(api, "call_action", None) if api is not None else None
        if not callable(call_fn):
            call_fn = getattr(bot, "call_action", None)
        if not callable(call_fn):
            return False
        try:
            coro = call_fn(action, **params)
            if asyncio.iscoroutine(coro) or hasattr(coro, "__await__"):
                await asyncio.wait_for(coro, timeout=timeout)
            return True
        except Exception as exc:
            _astrbot_logger.debug("lx04-astrbot-plugin optional action %s ignored: %s", action, exc)
            return False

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
        """Optionally append the built-in LX04 speaker system prompt to speaker LLM requests."""
        if not self.is_speaker_session(event) or req is None:
            return
        prompt = self.get_speaker_system_prompt()
        if not prompt:
            return
        current = str(getattr(req, "system_prompt", "") or "")
        if prompt not in current:
            req.system_prompt = f"{current}\n\n{prompt}".strip() if current else prompt

    @_optional_event_hook("on_agent_begin")
    async def on_agent_begin(
        self,
        event: AstrMessageEvent,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Mark the start of an agent turn so intermediate tool-loop chatter is suppressed."""
        if not self.is_speaker_session(event):
            return
        now = time.monotonic()
        self._prune_stale_turn_states(now)
        self._turn_seq += 1
        turn_id = f"lx04-turn-{self._turn_seq}"
        state = _SpeakerTurnState(
            turn_id=turn_id,
            agent_active=True,
            final_ready=False,
            started_at=now,
        )
        self._set_turn_state(event, state)
        await self._call_onebot_action(event, "lx04_turn_begin", turn_id=turn_id)

    @_optional_event_hook("on_agent_done")
    async def on_agent_done(
        self,
        event: AstrMessageEvent,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Unlock final reply delivery once the agent finishes its tool loop."""
        if not self.is_speaker_session(event):
            return
        run_context = kwargs.get("run_context") if "run_context" in kwargs else (args[0] if len(args) >= 1 else None)
        resp = kwargs.get("resp") if "resp" in kwargs else (args[1] if len(args) >= 2 else None)
        end_reason = str(getattr(run_context, "run_end_reason", "") or "completed")

        state = self._get_turn_state(event)
        if state is None:
            self._turn_seq += 1
            state = _SpeakerTurnState(
                turn_id=f"lx04-turn-{self._turn_seq}",
                agent_active=True,
                final_ready=True,
                end_reason=end_reason,
                started_at=time.monotonic(),
            )
            self._set_turn_state(event, state)
        else:
            state.final_ready = True
            state.end_reason = end_reason

        # If the agent exited with no final text at all (e.g. cancelled/empty), emit explicit
        # turn_complete action so Path B does not wait until timeout.
        resp_text = str(getattr(resp, "completion_text", "") or "").strip() if resp is not None else ""
        has_pending_result = False
        get_result = getattr(event, "get_result", None)
        if callable(get_result):
            try:
                has_pending_result = bool(self._extract_result_text(get_result()))
            except Exception:
                has_pending_result = False
        if not resp_text and not has_pending_result and end_reason in {"cancelled", "error"}:
            await self._call_onebot_action(
                event,
                "lx04_turn_complete",
                turn_id=state.turn_id,
                reason=end_reason,
            )

    @_optional_event_hook("on_decorating_result")
    async def on_decorating_result(
        self,
        event: AstrMessageEvent,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Suppress intermediate tool-loop chatter and tag final speaker replies with turn_complete.

        Protocol note:
        - Uses `@filter.on_agent_begin` / `@filter.on_agent_done` + `@filter.on_decorating_result`
          (never relies on `on_llm_response`, which AstrBot #10770 skips on tool-call steps).
        - While `agent_active` and `not final_ready`, clears the outgoing result so process talk
          never triggers Path B TTS or premature hangup.
        - Once `final_ready` is True, runs the speaker safety net (extracting concise, TTS-safe
          spoken Chinese from the original reply — stripping Markdown/code blocks, condensing tables
          or '项目 · 数值' blocks into natural speech, and keeping 1-2 complete sentences when
          overlong without mid-sentence truncation) and appends the strippable
          `[[LX04_TURN_COMPLETE]]` wire marker plus `result.lx04_turn_complete = True`.
        """
        if not self.is_speaker_session(event):
            return
        get_result = getattr(event, "get_result", None)
        result = get_result() if callable(get_result) else getattr(event, "result", None)
        if result is None:
            return

        state = self._get_turn_state(event)
        if (
            state is not None
            and state.agent_active
            and not state.final_ready
            and self.is_intermediate_suppression_enabled()
        ):
            intermediate_text = strip_turn_control_markers(self._extract_result_text(result))
            chain = getattr(result, "chain", None)
            if isinstance(chain, list):
                chain.clear()
            elif callable(getattr(result, "set_text", None)):
                result.set_text("")
            elif hasattr(result, "text"):
                result.text = ""
            clear_fn = getattr(event, "clear_result", None)
            if callable(clear_fn):
                clear_fn()
            state.suppressed_count += 1
            _astrbot_logger.info(
                "lx04-astrbot-plugin suppressed intermediate tool-loop message #%d (%s): %s",
                state.suppressed_count,
                state.turn_id,
                intermediate_text[:80],
            )
            if bool(self.plugin_config.get("forward_intermediate_as_thinking", False)) and intermediate_text:
                await self._call_onebot_action(
                    event,
                    "lx04_thinking",
                    text=intermediate_text[:120],
                    stage="tool_progress",
                    turn_active=True,
                )
            return

        raw_text = self._extract_result_text(result)
        if not raw_text:
            if state is not None and state.final_ready:
                self._clear_turn_state(event)
            return

        final_text = raw_text
        if state is not None:
            final_text = sanitize_speaker_final_text(
                raw_text,
                max_chars=self._speaker_max_reply_chars(),
            )
        tagged_text = attach_turn_complete_marker(final_text)
        self._write_result_text(result, tagged_text)
        try:
            setattr(result, "lx04_turn_complete", True)
        except Exception:
            pass
        if state is not None:
            state.final_sent = True
            self._clear_turn_state(event)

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

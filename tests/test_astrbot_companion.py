"""Standalone unit tests for lx04-astrbot-plugin (no live AstrBot or LX04 required)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adapter  # noqa: E402
import main as plugin_main  # noqa: E402


class _FakeEvent:
    def plain_result(self, text: str) -> str:
        return text


async def _collect_async_gen(agen) -> list[str]:
    results: list[str] = []
    async for item in agen:
        results.append(item)
    return results


def test_repo_metadata_boundaries_and_no_root_license() -> None:
    # License remains TBD: no root LICENSE or NOTICE
    assert not (REPO_ROOT / "LICENSE").exists()
    assert not (REPO_ROOT / "LICENSE.txt").exists()
    assert not (REPO_ROOT / "NOTICE").exists()

    # Standard AstrBot metadata + config schema + lx04-onebot manifest exist
    metadata_text = (REPO_ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert "name: lx04-astrbot-plugin" in metadata_text
    assert "https://github.com/gundamff/lx04-astrbot-plugin" in metadata_text

    schema = json.loads((REPO_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert schema["speaker_apk_base_url"]["default"] == "http://127.0.0.1:8876"
    assert schema["enable_speaker_system_prompt"]["default"] is True
    assert "speaker_web_url" in schema
    assert "tts_chunk_chars" in schema
    assert "sync_orb_state" in schema

    example_toml = tomllib.loads(
        (REPO_ROOT / "config" / "astrbot-companion.example.toml").read_text(encoding="utf-8")
    )
    assert example_toml["speaker_apk_base_url"] == "http://127.0.0.1:8876"
    assert example_toml["enable_speaker_system_prompt"] is True

    manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["plugin_id"] == "astrbot-companion"
    assert manifest["platform"] == "astrbot"
    assert manifest["entrypoint"] == "adapter.py:AstrBotCompanionAdapter"
    assert manifest["status"] == "prototype"
    assert "speaker_system_prompt" in manifest["capabilities"]
    assert "proactive_speak_apk" in manifest["capabilities"]

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "https://github.com/gundamff/lx04-onebot" in readme
    assert "https://github.com/gundamff/lx04-flash" in readme
    assert ":8876" in readme
    assert "/v1/speak" in readme
    assert "DSH" in readme and "Hermes" in readme

    # Must NOT include DSH, Hermes, or quota-status-board trees anywhere in repo
    for forbidden in ("dsh-tavern-companion", "hermes-companion", "quota-status-board", "dsh", "hermes"):
        assert not (REPO_ROOT / forbidden).exists()
        assert not (REPO_ROOT / "plugins" / forbidden).exists()
        assert not (REPO_ROOT / "skills" / forbidden).exists()


def test_builtin_prompts_and_skills_content_and_loaders() -> None:
    prompt_file = REPO_ROOT / "prompts" / "system_speaker_zh.md"
    ux_skill_file = REPO_ROOT / "skills" / "speaker-ux.md"
    proactive_skill_file = REPO_ROOT / "skills" / "proactive-speak.md"

    assert prompt_file.is_file()
    assert ux_skill_file.is_file()
    assert proactive_skill_file.is_file()

    system_prompt = adapter.load_speaker_system_prompt()
    assert system_prompt
    for phrase in ("4寸", "短句", "Markdown", "语音", "8876", "HOME"):
        assert phrase in system_prompt

    combined_prompt = adapter.load_speaker_system_prompt(include_proactive_skill=True)
    assert len(combined_prompt) > len(system_prompt)
    assert "/v1/speak" in combined_prompt

    skills = adapter.list_builtin_skills()
    skill_ids = [doc.skill_id for doc in skills]
    assert "speaker-ux" in skill_ids
    assert "proactive-speak" in skill_ids
    for doc in skills:
        assert doc.title
        assert doc.content

    ux_text = adapter.load_skill_text("speaker-ux")
    for phrase in ("4寸", "短句", "Markdown", "语音交互终端", "HOME"):
        assert phrase in ux_text

    proactive_text = adapter.load_skill_text("proactive-speak")
    for phrase in ("8876", "8875", "/v1/health", "/v1/show-orb", "/v1/speak", "/v1/stop", "HOME"):
        assert phrase in proactive_text

    # Loader also supports loading from prompts/ and rejects path traversal
    assert "4寸" in adapter.load_skill_text("system_speaker_zh")
    with pytest.raises(FileNotFoundError):
        adapter.load_skill_text("../README")


def test_emotion_hint_normalization_and_tts_chunking() -> None:
    assert adapter.emotion_hint_from_text("") == "idle"
    assert adapter.emotion_hint_from_text("太好了，已经完成") == "happy"
    assert adapter.emotion_hint_from_text("抱歉，请求失败") == "sad"
    assert adapter.emotion_hint_from_text("让我想想怎么回答") == "thinking"
    assert adapter.emotion_hint_from_text("我在听，请说") == "listening"
    assert adapter.emotion_hint_from_text("今天天气晴朗") == "speaking"

    assert adapter.normalize_speaker_orb_state("happy") == "speaking"
    assert adapter.normalize_speaker_orb_state("sad") == "error"
    assert adapter.normalize_speaker_orb_state("thinking") == "thinking"
    assert adapter.normalize_speaker_orb_state("unknown") == "idle"

    chunks = adapter.chunk_tts_text(
        "第一句内容稍微长一些用于测试触发分段边界。第二句内容也足够长并且以句号结尾。第三句。",
        max_chars=16,
    )
    assert len(chunks) == 3
    assert chunks[0].startswith("第一句")
    assert chunks[-1] == "第三句。"


def test_speaker_apk_client_and_star_commands_against_local_http_server() -> None:
    calls: list[dict] = []

    class _MockApkHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, body_obj: dict) -> None:
            body = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            calls.append({"method": "GET", "path": self.path, "payload": None})
            if self.path == "/v1/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "app": "老爱桌面",
                        "port": 8876,
                        "speaking": False,
                        "orb_state": "idle",
                    },
                )
                return
            self._send_json(200, {"orb_state": "idle"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            payload = json.loads(raw) if raw else {}
            calls.append({"method": "POST", "path": self.path, "payload": payload})
            if self.path == "/v1/speak" and payload.get("text") == "TRIGGER_400":
                self._send_json(400, {"ok": False, "detail": "bad speak payload"})
                return
            if self.path == "/v1/show-orb":
                self._send_json(200, {"ok": True, "action": "show-orb", "orb_state": payload.get("state", "thinking")})
                return
            if self.path == "/v1/speak":
                self._send_json(200, {"ok": True, "action": "speak", "orb_state": "speaking", "playback_started": True})
                return
            if self.path == "/v1/stop":
                self._send_json(200, {"ok": True, "action": "stop", "orb_state": "idle"})
                return
            self._send_json(200, {"ok": True})

    server = HTTPServer(("127.0.0.1", 0), _MockApkHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # URL normalization
        assert adapter.normalize_speaker_apk_url("192.168.31.80") == "http://192.168.31.80:8876"
        assert adapter.normalize_speaker_apk_url("http://192.168.31.80:8876/v1/health") == "http://192.168.31.80:8876"

        # SpeakerApkClient endpoints
        client = adapter.SpeakerApkClient(base_url, timeout=5.0)
        health = client.health()
        assert health["ok"] is True
        assert health["port"] == 8876

        orb_res = client.show_orb(state="thinking", subtitle="准备播报", user_text="AstrBot")
        assert orb_res["ok"] is True
        assert orb_res["orb_state"] == "thinking"

        spk_res = client.speak(
            "下午三点了，记得起身喝水。",
            reply_text="下午三点了，记得起身喝水。",
            user_text="定时提醒",
            keep_orb=True,
            source="astrbot",
        )
        assert spk_res["ok"] is True
        assert spk_res["playback_started"] is True

        audio_res = client.speak(audio_url="http://127.0.0.1:8875/api/audio/sample.wav", state="speaking")
        assert audio_res["ok"] is True

        stop_res = client.stop()
        assert stop_res["ok"] is True

        with pytest.raises(ValueError):
            client.speak("")

        with pytest.raises(RuntimeError, match="bad speak payload"):
            client.speak("TRIGGER_400")

        # Verify request payloads recorded by mock server
        post_paths = [c["path"] for c in calls if c["method"] == "POST"]
        assert post_paths[:4] == ["/v1/show-orb", "/v1/speak", "/v1/speak", "/v1/stop"]
        assert calls[2]["payload"]["text"] == "下午三点了，记得起身喝水。"
        assert calls[3]["payload"]["audio_url"] == "http://127.0.0.1:8875/api/audio/sample.wav"

        # Star plugin commands & LLM system prompt injection
        star = plugin_main.LX04CompanionPlugin(
            plugin_main.Context(),
            config={
                "speaker_apk_base_url": base_url,
                "speaker_web_url": base_url,
                "astrbot_webui_url": base_url,
                "onebot_probe_url": base_url,
                "enable_speaker_system_prompt": True,
            },
        )
        event = _FakeEvent()

        skills_out = asyncio.run(_collect_async_gen(star.cmd_lx04_skills(event)))
        assert len(skills_out) == 1
        assert "speaker-ux" in skills_out[0]
        assert "proactive-speak" in skills_out[0]
        assert "enable_speaker_system_prompt=True" in skills_out[0]

        speak_out = asyncio.run(_collect_async_gen(star.cmd_lx04_speak(event, "你好小爱，现在三点了。")))
        assert "已向 LX04 发送主动播报" in speak_out[0]

        show_orb_out = asyncio.run(_collect_async_gen(star.cmd_lx04_show_orb(event, "thinking", "正在整理提醒")))
        assert "已拉起 LX04 表情球" in show_orb_out[0]

        stop_out = asyncio.run(_collect_async_gen(star.cmd_lx04_stop(event)))
        assert "已发送停止播报指令" in stop_out[0]

        # on_llm_request injects system prompt once (idempotent)
        req = SimpleNamespace(system_prompt="你是家庭助手。")
        asyncio.run(star.on_llm_request(event, req))
        assert "你是家庭助手。" in req.system_prompt
        assert "4寸" in req.system_prompt
        first_len = len(req.system_prompt)
        asyncio.run(star.on_llm_request(event, req))
        assert len(req.system_prompt) == first_len

        # Disabled flag skips prompt injection
        star_disabled = plugin_main.LX04CompanionPlugin(
            plugin_main.Context(),
            config={"speaker_apk_base_url": base_url, "enable_speaker_system_prompt": False},
        )
        req2 = SimpleNamespace(system_prompt="基础提示词")
        asyncio.run(star_disabled.on_llm_request(event, req2))
        assert req2.system_prompt == "基础提示词"
        assert star_disabled.get_speaker_system_prompt() == ""
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_adapter_lifecycle_and_orb_push_against_local_http_server(tmp_path: Path) -> None:
    received: list[dict] = []

    class _MockSpeakerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"ok": True, "orb_state": "idle"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append({"path": self.path, "payload": payload})
            body = json.dumps({"orb_state": payload.get("state", "idle")}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), _MockSpeakerHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Push orb state helper hits /api/orb/state cleanly
        push_res = adapter.push_orb_state(base_url, "thinking", subtitle="AstrBot 思考中")
        assert push_res["ok"] is True
        assert received == [
            {"path": "/api/orb/state", "payload": {"state": "thinking", "subtitle": "AstrBot 思考中"}}
        ]

        # 2. Adapter lifecycle works standalone without requiring lx04-onebot installed
        companion = adapter.AstrBotCompanionAdapter()
        assert companion.manifest.plugin_id == "astrbot-companion"

        async def _lifecycle() -> None:
            await companion.start(
                adapter.PluginInstallTarget.PC,
                {
                    "speaker_apk_base_url": base_url,
                    "speaker_web_url": base_url,
                    "astrbot_webui_url": base_url,
                    "onebot_probe_url": base_url,
                    "tts_chunk_chars": 24,
                },
            )
            st = await companion.status()
            assert st.implemented is True
            assert st.running is True
            probe = companion.last_probe()
            assert probe["speaker_apk"]["ok"] is True
            assert probe["speaker_web"]["ok"] is True
            assert probe["system_prompt_enabled"] is True
            assert probe["system_prompt_chars"] > 0
            assert len(probe["skills"]) >= 2
            await companion.stop()
            st2 = await companion.status()
            assert st2.running is False

        asyncio.run(_lifecycle())

        # 3. AstrBot Star wrapper formats status report cleanly even outside live AstrBot
        star_plugin = plugin_main.LX04CompanionPlugin(
            plugin_main.Context(),
            config={
                "speaker_apk_base_url": base_url,
                "speaker_web_url": base_url,
                "astrbot_webui_url": base_url,
                "onebot_probe_url": base_url,
            },
        )
        report = star_plugin.format_status_report()
        assert "ok=True" in report
        assert "/v1/health" in report
        assert "Speaker System Prompt: enabled=True" in report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_load_local_toml_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "astrbot-companion.local.toml"
    cfg_file.write_text(
        'speaker_apk_base_url = "http://192.168.1.80:8876"\n'
        "enable_speaker_system_prompt = false\n"
        'speaker_web_url = "http://192.168.1.50:8765"\n'
        "tts_chunk_chars = 60\n",
        encoding="utf-8",
    )
    loaded = adapter.load_plugin_local_config(cfg_file)
    assert loaded["speaker_apk_base_url"] == "http://192.168.1.80:8876"
    assert loaded["enable_speaker_system_prompt"] is False
    assert loaded["speaker_web_url"] == "http://192.168.1.50:8765"
    assert loaded["tts_chunk_chars"] == 60


class _PlainComp:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeResult:
    def __init__(self, text: str) -> None:
        self.chain = [_PlainComp(text)]

    def get_plain_text(self) -> str:
        return "".join(c.text for c in self.chain if hasattr(c, "text"))


class _FakeBotApi:
    def __init__(self) -> None:
        self.actions: list[tuple[str, dict]] = []

    async def call_action(self, action: str, **params) -> dict:
        self.actions.append((action, params))
        return {"ok": True}


class _FakePlatformEvent:
    def __init__(
        self,
        *,
        platform_name: str = "aiocqhttp",
        platform_id: str = "lx04_onebot",
        origin: str = "lx04_onebot:FriendMessage:200000001",
        message_id: str = "msg-1",
        with_bot: bool = True,
    ) -> None:
        self._platform_name = platform_name
        self.platform_meta = SimpleNamespace(name=platform_name, id=platform_id)
        self.unified_msg_origin = origin
        self.message_obj = SimpleNamespace(message_id=message_id)
        self._result: _FakeResult | None = None
        self.cleared_count = 0
        self.bot = SimpleNamespace(api=_FakeBotApi()) if with_bot else None

    def get_platform_name(self) -> str:
        return self._platform_name

    def set_result(self, text: str) -> _FakeResult:
        self._result = _FakeResult(text)
        return self._result

    def get_result(self) -> _FakeResult | None:
        return self._result

    def clear_result(self) -> None:
        self.cleared_count += 1
        self._result = None

    def plain_result(self, text: str) -> str:
        return text


def test_tool_loop_intermediate_messages_suppressed_and_final_marked_turn_complete() -> None:
    """Morning-log scenario: process talk during tool loop is suppressed; final reply carries turn_complete."""
    star = plugin_main.LX04CompanionPlugin(
        plugin_main.Context(),
        config={"enable_speaker_system_prompt": True},
    )
    event = _FakePlatformEvent(platform_name="aiocqhttp", platform_id="lx04_onebot")

    async def _run() -> None:
        await star.on_agent_begin(event, SimpleNamespace())
        assert event.bot is not None
        assert [a[0] for a in event.bot.api.actions] == ["lx04_turn_begin"]

        # Intermediate step 1 (e.g. 09:41 Douyin / 09:56 SaveSmith process chatter before tool completes)
        r1 = event.set_result("明白了，你说的是 GitHub 上存档酱（SaveSmith）的下载量。我去拉取 releases 数据。")
        await star.on_decorating_result(event)
        assert event.get_result() is None
        assert r1.chain == []
        assert event.cleared_count == 1

        # Intermediate step 2 (multi-tool loop)
        r2 = event.set_result("先检查 FTS 同步机制，避免留下孤立索引。")
        await star.on_decorating_result(event)
        assert event.get_result() is None
        assert r2.chain == []
        assert event.cleared_count == 2

        # Agent finishes tool loop -> on_agent_done unlocks final decorating
        await star.on_agent_done(event, SimpleNamespace(run_end_reason="completed"), SimpleNamespace(completion_text="OK"))

        # Final answer must NOT concatenate earlier suppressed process talk, and MUST carry turn_complete
        final_res = event.set_result("SaveSmith（存档酱）GitHub 下载总量：2983 次")
        await star.on_decorating_result(event)
        assert event.get_result() is final_res
        out_text = final_res.get_plain_text()
        assert "2983 次" in out_text
        assert "我去拉取" not in out_text
        assert "先检查" not in out_text
        assert adapter.TURN_COMPLETE_MARKER in out_text
        assert getattr(final_res, "lx04_turn_complete", False) is True

    asyncio.run(_run())


def test_direct_short_answer_without_tools_sends_immediately_with_turn_complete() -> None:
    """No-tool short turn (begin -> done -> decorating) delivers immediately with turn_complete."""
    star = plugin_main.LX04CompanionPlugin(
        plugin_main.Context(),
        config={"enable_speaker_system_prompt": True},
    )
    event = _FakePlatformEvent(platform_name="aiocqhttp", platform_id="lx04_onebot", message_id="msg-short")

    async def _run() -> None:
        await star.on_agent_begin(event, SimpleNamespace())
        await star.on_agent_done(
            event,
            SimpleNamespace(run_end_reason="completed"),
            SimpleNamespace(completion_text="你的 B 站现在有 79 个粉丝，关注了 802 人。"),
        )
        res = event.set_result("你的 B 站现在有 79 个粉丝，关注了 802 人。")
        await star.on_decorating_result(event)
        assert event.cleared_count == 0
        assert event.get_result() is res
        assert adapter.strip_turn_control_markers(res.get_plain_text()) == "你的 B 站现在有 79 个粉丝，关注了 802 人。"
        assert adapter.TURN_COMPLETE_MARKER in res.get_plain_text()
        assert getattr(res, "lx04_turn_complete", False) is True

    asyncio.run(_run())


def test_webchat_session_is_not_suppressed_or_tagged() -> None:
    """Webchat sessions must never have intermediate replies suppressed or turn_complete markers injected."""
    star = plugin_main.LX04CompanionPlugin(
        plugin_main.Context(),
        config={"enable_speaker_system_prompt": True},
    )
    web_event = _FakePlatformEvent(
        platform_name="webchat",
        platform_id="webchat",
        origin="webchat:FriendMessage:web-1",
        with_bot=False,
    )

    async def _run() -> None:
        # Speaker system prompt is NOT injected into webchat
        req = SimpleNamespace(system_prompt="桌面助手基础提示词")
        await star.on_llm_request(web_event, req)
        assert req.system_prompt == "桌面助手基础提示词"

        # Intermediate & final messages pass untouched in webchat
        await star.on_agent_begin(web_event, SimpleNamespace())
        r1 = web_event.set_result("先找一下。")
        await star.on_decorating_result(web_event)
        assert web_event.get_result() is r1
        assert r1.get_plain_text() == "先找一下。"
        assert web_event.cleared_count == 0

        await star.on_agent_done(web_event, SimpleNamespace(run_end_reason="completed"), None)
        r2 = web_event.set_result("项目 · 数值\n总额度 · $10.00")
        await star.on_decorating_result(web_event)
        assert web_event.get_result() is r2
        assert r2.get_plain_text() == "项目 · 数值\n总额度 · $10.00"
        assert adapter.TURN_COMPLETE_MARKER not in r2.get_plain_text()

    asyncio.run(_run())


def _assert_speaker_safe_spoken_text(text: str, *, max_chars: int = 240) -> None:
    assert text.strip()
    assert len(text) <= max_chars
    for forbidden in ("AstrBot", "聊天记录", "不适合直接语音播报", "```", "| ---", "项目 · 数值", " · "):
        assert forbidden not in text, f"unexpected token {forbidden!r} in {text!r}"
    assert not text.endswith("...")
    assert text[-1] in "。！？!?."


def test_speaker_final_safety_net_extracts_spoken_text_from_tables_code_and_overlong() -> None:
    """Overlong, code-block, or table replies are condensed from original content into natural speech."""
    assert not hasattr(adapter, "SPEAKER_LONG_REPLY_FALLBACK")

    # 1. '项目 · 数值' table reply -> spoken summary preserving real content
    table_reply = (
        "查完了。\n\nOpenRouter（酒馆调 Claude 用的那个）\n\n"
        "项目 · 数值\n\n总额度 · $10.00\n已消耗 · $10.0267\n剩余 · $0"
    )
    safe_table = adapter.sanitize_speaker_final_text(table_reply)
    _assert_speaker_safe_spoken_text(safe_table)
    assert "OpenRouter" in safe_table
    assert "$10.00" in safe_table
    assert "$0" in safe_table

    # 2. Field incident: long "你觉得豆包怎么样" reply with Markdown bullets (>240 chars)
    doubao_long = (
        "豆包整体很适合日常问答和中文写作，语音交互也比较自然。不过复杂逻辑推理和长代码项目，还是 Claude 或 GPT 更稳一些。\n\n"
        "具体特点：\n"
        "- **日常体验好**：响应速度快，手机端和语音聊天很顺手，平时查资料写文案很省心，日常闲聊也很接地气。\n"
        "- **门槛低**：普通用户基本直接就能用，日常高频轻任务性价比很高，几乎不需要折腾环境。\n"
        "- **主要短板**：遇到多步骤严谨推理、复杂代码重构或冷门专业问题时，偶尔会自信胡说，需要自己核对。\n"
        "- **使用建议**：日常聊天和轻量写作直接用豆包就行，涉及深度分析或大项目开发建议换更强的推理模型。"
    )
    assert adapter.is_unsuitable_for_speaker_tts(doubao_long, max_chars=240) is True
    safe_doubao_long = adapter.sanitize_speaker_final_text(doubao_long, max_chars=240)
    _assert_speaker_safe_spoken_text(safe_doubao_long, max_chars=240)
    assert "豆包" in safe_doubao_long
    assert "Claude" in safe_doubao_long
    assert "**" not in safe_doubao_long
    assert "主要短板" not in safe_doubao_long

    # 2b. Short intro sentence + Markdown table preserves both intro and key values
    short_intro_table = (
        "帮你查好了，具体额度如下。\n\n"
        "| 平台 | 剩余 |\n"
        "| --- | --- |\n"
        "| OpenRouter | $0 |\n"
        "| DeepSeek | ¥12.5 |"
    )
    safe_intro_table = adapter.sanitize_speaker_final_text(short_intro_table)
    _assert_speaker_safe_spoken_text(safe_intro_table)
    assert "OpenRouter" in safe_intro_table
    assert "$0" in safe_intro_table
    assert "DeepSeek" in safe_intro_table

    # 3. Field incident variant: prose + Markdown comparison table + summary
    doubao_table = (
        "豆包很适合日常问答和中文写作，响应快、语音交互也自然。\n\n"
        "| 维度 | 豆包 | 对比建议 |\n"
        "| --- | --- | --- |\n"
        "| 日常问答 | 响应快、接地气 | 日常主力很合适 |\n"
        "| 复杂推理 | 偶有幻觉 | 还是 Claude 更稳 |\n"
        "| 编程调试 | 轻量脚本够用 | 大项目建议换强模型 |\n\n"
        "总的来说，日常聊天用豆包很顺手，复杂推理还是 Claude 更稳。"
    )
    safe_doubao_table = adapter.sanitize_speaker_final_text(doubao_table, max_chars=240)
    _assert_speaker_safe_spoken_text(safe_doubao_table, max_chars=240)
    assert "豆包" in safe_doubao_table
    assert "Claude" in safe_doubao_table
    assert "|" not in safe_doubao_table
    assert "轻量脚本够用" not in safe_doubao_table

    # 4. Pure Markdown table (no prose) -> condense top rows without reciting entire table
    pure_table = (
        "| 模型 | 特点 | 适用场景 |\n"
        "| --- | --- | --- |\n"
        "| 豆包 | 语音自然、响应快 | 日常问答和中文写作 |\n"
        "| Claude | 逻辑严谨、写代码稳 | 复杂推理和长项目 |\n"
        "| DeepSeek | 性价比高 | 数学与代码辅助 |\n"
        "| 第四行模型 | 仅用于验证不逐行念表 | 应被略过 |"
    )
    safe_pure_table = adapter.sanitize_speaker_final_text(pure_table, max_chars=240)
    _assert_speaker_safe_spoken_text(safe_pure_table, max_chars=240)
    assert "豆包" in safe_pure_table
    assert "Claude" in safe_pure_table
    assert "|" not in safe_pure_table
    assert "第四行模型" not in safe_pure_table

    # 5. Code block + prose -> strip fenced code block & backticks, keep spoken explanation
    code_reply = (
        "你可以用 `json.loads` 直接解析这段字符串。\n\n"
        "```python\nimport json\ndata = json.loads(raw)\nprint(data)\n```\n\n"
        "如果解析报错，通常是因为里面混了单引号。"
    )
    safe_code = adapter.sanitize_speaker_final_text(code_reply)
    _assert_speaker_safe_spoken_text(safe_code)
    assert "json.loads" in safe_code
    assert "单引号" in safe_code
    assert "import json" not in safe_code
    assert "`" not in safe_code

    # 6. Code-block-only edge case -> spoken reply without forbidden meta-phrases
    code_only = "```python\ndef hello():\n    return 'world'\n```"
    safe_code_only = adapter.sanitize_speaker_final_text(code_only)
    _assert_speaker_safe_spoken_text(safe_code_only)

    # 7. Overlong repeated prose -> keeps opening 1-2 complete sentences, never truncates mid-sentence
    long_dump = "一、日记忆：" + ("这是一段很长的数据库结构说明。" * 30)
    safe_long = adapter.sanitize_speaker_final_text(long_dump, max_chars=240)
    _assert_speaker_safe_spoken_text(safe_long, max_chars=240)
    assert "一、日记忆" in safe_long
    assert "数据库结构说明" in safe_long

    # 8. Overlong single run-on sentence with commas -> clean clause-boundary ending
    runon = "豆包日常聊天挺顺手，语音响应也很快，" * 20
    safe_runon = adapter.sanitize_speaker_final_text(runon, max_chars=120)
    _assert_speaker_safe_spoken_text(safe_runon, max_chars=120)
    assert "豆包" in safe_runon

    # 9. Short normal spoken reply passes through unchanged
    normal_short = "查不到，登录态已经失效。"
    assert adapter.sanitize_speaker_final_text(normal_short) == normal_short

    # 10. End-to-end through on_decorating_result on speaker session
    star = plugin_main.LX04CompanionPlugin(
        plugin_main.Context(),
        config={"enable_speaker_system_prompt": True},
    )

    async def _run() -> None:
        ev = _FakePlatformEvent(platform_name="aiocqhttp", platform_id="lx04_onebot", message_id="msg-table")
        await star.on_agent_begin(ev, SimpleNamespace())
        await star.on_agent_done(ev, SimpleNamespace(run_end_reason="completed"), None)
        res = ev.set_result(table_reply)
        await star.on_decorating_result(ev)
        out = res.get_plain_text()
        assert adapter.TURN_COMPLETE_MARKER in out
        spoken = adapter.strip_turn_control_markers(out)
        _assert_speaker_safe_spoken_text(spoken)
        assert "OpenRouter" in spoken
        assert "$10.00" in spoken

        ev2 = _FakePlatformEvent(platform_name="aiocqhttp", platform_id="lx04_onebot", message_id="msg-doubao")
        await star.on_agent_begin(ev2, SimpleNamespace())
        await star.on_agent_done(ev2, SimpleNamespace(run_end_reason="completed"), None)
        res2 = ev2.set_result(doubao_table)
        await star.on_decorating_result(ev2)
        out2 = res2.get_plain_text()
        assert adapter.TURN_COMPLETE_MARKER in out2
        spoken2 = adapter.strip_turn_control_markers(out2)
        _assert_speaker_safe_spoken_text(spoken2)
        assert "豆包" in spoken2
        assert "Claude" in spoken2

    asyncio.run(_run())

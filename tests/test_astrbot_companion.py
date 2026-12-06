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
    for phrase in ("4寸", "短句", "Markdown", "语音", "8876", "HOME", "Nabu"):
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
    for phrase in ("4寸", "短句", "Markdown", "语音交互终端", "HOME", "Nabu"):
        assert phrase in ux_text

    proactive_text = adapter.load_skill_text("proactive-speak")
    for phrase in ("8876", "8875", "/v1/health", "/v1/show-orb", "/v1/speak", "/v1/stop", "HOME", "Nabu"):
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

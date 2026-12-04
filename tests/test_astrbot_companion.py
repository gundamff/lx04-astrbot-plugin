"""Standalone unit tests for lx04-astrbot-plugin (no live AstrBot or LX04 required)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adapter  # noqa: E402
import main as plugin_main  # noqa: E402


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
    assert "speaker_web_url" in schema
    assert "tts_chunk_chars" in schema
    assert "sync_orb_state" in schema

    manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["plugin_id"] == "astrbot-companion"
    assert manifest["platform"] == "astrbot"
    assert manifest["entrypoint"] == "adapter.py:AstrBotCompanionAdapter"
    assert manifest["status"] == "prototype"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "https://github.com/gundamff/lx04-onebot" in readme
    assert "https://github.com/gundamff/lx04-flash" in readme

    # Must NOT include DSH, Hermes, or quota-status-board plugins
    for forbidden in ("dsh-tavern-companion", "hermes-companion", "quota-status-board"):
        assert not (REPO_ROOT / forbidden).exists()
        assert not (REPO_ROOT / "plugins" / forbidden).exists()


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


def test_adapter_lifecycle_and_orb_push_against_local_http_server(tmp_path: Path) -> None:
    received: list[dict] = []

    class _MockSpeakerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"orb_state": "idle"}).encode("utf-8")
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
            assert probe["speaker_web"]["ok"] is True
            await companion.stop()
            st2 = await companion.status()
            assert st2.running is False

        asyncio.run(_lifecycle())

        # 3. AstrBot Star wrapper formats status report cleanly even outside live AstrBot
        star_plugin = plugin_main.LX04CompanionPlugin(
            plugin_main.Context(),
            config={
                "speaker_web_url": base_url,
                "astrbot_webui_url": base_url,
                "onebot_probe_url": base_url,
            },
        )
        report = star_plugin.format_status_report()
        assert "ok=True" in report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_load_local_toml_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "astrbot-companion.local.toml"
    cfg_file.write_text(
        'speaker_web_url = "http://192.168.1.50:8765"\ntts_chunk_chars = 60\n',
        encoding="utf-8",
    )
    loaded = adapter.load_plugin_local_config(cfg_file)
    assert loaded["speaker_web_url"] == "http://192.168.1.50:8765"
    assert loaded["tts_chunk_chars"] == 60

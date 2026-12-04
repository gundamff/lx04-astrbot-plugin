"""AstrBot companion adapter — standalone PC-testable helpers & lx04-onebot host contract.

Can be used in two ways without duplicating code:
1. Inside AstrBot (`main.py` imports the pure-stdlib helpers and adapter here).
2. Path-loaded by `lx04-onebot` via `plugin.json` (`adapter.py:AstrBotCompanionAdapter`).

When `lx04_onebot` is not installed in the Python environment (e.g. standalone AstrBot
installation or isolated unit tests), lightweight compatible fallback types are used.
"""

from __future__ import annotations

import json
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

try:
    from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
    from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest
except ImportError:
    class PluginInstallTarget(str, Enum):  # type: ignore[no-redef]
        SPEAKER = "speaker"
        PC = "pc"
        BOTH = "both"

    @dataclass(frozen=True)
    class PluginManifest:  # type: ignore[no-redef]
        plugin_id: str
        name: str
        platform: str
        version: str
        description: str
        supported_targets: tuple[PluginInstallTarget, ...] = (
            PluginInstallTarget.PC,
            PluginInstallTarget.SPEAKER,
        )
        default_target: PluginInstallTarget = PluginInstallTarget.PC
        status: str = "prototype"
        capabilities: tuple[str, ...] = ()
        entrypoint: str = ""
        extra: dict[str, Any] = field(default_factory=dict)

        @classmethod
        def from_dict(cls, data: dict[str, Any]) -> PluginManifest:
            raw_targets = data.get("supported_targets", ["pc", "speaker"])
            targets = tuple(PluginInstallTarget(str(t)) for t in raw_targets)
            default_target = PluginInstallTarget(str(data.get("default_target", "pc")))
            return cls(
                plugin_id=str(data["plugin_id"]),
                name=str(data["name"]),
                platform=str(data["platform"]),
                version=str(data.get("version", "0.2.0-prototype")),
                description=str(data.get("description", "")),
                supported_targets=targets,
                default_target=default_target,
                status=str(data.get("status", "prototype")),
                capabilities=tuple(str(c) for c in data.get("capabilities", [])),
                entrypoint=str(data.get("entrypoint", "")),
                extra=dict(data.get("extra", {})),
            )

    @dataclass(frozen=True)
    class PluginRuntimeStatus:  # type: ignore[no-redef]
        plugin_id: str
        platform: str
        install_target: PluginInstallTarget
        implemented: bool = False
        running: bool = False
        detail: str = ""

    class AgentPluginAdapter:  # type: ignore[no-redef]
        pass


_PLUGIN_DIR = Path(__file__).resolve().parent
_DEFAULT_LOCAL_CONFIG = Path("config/astrbot-companion.local.toml")

# Minimal orb mood keywords for PC preview (not a full NLP stack).
_EMOTION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("happy", ("哈哈", "太好了", "开心", "棒", "好的")),
    ("sad", ("抱歉", "难过", "可惜", "失败")),
    ("thinking", ("思考", "让我想想", "分析", "正在")),
    ("listening", ("请问", "你说", "我在听")),
)

_SPEAKER_ORB_STATES = frozenset({"idle", "listening", "thinking", "speaking", "error"})


def load_local_manifest(plugin_dir: Path | None = None) -> PluginManifest:
    """Load `plugin.json` colocated with this plugin repository."""
    manifest_file = (plugin_dir or _PLUGIN_DIR) / "plugin.json"
    if not manifest_file.is_file():
        raise RuntimeError(f"astrbot-companion plugin.json not found at {manifest_file}")
    raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    return PluginManifest.from_dict(raw)


def load_plugin_local_config(path: Path | None = None) -> dict[str, Any]:
    """Load gitignored local TOML configuration or return secret-free defaults."""
    candidate = path or _DEFAULT_LOCAL_CONFIG
    if not candidate.is_file():
        repo_local = _PLUGIN_DIR / "config" / "astrbot-companion.local.toml"
        if path is None and repo_local.is_file():
            candidate = repo_local
        else:
            return {
                "speaker_web_url": "http://127.0.0.1:8765",
                "astrbot_webui_url": "http://127.0.0.1:6185",
                "onebot_probe_url": "http://127.0.0.1:6199/",
                "tts_chunk_chars": 80,
                "sync_orb_state": False,
                "custom_commands": ["状态", "切换表情"],
            }
    with candidate.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def emotion_hint_from_text(text: str) -> str:
    """Infer a lightweight emotion/orb hint from reply text."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "idle"
    for mood, keywords in _EMOTION_RULES:
        for word in keywords:
            if word in cleaned:
                return mood
    return "speaking"


def normalize_speaker_orb_state(hint: str) -> str:
    """Map helper mood hints onto lx04-onebot's OrbDisplayState enum values."""
    cleaned = (hint or "").strip().lower()
    if cleaned in _SPEAKER_ORB_STATES:
        return cleaned
    if cleaned == "happy":
        return "speaking"
    if cleaned == "sad":
        return "error"
    return "idle"


def chunk_tts_text(text: str, max_chars: int = 80) -> list[str]:
    """Split long replies into sentence-aware chunks suitable for speaker TTS playback."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    limit = max(16, int(max_chars))
    chunks: list[str] = []
    buf = ""
    for ch in cleaned:
        buf += ch
        if len(buf) >= limit and ch in "。！？；\n.!?;":
            chunks.append(buf.strip())
            buf = ""
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def probe_http(url: str, *, timeout: float = 2.0) -> dict[str, Any]:
    """Check whether a local/LAN HTTP endpoint answers (no secrets sent)."""
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "status": int(resp.status), "url": url}
    except urllib.error.HTTPError as exc:
        # HTTPError means the port answered — useful reachability signal for PC wiring tests.
        return {"ok": True, "status": int(exc.code), "url": url, "detail": "http_error_but_reachable"}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "status": 0, "url": url, "detail": str(exc)}


def push_orb_state(
    speaker_web_url: str,
    state: str,
    subtitle: str | None = None,
    *,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Push an orb display state update to lx04-onebot's POST /api/orb/state endpoint."""
    base = (speaker_web_url or "http://127.0.0.1:8765").rstrip("/")
    endpoint = f"{base}/api/orb/state"
    orb_state = normalize_speaker_orb_state(state)
    payload: dict[str, Any] = {"state": orb_state}
    if subtitle is not None:
        payload["subtitle"] = subtitle
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            return {"ok": True, "status": int(resp.status), "url": endpoint, "orb_state": orb_state, "response": parsed}
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "status": 0, "url": endpoint, "orb_state": orb_state, "detail": str(exc)}


class AstrBotCompanionAdapter(AgentPluginAdapter):
    """PC-first AstrBot companion: reachability probes + emotion/TTS helpers; secrets stay local."""

    def __init__(self, manifest: PluginManifest | None = None) -> None:
        self._manifest = manifest or load_local_manifest()
        self._target = PluginInstallTarget.PC
        self._running = False
        self._config: dict[str, Any] = {}
        self._last_probe: dict[str, Any] = {}
        self._detail = "idle"

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    async def start(
        self,
        install_target: PluginInstallTarget = PluginInstallTarget.PC,
        config: dict[str, Any] | None = None,
    ) -> None:
        self._target = install_target
        local = load_plugin_local_config()
        merged = {**local, **(config or {})}
        self._config = merged
        speaker = str(merged.get("speaker_web_url") or "http://127.0.0.1:8765")
        webui = str(merged.get("astrbot_webui_url") or "http://127.0.0.1:6185")
        onebot = str(merged.get("onebot_probe_url") or "http://127.0.0.1:6199/")
        self._last_probe = {
            "speaker_web": probe_http(f"{speaker.rstrip('/')}/api/orb"),
            "webui": probe_http(webui),
            "onebot": probe_http(onebot),
            "emotion_demo": emotion_hint_from_text("好的，让我想想"),
            "tts_chunks_demo": chunk_tts_text(
                "第一句。第二句比较长一点用于分段。第三句。",
                max_chars=int(merged.get("tts_chunk_chars") or 80),
            ),
            "custom_commands": list(merged.get("custom_commands") or []),
        }
        self._running = True
        reachable = any(
            p.get("ok")
            for p in (self._last_probe["speaker_web"], self._last_probe["webui"], self._last_probe["onebot"])
        )
        self._detail = (
            f"pc helpers ready; reachable={reachable}; "
            f"probe={json.dumps(self._last_probe['webui'], ensure_ascii=False)}"
        )

    async def stop(self) -> None:
        self._running = False
        self._detail = "stopped"

    async def status(self) -> PluginRuntimeStatus:
        return PluginRuntimeStatus(
            plugin_id=self._manifest.plugin_id,
            platform=self._manifest.platform,
            install_target=self._target,
            implemented=True,
            running=self._running,
            detail=self._detail,
        )

    def last_probe(self) -> dict[str, Any]:
        return dict(self._last_probe)

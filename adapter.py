"""AstrBot companion adapter — standalone PC-testable helpers & lx04-onebot host contract.

Can be used in two ways without duplicating code:
1. Inside AstrBot (`main.py` imports the pure-stdlib helpers and adapter here).
2. Path-loaded by `lx04-onebot` via `plugin.json` (`adapter.py:AstrBotCompanionAdapter`).

When `lx04_onebot` is not installed in the Python environment (e.g. standalone AstrBot
installation or isolated unit tests), lightweight compatible fallback types are used.
"""

from __future__ import annotations

import json
import re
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
DEFAULT_SPEAKER_APK_PORT = 8876
DEFAULT_SPEAKER_APK_BASE_URL = "http://127.0.0.1:8876"

# Wire-level turn control protocol shared with lx04-onebot (Path B).
# AstrBot's aiocqhttp adapter serializes Plain components into OneBot v11
# `send_*_msg` text segments without forwarding arbitrary MessageEventResult
# attributes into `params`. Appending a strippable marker to the final speaker
# reply guarantees turn_complete reaches lx04-onebot across AstrBot versions;
# lx04-onebot strips the marker before TTS and captions.
TURN_COMPLETE_MARKER = "[[LX04_TURN_COMPLETE]]"
TURN_INTERMEDIATE_MARKER = "[[LX04_INTERMEDIATE]]"
DEFAULT_SPEAKER_MAX_REPLY_CHARS = 240
SPEAKER_LONG_REPLY_FALLBACK = (
    "结果内容较长或包含表格明细，不适合直接语音播报，请在 AstrBot 聊天记录里查看完整内容。"
)

_TURN_CONTROL_MARKER_RE = re.compile(
    r"(?:\[\[\s*LX04_(?:TURN_COMPLETE|INTERMEDIATE|TURN_CONTINUE)\s*\]\]"
    r"|\[\s*LX04:(?:TURN_COMPLETE|INTERMEDIATE|TURN_CONTINUE)\s*\]"
    r"|\[CQ:lx04[^\]]*\])",
    re.I,
)
_PIPE_TABLE_ROW_RE = re.compile(r"^\s*\|.+\|\s*$")
_PIPE_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_DOT_KV_LINE_RE = re.compile(r"^[^\n]{1,40}\s+·\s+[^\n]{1,80}$")
_DOT_TABLE_HEADER_RE = re.compile(r"(?:项目|通道|指标|名称|模型|平台)\s*·\s*(?:数值|状态|说明|结果|金额|用量)")
_CODE_FENCE_RE = re.compile(r"```")
_MARKDOWN_STRIP_RE = re.compile(r"[*_`~#>]+")


@dataclass(frozen=True)
class SkillDocument:
    """Loaded built-in skill or prompt markdown document."""

    skill_id: str
    title: str
    path: Path
    content: str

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
                "speaker_apk_base_url": DEFAULT_SPEAKER_APK_BASE_URL,
                "enable_speaker_system_prompt": True,
                "speaker_web_url": "http://127.0.0.1:8765",
                "astrbot_webui_url": "http://127.0.0.1:6185",
                "onebot_probe_url": "http://127.0.0.1:6199/",
                "tts_chunk_chars": 80,
                "sync_orb_state": False,
                "suppress_intermediate_tool_messages": True,
                "speaker_max_reply_chars": DEFAULT_SPEAKER_MAX_REPLY_CHARS,
                "emit_turn_control_actions": True,
                "forward_intermediate_as_thinking": False,
                "custom_commands": ["状态", "切换表情"],
            }
    with candidate.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def _extract_markdown_title(content: str, fallback: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title
    return fallback


def list_builtin_skills(plugin_dir: Path | None = None) -> list[SkillDocument]:
    """Load built-in markdown skills from `skills/*.md` relative to this plugin."""
    base_dir = plugin_dir or _PLUGIN_DIR
    skills_dir = base_dir / "skills"
    if not skills_dir.is_dir():
        return []
    docs: list[SkillDocument] = []
    for md_path in sorted(skills_dir.glob("*.md")):
        content = md_path.read_text(encoding="utf-8").strip()
        if not content:
            continue
        skill_id = md_path.stem
        title = _extract_markdown_title(content, skill_id)
        docs.append(SkillDocument(skill_id=skill_id, title=title, path=md_path, content=content))
    return docs


def load_skill_text(skill_name: str, plugin_dir: Path | None = None) -> str:
    """Load a single built-in skill or prompt markdown file by stem or relative name."""
    cleaned = (skill_name or "").strip()
    if not cleaned:
        raise ValueError("skill_name must not be empty")
    base_dir = plugin_dir or _PLUGIN_DIR
    filename = cleaned if cleaned.endswith(".md") else f"{cleaned}.md"
    for folder in ("skills", "prompts"):
        candidate = (base_dir / folder / filename).resolve()
        try:
            candidate.relative_to((base_dir / folder).resolve())
        except ValueError:
            continue
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip()
    raise FileNotFoundError(f"Built-in skill/prompt not found: {skill_name}")


def load_speaker_system_prompt(
    plugin_dir: Path | None = None,
    *,
    include_proactive_skill: bool = False,
) -> str:
    """Load the Chinese-primary LX04 4-inch speaker system prompt from package-relative files."""
    base_dir = plugin_dir or _PLUGIN_DIR
    prompt_candidates = (
        base_dir / "prompts" / "system_speaker_zh.md",
        base_dir / "skills" / "speaker-ux.md",
    )
    sections: list[str] = []
    for candidate in prompt_candidates:
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8").strip()
            if text:
                sections.append(text)
                break
    if include_proactive_skill:
        proactive_file = base_dir / "skills" / "proactive-speak.md"
        if proactive_file.is_file():
            proactive_text = proactive_file.read_text(encoding="utf-8").strip()
            if proactive_text:
                sections.append(proactive_text)
    return "\n\n".join(sections).strip()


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


def strip_turn_control_markers(text: str) -> str:
    """Remove any inline LX04 turn-control markers from reply text."""
    if not text:
        return ""
    return _TURN_CONTROL_MARKER_RE.sub("", text).strip()


def attach_turn_complete_marker(text: str) -> str:
    """Append the strippable LX04 turn-complete marker idempotently to a final reply."""
    cleaned = strip_turn_control_markers(text)
    if not cleaned:
        return TURN_COMPLETE_MARKER
    return f"{cleaned} {TURN_COMPLETE_MARKER}"


def is_unsuitable_for_speaker_tts(
    text: str,
    *,
    max_chars: int = DEFAULT_SPEAKER_MAX_REPLY_CHARS,
) -> bool:
    """Detect overly long, table-style ('项目 · 数值' / Markdown table), or code-block replies."""
    cleaned = strip_turn_control_markers(text)
    if not cleaned:
        return False
    if _CODE_FENCE_RE.search(cleaned):
        return True
    if _DOT_TABLE_HEADER_RE.search(cleaned):
        return True
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    pipe_rows = sum(1 for ln in lines if _PIPE_TABLE_ROW_RE.match(ln))
    has_pipe_sep = any(_PIPE_TABLE_SEP_RE.match(ln) for ln in lines)
    if has_pipe_sep or pipe_rows >= 3:
        return True
    dot_kv_rows = sum(1 for ln in lines if _DOT_KV_LINE_RE.match(ln))
    if dot_kv_rows >= 3:
        return True
    plain_len = len(_MARKDOWN_STRIP_RE.sub("", cleaned).strip())
    return plain_len > max(80, int(max_chars))


def sanitize_speaker_final_text(
    text: str,
    *,
    max_chars: int = DEFAULT_SPEAKER_MAX_REPLY_CHARS,
    fallback_text: str = SPEAKER_LONG_REPLY_FALLBACK,
) -> str:
    """Lightweight speaker safety net: replace overlong/table dumps with one clean sentence.

    Never truncates mid-sentence; concise normal spoken replies pass through unchanged.
    """
    cleaned = strip_turn_control_markers(text)
    if not cleaned:
        return ""
    if is_unsuitable_for_speaker_tts(cleaned, max_chars=max_chars):
        return fallback_text
    return cleaned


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


def normalize_speaker_apk_url(
    speaker_url: str,
    *,
    default_port: int = DEFAULT_SPEAKER_APK_PORT,
) -> str:
    """Normalize a Speaker APK LAN base URL (defaulting to port 8876)."""
    raw = (speaker_url or "").strip()
    if not raw:
        raise ValueError("speaker_url is required (e.g. http://192.168.31.80:8876)")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    trimmed = raw.rstrip("/")
    scheme_sep = trimmed.find("://")
    authority = trimmed[scheme_sep + 3 :]
    if "/" in authority:
        authority = authority.split("/", 1)[0]
    if ":" not in authority:
        return f"{trimmed[: scheme_sep + 3]}{authority}:{default_port}"
    return f"{trimmed[: scheme_sep + 3]}{authority}"


class SpeakerApkClient:
    """Pure-stdlib HTTP client for the LX04 Speaker APK LAN API (`:8876`).

    Calls `http://<speaker-ip>:8876/v1/*` directly (health, show-orb, speak, stop).
    Host `:8875` is assist-only and is intentionally not used as the public proactive-speak entry.
    """

    def __init__(self, speaker_url: str = DEFAULT_SPEAKER_APK_BASE_URL, *, timeout: float = 30.0) -> None:
        self.base_url = normalize_speaker_apk_url(speaker_url)
        self.timeout = float(timeout)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else {}
                return parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            detail = body or str(exc)
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    detail = str(parsed.get("detail") or parsed.get("error") or detail)
            except Exception:
                pass
            raise RuntimeError(f"Speaker APK HTTP {exc.code} on {method} {path}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise RuntimeError(f"Speaker APK unreachable at {self.base_url}: {reason}") from exc

    def health(self) -> dict[str, Any]:
        """GET /v1/health."""
        return self._request_json("GET", "/v1/health")

    def show_orb(
        self,
        *,
        state: str = "thinking",
        subtitle: str | None = None,
        user_text: str | None = None,
        thinking_detail: str | None = None,
        keep_orb: bool = True,
        source: str = "astrbot",
        host_origin: str | None = None,
    ) -> dict[str, Any]:
        """POST /v1/show-orb."""
        payload: dict[str, Any] = {
            "state": normalize_speaker_orb_state(state),
            "keep_orb": bool(keep_orb),
            "source": source,
        }
        if subtitle is not None:
            payload["subtitle"] = subtitle
        if user_text is not None:
            payload["user_text"] = user_text
        if thinking_detail is not None:
            payload["thinking_detail"] = thinking_detail
        if host_origin:
            payload["host_origin"] = host_origin
        return self._request_json("POST", "/v1/show-orb", payload)

    def speak(
        self,
        text: str = "",
        *,
        audio_url: str | None = None,
        reply_text: str | None = None,
        user_text: str | None = None,
        subtitle: str | None = None,
        keep_orb: bool = True,
        state: str | None = None,
        source: str = "astrbot",
        thinking_detail: str | None = None,
        host_origin: str | None = None,
    ) -> dict[str, Any]:
        """POST /v1/speak."""
        if not (text or "").strip() and not (audio_url or "").strip():
            raise ValueError("Either text or audio_url must be provided")
        payload: dict[str, Any] = {
            "keep_orb": bool(keep_orb),
            "source": source,
        }
        if text:
            payload["text"] = text
        if audio_url:
            payload["audio_url"] = audio_url
        if reply_text is not None:
            payload["reply_text"] = reply_text
        if subtitle is not None:
            payload["subtitle"] = subtitle
        if user_text is not None:
            payload["user_text"] = user_text
        if state:
            payload["state"] = normalize_speaker_orb_state(state)
        if thinking_detail is not None:
            payload["thinking_detail"] = thinking_detail
        if host_origin:
            payload["host_origin"] = host_origin
        return self._request_json("POST", "/v1/speak", payload)

    def stop(self) -> dict[str, Any]:
        """POST /v1/stop."""
        return self._request_json("POST", "/v1/stop", {})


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
        speaker_apk = normalize_speaker_apk_url(
            str(merged.get("speaker_apk_base_url") or DEFAULT_SPEAKER_APK_BASE_URL)
        )
        speaker = str(merged.get("speaker_web_url") or "http://127.0.0.1:8765")
        webui = str(merged.get("astrbot_webui_url") or "http://127.0.0.1:6185")
        onebot = str(merged.get("onebot_probe_url") or "http://127.0.0.1:6199/")
        skills = list_builtin_skills()
        system_prompt_enabled = bool(merged.get("enable_speaker_system_prompt", True))
        system_prompt = load_speaker_system_prompt() if system_prompt_enabled else ""
        self._last_probe = {
            "speaker_apk": probe_http(f"{speaker_apk}/v1/health"),
            "speaker_web": probe_http(f"{speaker.rstrip('/')}/api/orb"),
            "webui": probe_http(webui),
            "onebot": probe_http(onebot),
            "emotion_demo": emotion_hint_from_text("好的，让我想想"),
            "tts_chunks_demo": chunk_tts_text(
                "第一句。第二句比较长一点用于分段。第三句。",
                max_chars=int(merged.get("tts_chunk_chars") or 80),
            ),
            "custom_commands": list(merged.get("custom_commands") or []),
            "system_prompt_enabled": system_prompt_enabled,
            "system_prompt_chars": len(system_prompt),
            "skills": [doc.title for doc in skills],
        }
        self._running = True
        reachable = any(
            p.get("ok")
            for p in (
                self._last_probe["speaker_apk"],
                self._last_probe["speaker_web"],
                self._last_probe["webui"],
                self._last_probe["onebot"],
            )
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

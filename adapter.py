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

_CODE_BLOCK_RE = re.compile(r"```[^\n]*\n.*?```", re.DOTALL)
_UNCLOSED_CODE_BLOCK_RE = re.compile(r"```.*$", re.DOTALL)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:https?://|mailto:|/)[^)]+\)")
_BARE_URL_RE = re.compile(r"https?://\S+")
_MD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_BOLD_STAR_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"__([^_\n]+)__")
_MD_STRIKE_RE = re.compile(r"~~([^~\n]+)~~")
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$")
_MD_QUOTE_RE = re.compile(r"^\s*>\s?")
_MD_HR_RE = re.compile(r"^\s*([-*_])\s*\1\s*\1[\s\-*_]*$")
_MD_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•●▪▸]+|\d+[.)、])\s+")
_MD_SYNTAX_DETECT_RE = re.compile(
    r"(?:```|\*\*[^*\n]+\*\*|__[^_\n]+__|~~[^~\n]+~~|`[^`\n]+`|\[[^\]]+\]\((?:https?://|mailto:|/)[^)]+\)"
    r"|^\s*#{1,6}\s+\S|^\s*>\s+\S|^\s*[-*•]\s+\S|^\s*([-*_])\s*\1\s*\1[\s\-*_]*$)",
    re.MULTILINE,
)
_PIPE_HEADER_HINT_RE = re.compile(
    r"^(?:项目|维度|指标|名称|模型|平台|通道|对比|参数|字段|类别|类型|数值|状态|说明|特点|优势|优点|缺点|短板|场景|适用场景|建议|备注|结果|金额|用量)$"
)
_GENERIC_LEADIN_RE = re.compile(
    r"^(?:以下|下面|具体|详细|对比|结果|详情|明细|汇总|总结|主要|核心)[^\n]{0,24}[：:]$"
)
_SHORT_FILLER_RE = re.compile(
    r"^(?:查完了|查到了|好了|好的|明白|明白了|来看一下|帮你查了一下|整理好了)[。！!.]?$"
)
_TRAILING_LEADIN_SUFFIX_RE = re.compile(r"(?:如下|如下所示|见下表|如下表)?[：:]+$")
_VALUE_START_RE = re.compile(r"^[\$¥￥\d+\-%约共无暂正异可不]")
_SENTENCE_END_CHARS = "。！？!?"
_CLOSING_WRAP_CHARS = "”\"’'」』）)]"
_SPOKEN_CODE_ONLY_NOTICE = "这段内容主要是代码示例，需要我用口语给你讲讲思路吗？"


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


def _clean_inline_markdown(text: str) -> str:
    """Strip inline Markdown syntax while preserving readable spoken text."""
    s = _MD_IMAGE_RE.sub("", text)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _BARE_URL_RE.sub("", s)
    s = _MD_INLINE_CODE_RE.sub(r"\1", s)
    s = _MD_BOLD_STAR_RE.sub(r"\1", s)
    s = _MD_BOLD_UNDER_RE.sub(r"\1", s)
    s = _MD_STRIKE_RE.sub(r"\1", s)
    s = _MD_ITALIC_STAR_RE.sub(r"\1", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip()


def _split_sentences(text: str) -> list[str]:
    """Split Chinese/English mixed text into complete sentences without breaking decimals or identifiers."""
    if not text:
        return []
    sentences: list[str] = []
    buf: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        buf.append(ch)
        is_end = False
        if ch in "。！？!?":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt not in "。！？!?…":
                is_end = True
        elif ch == ".":
            prev = text[i - 1] if i > 0 else ""
            nxt = text[i + 1] if i + 1 < n else ""
            if prev != "." and nxt != "." and not prev.isdigit() and (not nxt or nxt.isspace()):
                is_end = True
        if is_end:
            while i + 1 < n and text[i + 1] in _CLOSING_WRAP_CHARS:
                i += 1
                buf.append(text[i])
            sent = "".join(buf).strip()
            if sent:
                sentences.append(sent)
            buf = []
        i += 1
    tail = "".join(buf).strip()
    if tail:
        sentences.append(tail)
    return sentences


def _needs_space_between(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return left[-1].isascii() and left[-1].isalnum() and right[0].isascii() and right[0].isalnum()


def _join_sentences(sentences: list[str]) -> str:
    out = ""
    for sent in sentences:
        part = sent.strip()
        if not part:
            continue
        if not out:
            out = part
        elif _needs_space_between(out, part) or (out[-1] in ".!?" and part[0].isascii()):
            out = f"{out} {part}"
        else:
            out = f"{out}{part}"
    return out


def _ensure_terminal_punctuation(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = re.sub(r"[：:，,；;、…]+$", "", cleaned).strip()
    cleaned = re.sub(r"\.{2,}$", "", cleaned).strip()
    if not cleaned:
        return ""
    if cleaned[-1] in _SENTENCE_END_CHARS or (
        len(cleaned) >= 2 and cleaned[-1] in _CLOSING_WRAP_CHARS and cleaned[-2] in _SENTENCE_END_CHARS
    ):
        return cleaned
    return f"{cleaned}。"


def _trim_long_sentence_at_clause(sentence: str, limit: int) -> str:
    """Trim an overlong single sentence cleanly at a clause boundary without ellipsis or mid-clause cuts."""
    cleaned = sentence.strip()
    if len(cleaned) <= limit:
        return _ensure_terminal_punctuation(cleaned)
    budget = max(16, limit - 1)
    head = cleaned[:budget]
    for sep_group in ("；;", "，,", "、"):
        cut = max(head.rfind(ch) for ch in sep_group)
        if cut >= max(12, budget // 3):
            return _ensure_terminal_punctuation(head[:cut])
    space_cut = head.rfind(" ")
    if space_cut >= max(12, budget // 2):
        return _ensure_terminal_punctuation(head[:space_cut])
    return _ensure_terminal_punctuation(head)


def _select_spoken_sentences(
    sentences: list[str],
    *,
    max_chars: int,
    max_sentences: int = 2,
) -> str:
    """Keep the leading 1-2 complete sentences within `max_chars` without mid-sentence truncation."""
    limit = max(80, int(max_chars))
    usable = [s.strip() for s in sentences if s and s.strip()]
    if not usable:
        return ""
    filtered = [s for s in usable if not _GENERIC_LEADIN_RE.match(s)]
    if filtered:
        usable = filtered
    non_filler = [s for s in usable if not _SHORT_FILLER_RE.match(s)]
    if non_filler:
        usable = non_filler

    selected: list[str] = []
    for sent in usable:
        if len(selected) >= max_sentences:
            current = _join_sentences(selected)
            if len(current) >= 20 or len(selected) >= max_sentences + 1:
                break
        candidate = _join_sentences([*selected, sent])
        if len(candidate) <= limit:
            selected.append(sent)
            continue
        if not selected:
            return _trim_long_sentence_at_clause(sent, limit)
        break
    return _ensure_terminal_punctuation(_join_sentences(selected))


def _is_pipe_header_row(cells: list[str]) -> bool:
    non_empty = [c.strip() for c in cells if c.strip()]
    if not non_empty:
        return True
    hits = sum(1 for c in non_empty if _PIPE_HEADER_HINT_RE.match(c))
    return hits >= max(1, (len(non_empty) + 1) // 2)


def _format_table_row_spoken(cells: list[str]) -> str:
    clean_cells = [c.strip().rstrip("：:") for c in cells if c and c.strip() and not _MD_HR_RE.match(c)]
    if not clean_cells:
        return ""
    if len(clean_cells) == 1:
        return clean_cells[0]
    if len(clean_cells) == 2:
        key, val = clean_cells
        if _VALUE_START_RE.match(val):
            return f"{key} {val}"
        return f"{key}，{val}"
    head = clean_cells[0]
    rest = "，".join(clean_cells[1:3])
    return f"{head}，{rest}"


def _summarize_table_rows(rows: list[list[str]], *, max_chars: int) -> str:
    """Condense table or '项目 · 数值' rows into one concise spoken sentence (never reciting full tables)."""
    clauses = [_format_table_row_spoken(r) for r in rows]
    clauses = [c for c in clauses if c]
    if not clauses:
        return ""
    is_multi_col = any("，" in c for c in clauses[:3])
    max_items = 2 if is_multi_col else 3
    sep = "；" if is_multi_col else "，"
    limit = max(60, int(max_chars))

    picked: list[str] = []
    for clause in clauses[:max_items]:
        candidate = sep.join([*picked, clause])
        if len(candidate) + 1 <= limit:
            picked.append(clause)
        elif not picked:
            return _trim_long_sentence_at_clause(clause, limit)
        else:
            break
    return _ensure_terminal_punctuation(sep.join(picked))


def _has_terminal_end(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    return s[-1] in _SENTENCE_END_CHARS or (
        len(s) >= 2 and s[-1] in _CLOSING_WRAP_CHARS and s[-2] in _SENTENCE_END_CHARS
    )


def _extract_spoken_summary(cleaned: str, *, max_chars: int, force_condense: bool) -> str:
    """Extract natural, TTS-safe spoken Chinese directly from the original reply."""
    limit = max(80, int(max_chars))
    had_code_block = bool(_CODE_FENCE_RE.search(cleaned))
    without_code = _CODE_BLOCK_RE.sub("\n", cleaned)
    without_code = _UNCLOSED_CODE_BLOCK_RE.sub("\n", without_code)

    raw_lines = without_code.splitlines()
    dot_kv_total = sum(1 for ln in raw_lines if _DOT_KV_LINE_RE.match(ln.strip()))
    saw_dot_header = any(_DOT_TABLE_HEADER_RE.search(ln.strip()) for ln in raw_lines)

    prose_sentences: list[str] = []
    subject_labels: list[str] = []
    table_groups: list[list[list[str]]] = []
    para_buf: list[str] = []

    def _flush_paragraph() -> None:
        if not para_buf:
            return
        merged = ""
        for part in para_buf:
            if not merged:
                merged = part
            elif _needs_space_between(merged, part):
                merged = f"{merged} {part}"
            else:
                merged = f"{merged}{part}"
        para_buf.clear()
        merged = merged.strip()
        if not merged:
            return
        if _GENERIC_LEADIN_RE.match(merged):
            return
        if merged.endswith(("：", ":")) and not any(ch in merged for ch in _SENTENCE_END_CHARS):
            label = _TRAILING_LEADIN_SUFFIX_RE.sub("", merged).strip()
            if label and not _GENERIC_LEADIN_RE.match(f"{label}："):
                subject_labels.append(label)
            return
        if not _has_terminal_end(merged) and len(merged) <= 40:
            if any(ch in merged for ch in _SENTENCE_END_CHARS):
                parts = _split_sentences(merged)
                for part in parts[:-1]:
                    if not _GENERIC_LEADIN_RE.match(part):
                        prose_sentences.append(part)
                tail = parts[-1].strip()
                if tail and not _GENERIC_LEADIN_RE.match(tail):
                    subject_labels.append(tail)
            else:
                subject_labels.append(merged)
            return
        prose_sentences.extend(_split_sentences(merged))

    i = 0
    n = len(raw_lines)
    while i < n:
        stripped = raw_lines[i].strip()
        if not stripped or _MD_HR_RE.match(stripped):
            _flush_paragraph()
            i += 1
            continue

        if _DOT_TABLE_HEADER_RE.search(stripped):
            _flush_paragraph()
            saw_dot_header = True
            i += 1
            continue

        if _PIPE_TABLE_ROW_RE.match(stripped) or _PIPE_TABLE_SEP_RE.match(stripped):
            _flush_paragraph()
            block_rows: list[list[str]] = []
            sep_index: int | None = None
            while i < n:
                cur = raw_lines[i].strip()
                if _PIPE_TABLE_SEP_RE.match(cur):
                    if sep_index is None:
                        sep_index = len(block_rows)
                    i += 1
                    continue
                if _PIPE_TABLE_ROW_RE.match(cur):
                    inner = cur.strip("|")
                    cells = [_clean_inline_markdown(c) for c in inner.split("|")]
                    block_rows.append(cells)
                    i += 1
                    continue
                break
            if sep_index is not None and sep_index > 0:
                block_rows = block_rows[sep_index:]
            elif block_rows and _is_pipe_header_row(block_rows[0]):
                block_rows = block_rows[1:]
            if block_rows:
                table_groups.append(block_rows)
            continue

        if _DOT_KV_LINE_RE.match(stripped) and (saw_dot_header or dot_kv_total >= 2):
            _flush_paragraph()
            kv_rows: list[list[str]] = []
            while i < n:
                cur = raw_lines[i].strip()
                if not cur:
                    i += 1
                    break
                if _DOT_TABLE_HEADER_RE.search(cur):
                    i += 1
                    continue
                if _DOT_KV_LINE_RE.match(cur):
                    parts = re.split(r"\s+·\s+", cur, maxsplit=1)
                    kv_rows.append([_clean_inline_markdown(p) for p in parts])
                    i += 1
                    continue
                break
            if kv_rows:
                table_groups.append(kv_rows)
            continue

        heading_match = _MD_HEADING_RE.match(stripped)
        if heading_match:
            _flush_paragraph()
            heading_text = _clean_inline_markdown(heading_match.group(1))
            if heading_text and not _GENERIC_LEADIN_RE.match(f"{heading_text}："):
                subject_labels.append(heading_text)
            i += 1
            continue

        unquoted = _MD_QUOTE_RE.sub("", stripped).strip()
        is_list_item = bool(_MD_LIST_PREFIX_RE.match(unquoted))
        item_text = _MD_LIST_PREFIX_RE.sub("", unquoted).strip() if is_list_item else unquoted
        item_text = _clean_inline_markdown(item_text)
        if not item_text:
            i += 1
            continue
        if is_list_item:
            _flush_paragraph()
            prose_sentences.extend(_split_sentences(_ensure_terminal_punctuation(item_text)))
        else:
            para_buf.append(item_text)
        i += 1

    _flush_paragraph()

    substantive_prose = [
        s
        for s in prose_sentences
        if not _SHORT_FILLER_RE.match(s)
        and not _GENERIC_LEADIN_RE.match(s)
        and _has_terminal_end(s)
        and len(s) >= 12
    ]

    if substantive_prose:
        if not force_condense and not table_groups and not had_code_block:
            joined_all = _join_sentences(prose_sentences)
            if len(joined_all) <= limit:
                return _ensure_terminal_punctuation(joined_all)
        selected_prose = _select_spoken_sentences(prose_sentences, max_chars=limit, max_sentences=2)
        if table_groups and len(selected_prose) < 25:
            remaining_budget = limit - len(selected_prose)
            if remaining_budget >= 40:
                table_spoken = _summarize_table_rows(table_groups[0], max_chars=remaining_budget)
                if table_spoken:
                    return _join_sentences([selected_prose, table_spoken])
        return selected_prose

    if table_groups:
        first_rows = table_groups[0]
        label = next((lbl for lbl in subject_labels if lbl and not _SHORT_FILLER_RE.match(lbl)), "")
        if label:
            table_budget = max(60, limit - len(label) - 1)
            table_spoken = _summarize_table_rows(first_rows, max_chars=table_budget)
            if table_spoken:
                return f"{label}，{table_spoken}"
        table_spoken = _summarize_table_rows(first_rows, max_chars=limit)
        if table_spoken:
            return table_spoken

    if prose_sentences:
        return _select_spoken_sentences(prose_sentences, max_chars=limit, max_sentences=2)

    if subject_labels:
        return _select_spoken_sentences(
            [_ensure_terminal_punctuation(lbl) for lbl in subject_labels],
            max_chars=limit,
            max_sentences=2,
        )

    if had_code_block:
        return _SPOKEN_CODE_ONLY_NOTICE
    return ""


def sanitize_speaker_final_text(
    text: str,
    *,
    max_chars: int = DEFAULT_SPEAKER_MAX_REPLY_CHARS,
) -> str:
    """Speaker safety net: extract concise, TTS-safe spoken text from the original reply.

    - Concise normal spoken replies pass through unchanged.
    - Strips Markdown, code fences, and table separator lines.
    - Condenses Markdown tables / '项目 · 数值' blocks into natural speech instead of reading tables.
    - Trims overlong replies to the leading 1-2 complete sentences within `max_chars` without
      mid-sentence truncation.
    - Never substitutes meta-notices telling the user to read chat history in AstrBot.
    """
    cleaned = strip_turn_control_markers(text)
    if not cleaned:
        return ""
    unsuitable = is_unsuitable_for_speaker_tts(cleaned, max_chars=max_chars)
    if not unsuitable and not _MD_SYNTAX_DETECT_RE.search(cleaned):
        return cleaned
    return _extract_spoken_summary(cleaned, max_chars=max_chars, force_condense=unsuitable)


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

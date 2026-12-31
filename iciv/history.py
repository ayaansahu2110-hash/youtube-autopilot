"""History store for novelty checking against history/used_topics.json."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from iciv.config import ICIVSettings, get_settings

_NORMALIZE_RE = re.compile(r"[^a-z0-9\s]+")
_HASHTAG_RE = re.compile(r"#\w+")

# Common title framing words stripped before similarity comparisons so unrelated
# topics like "Why the Taos Hum..." vs "Why the Moon Moves..." never false-positive.
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "could", "did",
        "do", "does", "for", "from", "has", "have", "how", "in", "into", "is", "it",
        "its", "more", "most", "never", "not", "of", "on", "or", "our", "out", "really",
        "secret", "secrets", "so", "than", "that", "the", "their", "them", "there",
        "these", "this", "to", "turn", "turns", "turned", "up", "was", "were", "what",
        "when", "where", "which", "who", "why", "will", "with", "without", "worlds",
        "world", "you", "your", "physics", "science", "history", "engineering", "facts",
        "fact", "mystery", "paradox", "explained",
    }
)


def normalize_topic(text: str) -> str:
    cleaned = _HASHTAG_RE.sub("", text.lower())
    cleaned = _NORMALIZE_RE.sub(" ", cleaned)
    return " ".join(cleaned.split())


def _content_tokens(text: str) -> set[str]:
    return {
        tok for tok in normalize_topic(text).split()
        if len(tok) >= 3 and tok not in _STOPWORDS
    }


def load_used_topics(settings: ICIVSettings | None = None) -> list[str]:
    """Load unique used topic strings from history/used_topics.json (with legacy fallback)."""
    cfg = settings or get_settings()
    seen: dict[str, str] = {}

    if cfg.used_topics_path.exists():
        try:
            data = json.loads(cfg.used_topics_path.read_text(encoding="utf-8"))
            raw_items = data.get("topics", []) if isinstance(data, dict) else data
            for item in raw_items:
                topic = (
                    str(item.get("topic") or item.get("title") or "").strip()
                    if isinstance(item, dict)
                    else str(item).strip()
                )
                if topic:
                    seen.setdefault(normalize_topic(topic), topic)
        except (OSError, json.JSONDecodeError):
            pass
    elif cfg.legacy_history_path.exists():
        try:
            legacy = json.loads(cfg.legacy_history_path.read_text(encoding="utf-8"))
            for item in legacy.get("topics", []) + legacy.get("videos", []):
                topic = str(item.get("topic") or item.get("title") or "").strip()
                if topic:
                    seen.setdefault(normalize_topic(topic), topic)
        except (OSError, json.JSONDecodeError):
            pass

    return list(seen.values())


def similarity_against_history(candidate_title: str, used_topics: list[str]) -> tuple[float, str | None]:
    """Return (max_similarity_0_to_1, closest_topic) using boilerplate-stripped matching."""
    cand_norm = normalize_topic(candidate_title)
    if not cand_norm:
        return 0.0, None
    cand_tokens = _content_tokens(candidate_title)
    cand_core = " ".join(sorted(cand_tokens)) if cand_tokens else cand_norm

    best_sim = 0.0
    best_match: str | None = None
    for past in used_topics:
        past_norm = normalize_topic(past)
        if not past_norm:
            continue
        if cand_norm == past_norm:
            return 1.0, past

        past_tokens = _content_tokens(past)
        if not cand_tokens or not past_tokens:
            score = SequenceMatcher(None, cand_norm, past_norm).ratio() * 0.6
        else:
            inter = cand_tokens & past_tokens
            jaccard = len(inter) / max(1, len(cand_tokens | past_tokens))
            containment = len(inter) / max(1, min(len(cand_tokens), len(past_tokens)))
            past_core = " ".join(sorted(past_tokens))
            core_seq = SequenceMatcher(None, cand_core, past_core).ratio()
            # Require real conceptual overlap for high scores; single shared generic word won't spike.
            if len(inter) == 0:
                score = core_seq * 0.35
            elif len(inter) == 1:
                score = min(0.45, max(jaccard, core_seq * 0.55))
            else:
                score = max(jaccard, containment * 0.85, core_seq * 0.80)

        if score > best_sim:
            best_sim = score
            best_match = past
    return round(best_sim, 3), best_match


def append_used_topic(
    topic: str,
    *,
    run_id: str,
    video_format: str = "shorts",
    settings: ICIVSettings | None = None,
) -> Path:
    """Append a winning topic to history/used_topics.json without touching legacy state."""
    cfg = settings or get_settings()
    path = cfg.used_topics_path
    path.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "channel": "CurioAxiom",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "topics": [],
    }
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
                payload.setdefault("topics", [])
        except (OSError, json.JSONDecodeError):
            pass

    cand_norm = normalize_topic(topic)
    existing_norms = {
        normalize_topic(str(item.get("topic", "") if isinstance(item, dict) else item))
        for item in payload["topics"]
    }
    if cand_norm not in existing_norms:
        payload["topics"].append(
            {
                "topic": topic.strip(),
                "format": video_format,
                "run_id": run_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source": "iciv_pipeline",
            }
        )
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path

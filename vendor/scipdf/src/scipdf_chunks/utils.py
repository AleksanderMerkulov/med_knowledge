from __future__ import annotations
import hashlib, re
from pathlib import Path


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def stable_doc_id(path: Path) -> str:
    # ID стабилен для неизменившегося файла и не зависит от его имени.
    h = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return f"doc_{h}"


def short_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def estimate_tokens(text: str) -> int:
    # Детерминированная оценка для ограничения размера chunks.
    # Для реального LLM позднее можно заменить на tokenizer конкретной модели.
    pieces = re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE)
    return max(1, int(round(len(pieces) * 1.15)))


def unique_keep_order(values):
    seen = set(); out = []
    for v in values:
        if v is not None and v not in seen:
            seen.add(v); out.append(v)
    return out

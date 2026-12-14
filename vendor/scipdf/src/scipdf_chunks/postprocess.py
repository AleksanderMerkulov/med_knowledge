from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .models import Chunk
from .utils import estimate_tokens, short_hash, unique_keep_order


@dataclass
class PostprocessConfig:
    tiny_tokens: int = 40
    noise_max_tokens: int = 18
    sentence_repair_max_tokens: int = 1200


def _looks_incomplete(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    return not bool(re.search(r"[.!?…][\]\)\"'»”’]*$", t))


def _starts_lower(text: str) -> bool:
    t = (text or "").lstrip()
    for ch in t:
        if ch.isalpha():
            return ch.islower()
        if ch.isdigit():
            return False
    return False


def _is_noise(text: str, token_count: int) -> tuple[bool, str | None]:
    if token_count > 18:
        return False, None
    toks = re.findall(r"[A-Za-zА-Яа-яЁё]+", text or "")
    if not toks:
        return True, "no_alphabetic_tokens"
    singles = sum(len(t) == 1 for t in toks)
    if len(toks) >= 3 and singles / len(toks) >= 0.55:
        return True, "mostly_single_letter_tokens"
    alnum = sum(ch.isalnum() for ch in text)
    printable = sum(not ch.isspace() for ch in text)
    if printable and alnum / printable < 0.45:
        return True, "low_alnum_ratio"
    return False, None



def _section_key(path: list[str]) -> tuple[str, ...]:
    return tuple(re.sub(r"^#+\s*", "", (x or "").strip()).lower() for x in (path or []) if (x or "").strip())


def _compatible_sections(a: Chunk, b: Chunk) -> bool:
    ka, kb = _section_key(a.section_path), _section_key(b.section_path)
    return ka == kb or not ka or not kb

def _merge_text_chunks(a: Chunk, b: Chunk) -> Chunk:
    text = (a.chunk.rstrip() + " " + b.chunk.lstrip()).strip()
    strategy = a.strategy
    prefix = "hyb" if strategy.startswith("hybrid") else "sem"
    # Preserve the earlier sequence component where possible; hash changes deterministically.
    parts = a.chunk_id.split("_")
    seq = next((p for p in parts if p.isdigit() and len(p) == 4), "0000")
    cid = f"{a.document_id}_{prefix}_{seq}_{short_hash(text)}"
    section = a.section_path if a.section_path == b.section_path else unique_keep_order(a.section_path + b.section_path)
    meta = dict(a.metadata)
    meta["postprocess_merged_tiny"] = True
    meta["postprocess_merged_chunk_ids"] = unique_keep_order(
        list(meta.get("postprocess_merged_chunk_ids") or []) + [a.chunk_id, b.chunk_id]
    )
    return Chunk(
        chunk_id=cid, document_id=a.document_id, strategy=strategy, chunk_type="text", chunk=text,
        context_before=a.context_before, context_after=b.context_after,
        section_path=section, pages=sorted(set(a.pages + b.pages)),
        source_block_ids=unique_keep_order(a.source_block_ids + b.source_block_ids),
        source_sentence_ids=unique_keep_order(a.source_sentence_ids + b.source_sentence_ids),
        token_count_estimate=estimate_tokens(text), char_count=len(text), metadata=meta,
    )


def postprocess_chunks(chunks: list[Chunk], config: PostprocessConfig | None = None) -> tuple[list[Chunk], dict[str, Any], list[dict[str, Any]]]:
    """Conservative final pass shared by Hybrid and Semantic.

    - removes tiny obvious OCR/layout garbage from the delivered chunk stream but records it;
    - merges tiny page-boundary continuations only when adjacent text chunks have compatible section
      context and the linguistic boundary looks unfinished;
    - never crosses table/figure boundaries.
    """
    cfg = config or PostprocessConfig()
    discarded: list[dict[str, Any]] = []
    clean: list[Chunk] = []
    for c in chunks:
        if c.chunk_type == "text" and c.token_count_estimate <= cfg.noise_max_tokens:
            bad, reason = _is_noise(c.chunk, c.token_count_estimate)
            if bad:
                discarded.append({"chunk": c.model_dump(mode="json"), "reason": reason})
                continue
        clean.append(c)

    # First repair clear sentence boundaries regardless of whether the left fragment is tiny.
    # This catches two-column/layout splits such as "...that is" + "grade 0 ..." while still
    # respecting table/figure barriers and a generous safety cap.
    repaired: list[Chunk] = []
    sentence_repairs = 0
    i = 0
    while i < len(clean):
        cur = clean[i]
        if (cur.chunk_type == "text" and i + 1 < len(clean)):
            nxt = clean[i + 1]
            combined = cur.token_count_estimate + nxt.token_count_estimate
            if (nxt.chunk_type == "text" and _compatible_sections(cur, nxt) and
                _looks_incomplete(cur.chunk) and _starts_lower(nxt.chunk) and
                combined <= cfg.sentence_repair_max_tokens):
                repaired.append(_merge_text_chunks(cur, nxt)); sentence_repairs += 1; i += 2; continue
        repaired.append(cur); i += 1

    out: list[Chunk] = []
    merges = 0
    i = 0
    clean = repaired
    while i < len(clean):
        cur = clean[i]
        if cur.chunk_type != "text" or cur.token_count_estimate >= cfg.tiny_tokens:
            out.append(cur); i += 1; continue

        merged = False
        # Prefer joining to the next chunk for dangling endings like "The distal radius and the".
        if i + 1 < len(clean):
            nxt = clean[i + 1]
            same_section = _compatible_sections(cur, nxt)
            if nxt.chunk_type == "text" and same_section and (_looks_incomplete(cur.chunk) or _starts_lower(nxt.chunk)):
                out.append(_merge_text_chunks(cur, nxt)); merges += 1; i += 2; merged = True
        if merged:
            continue

        # Otherwise join a lower-case continuation backwards if no structure sits between them.
        if out and out[-1].chunk_type == "text":
            prev = out[-1]
            same_section = _compatible_sections(cur, prev)
            if same_section and _starts_lower(cur.chunk):
                out[-1] = _merge_text_chunks(prev, cur); merges += 1; i += 1; continue

        out.append(cur); i += 1

    diagnostics = {
        "input_chunks": len(chunks),
        "output_chunks": len(out),
        "sentence_boundary_repairs": sentence_repairs,
        "tiny_continuation_merges": merges,
        "discarded_noise_chunks": len(discarded),
        "tiny_chunk_count_after": sum(c.chunk_type == "text" and c.token_count_estimate < cfg.tiny_tokens for c in out),
        "tiny_chunk_ratio_after": round(sum(c.chunk_type == "text" and c.token_count_estimate < cfg.tiny_tokens for c in out) / max(sum(c.chunk_type == "text" for c in out), 1), 3),
    }
    return out, diagnostics, discarded

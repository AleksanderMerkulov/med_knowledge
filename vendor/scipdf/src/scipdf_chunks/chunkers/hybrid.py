from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..chunking_common import (
    build_figure_caption_map,
    is_reference_section,
    looks_front_matter,
    starts_topic_transition,
)
from ..models import Chunk, DocumentBlock, ParsedDocument, SentenceUnit
from ..semantic_boundary import HybridSemanticScorer, build_hybrid_semantic_scorer
from ..utils import estimate_tokens, short_hash, unique_keep_order


@dataclass
class HybridConfig:
    # v7 is tuned for evidence extraction rather than context-window packing.
    target_tokens: int = 2000
    min_tokens: int = 1000
    max_tokens: int = 3200
    # Blocks larger than this are internally split at sentence boundaries before packing.
    long_block_split_tokens: int = 2500
    semantic_boundary_percentile: float = 35.0
    semantic_similarity_cutoff: float = 0.62
    semantic_mode: str = "auto"  # auto | embedding | lexical | off
    semantic_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    context_sentences: int = 1
    keep_tables_atomic: bool = True
    keep_figures_atomic: bool = True


def _expanded_block_ids(block: DocumentBlock) -> list[str]:
    return list(block.metadata.get("merged_source_block_ids") or [block.block_id])


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return -1.0
    xs = sorted(float(x) for x in values)
    if len(xs) == 1:
        return xs[0]
    pos = max(0.0, min(100.0, float(p))) / 100.0 * (len(xs) - 1)
    lo = int(pos); hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1 - frac) + xs[hi] * frac


def _sentence_text(ids: list[str], sent_map: dict[str, SentenceUnit], which: str) -> str:
    if not ids:
        return ""
    sid = ids[0] if which == "first" else ids[-1]
    s = sent_map.get(sid)
    return s.text if s else ""


def _split_block_units(
    block: DocumentBlock,
    sent_map: dict[str, SentenceUnit],
    cfg: HybridConfig,
) -> list[dict[str, Any]]:
    """Turn one structural block into sentence-safe units.

    Ordinary paragraphs remain intact. A layout/GROBID block that is already too dense for
    evidence extraction is split near the v7 target, but *only* between sentence units.
    """
    total_tokens = estimate_tokens(block.text)
    base = {
        "source_block_ids": _expanded_block_ids(block),
        "pages": block.pages,
        "section_path": block.section_path.copy(),
    }
    if total_tokens <= cfg.long_block_split_tokens or not block.sentence_ids:
        return [{"text": block.text, "sentence_ids": block.sentence_ids.copy(), **base}]

    sids = [sid for sid in block.sentence_ids if sid in sent_map]
    if not sids:
        # Better one over-sized intact block than a character-level split through a claim.
        return [{"text": block.text, "sentence_ids": [], **base, "single_unsplittable": True}]

    groups: list[list[str]] = []
    cur: list[str] = []
    cur_t = 0
    for sid in sids:
        t = estimate_tokens(sent_map[sid].text)
        if cur and cur_t + t > cfg.max_tokens:
            groups.append(cur); cur = []; cur_t = 0
        elif cur and cur_t >= cfg.min_tokens:
            # Prefer the sentence boundary whose size is closer to target instead of
            # blindly accepting a large next sentence that would create a 600+ token unit.
            before_gap = abs(cur_t - cfg.target_tokens)
            after_gap = abs((cur_t + t) - cfg.target_tokens)
            if cur_t >= cfg.target_tokens or before_gap <= after_gap:
                groups.append(cur); cur = []; cur_t = 0
        cur.append(sid); cur_t += t
        if cur_t >= cfg.target_tokens:
            groups.append(cur); cur = []; cur_t = 0
    if cur:
        groups.append(cur)

    # Avoid a tiny tail if it can safely be absorbed without crossing max_tokens.
    if len(groups) >= 2:
        tail_t = sum(estimate_tokens(sent_map[s].text) for s in groups[-1])
        prev_t = sum(estimate_tokens(sent_map[s].text) for s in groups[-2])
        tail_merge_cap = min(cfg.max_tokens, int(round(cfg.target_tokens * 1.30)))
        if tail_t < cfg.min_tokens and prev_t + tail_t <= tail_merge_cap:
            groups[-2].extend(groups[-1]); groups.pop()

    out = []
    for gi, group in enumerate(groups):
        text = " ".join(sent_map[sid].text for sid in group).strip()
        out.append({
            "text": text,
            "sentence_ids": group,
            **base,
            "split_from_large_block": len(groups) > 1,
            "large_block_part": gi + 1,
            "large_block_parts": len(groups),
        })
    return out


def _is_text_block(b: DocumentBlock) -> bool:
    return b.kind in ("abstract", "paragraph", "list_item")


def hybrid_chunk(
    doc: ParsedDocument,
    config: HybridConfig | None = None,
    scorer: HybridSemanticScorer | None = None,
) -> list[Chunk]:
    """Hierarchical structure-first + semantic-boundary chunking (v7).

    Hard boundaries:
      * scientific section changes;
      * tables and figures;
      * references / bibliography;
      * conservative front-matter classification.

    Soft boundaries inside one section:
      * paragraph / sentence-group boundaries;
      * semantic similarity drops (SentenceTransformer when available, TF-IDF fallback);
      * explicit topic-transition cues;
      * target-size pressure.

    Sentences are never split.  A single unusually long sentence is allowed to exceed max_tokens
    rather than being cut through a clinical claim.
    """
    cfg = config or HybridConfig()
    scorer = scorer or build_hybrid_semantic_scorer(cfg.semantic_mode, cfg.semantic_model)
    sent_map = {s.sentence_id: s for s in doc.sentences}
    caption_map, consumed_caption_ids = build_figure_caption_map(doc.blocks, estimate_tokens)

    chunks: list[Chunk] = []
    seq = 0
    prev_context = ""

    def next_id(text: str, ctype: str = "text") -> str:
        nonlocal seq
        seq += 1
        tag = {"text": "hyb", "table": "hyb", "figure": "hyb", "references": "hyb", "front_matter": "hyb"}.get(ctype, "hyb")
        return f"{doc.document_id}_{tag}_{seq:04d}_{short_hash(text)}"

    def emit_special(b: DocumentBlock, ctype: str, caption: DocumentBlock | None = None):
        nonlocal prev_context
        text = b.text.strip()
        source_ids = [b.block_id]
        sentence_ids: list[str] = []
        meta = dict(b.metadata)
        if caption is not None:
            cap = caption.text.strip()
            if cap:
                text = f"{text}\n\nCaption: {cap}" if text else cap
                meta["caption"] = cap
                meta["caption_source_block_id"] = caption.block_id
                source_ids.append(caption.block_id)
                sentence_ids.extend(caption.sentence_ids)
        meta.update({
            "atomic_structure": ctype in ("table", "figure"),
            "downstream_extraction": ctype not in ("references", "front_matter", "figure"),
            "section_context_count": 1 if b.section_path else 0,
        })
        if ctype in ("table", "figure"):
            meta["over_max_tokens"] = estimate_tokens(text) > cfg.max_tokens
        c = Chunk(
            chunk_id=next_id(text, ctype), document_id=doc.document_id,
            strategy="hybrid_structure_aware", chunk_type=ctype, chunk=text,
            context_before=prev_context, context_after="", section_path=b.section_path,
            pages=sorted(set(b.pages + (caption.pages if caption else []))),
            source_block_ids=source_ids, source_sentence_ids=sentence_ids,
            token_count_estimate=estimate_tokens(text), char_count=len(text), metadata=meta,
        )
        chunks.append(c)
        if ctype not in ("front_matter", "references"):
            prev_context = text[-300:]

    def emit_text_segment(units: list[dict[str, Any]]):
        nonlocal prev_context
        if not units:
            return
        texts = [u["text"] for u in units]
        sims = scorer.adjacent_similarities(texts)
        if scorer.method == "sentence_transformer":
            adaptive = _percentile(sims, cfg.semantic_boundary_percentile)
            threshold = min(cfg.semantic_similarity_cutoff, adaptive) if sims else -1.0
        elif scorer.method == "lexical_tfidf":
            threshold = _percentile(sims, cfg.semantic_boundary_percentile) if sims else -1.0
        else:
            threshold = -1.0
        tok = [estimate_tokens(t) for t in texts]
        start = 0

        while start < len(units):
            total = 0
            feasible: list[tuple[int, int]] = []
            for j in range(start, len(units)):
                t = tok[j]
                if feasible and total + t > cfg.max_tokens:
                    break
                total += t
                feasible.append((j, total))
                # A single unit may be one sentence > max; preserve it intact.
                if total >= cfg.max_tokens:
                    break
            if not feasible:
                feasible = [(start, tok[start])]

            last_j = feasible[-1][0]
            candidates: list[tuple[float, int, str]] = []
            soft_cap = min(cfg.max_tokens, int(round(cfg.target_tokens * 1.30)))
            has_under_soft_cap = any(total_j >= cfg.min_tokens and total_j <= soft_cap for _, total_j in feasible)
            remaining_prefix = [0]
            for t in tok:
                remaining_prefix.append(remaining_prefix[-1] + t)

            for j, total_j in feasible:
                # Keep min_tokens as a preference. A single structural unit may legitimately
                # be shorter because hard boundaries must not be crossed.
                if total_j < cfg.min_tokens and j != start:
                    continue
                if has_under_soft_cap and total_j > soft_cap:
                    continue
                size_penalty = abs(total_j - cfg.target_tokens) / max(cfg.target_tokens, 1)
                score = -1.0 * size_penalty
                reasons: list[str] = []

                if j < len(units) - 1:
                    sim = sims[j] if j < len(sims) else 1.0
                    transition = starts_topic_transition(units[j + 1]["text"])
                    semantic_drop = threshold >= 0 and sim <= threshold
                    split_boundary = bool(units[j].get("split_from_large_block"))
                    if semantic_drop:
                        score += 1.25 * max(0.0, threshold - sim) + 0.20
                        reasons.append("semantic_drop")
                    if transition:
                        score += 0.90
                        reasons.append("topic_transition")
                    if split_boundary:
                        # Small preference only: enough to preserve a sentence-safe split when
                        # sizes are comparable, but not enough to prefer 630 tokens over 250.
                        score += 0.12
                        reasons.append("sentence_safe_size_split")

                    remaining_tokens = remaining_prefix[-1] - remaining_prefix[j + 1]
                    if 0 < remaining_tokens < cfg.min_tokens:
                        score -= 0.35
                else:
                    reasons.append("section_end")

                if not reasons:
                    reasons.append("size_target")
                candidates.append((score, j, "+".join(reasons)))

            if candidates:
                _, end, reason = max(candidates, key=lambda x: x[0])
            else:
                end, _ = min(feasible, key=lambda x: abs(x[1] - cfg.target_tokens))
                reason = "size_target"

            selected = units[start:end + 1]
            text = "\n\n".join(u["text"].strip() for u in selected if u["text"].strip()).strip()
            if not text:
                start = end + 1
                continue
            pages = sorted({p for u in selected for p in u["pages"]})
            bids = unique_keep_order([bid for u in selected for bid in u["source_block_ids"]])
            sids = unique_keep_order([sid for u in selected for sid in u["sentence_ids"]])
            section = selected[0]["section_path"]
            before = prev_context
            after = ""
            if end + 1 < len(units):
                after = _sentence_text(units[end + 1]["sentence_ids"], sent_map, "first") or units[end + 1]["text"][:300]
            boundary_sim = sims[end] if end < len(sims) else None
            chunk = Chunk(
                chunk_id=next_id(text), document_id=doc.document_id,
                strategy="hybrid_structure_aware", chunk_type="text", chunk=text,
                context_before=before, context_after=after, section_path=section,
                pages=pages, source_block_ids=bids, source_sentence_ids=sids,
                token_count_estimate=estimate_tokens(text), char_count=len(text),
                metadata={
                    "merged_units": len(selected),
                    "hard_section_boundary": True,
                    "section_context_count": 1 if section else 0,
                    "hierarchical_chunking": "structure_first_semantic_soft_boundaries",
                    "semantic_boundary_method": scorer.method,
                    "semantic_boundary_fallback_reason": getattr(scorer, "fallback_reason", None),
                    "boundary_similarity_after": boundary_sim,
                    "semantic_boundary_threshold": threshold if threshold >= 0 else None,
                    "boundary_reason_after": reason,
                    "target_tokens": cfg.target_tokens,
                    "max_tokens": cfg.max_tokens,
                },
            )
            chunks.append(chunk)
            prev_context = _sentence_text(sids, sent_map, "last") or text[-300:]
            start = end + 1

    # Build and flush one structural segment at a time.
    units: list[dict[str, Any]] = []
    current_section: tuple[str, ...] | None = None

    def flush_units():
        nonlocal units, current_section
        emit_text_segment(units)
        units = []
        current_section = None

    for b in doc.blocks:
        if b.block_id in consumed_caption_ids:
            continue
        if b.kind == "heading":
            continue

        if b.kind in ("table", "figure"):
            flush_units()
            emit_special(b, "table" if b.kind == "table" else "figure", caption_map.get(b.block_id))
            continue

        if not _is_text_block(b):
            continue

        if is_reference_section(b.section_path):
            flush_units()
            emit_special(b, "references")
            continue

        if looks_front_matter(b, estimate_tokens(b.text)):
            flush_units()
            emit_special(b, "front_matter")
            continue

        section = tuple(b.section_path)
        if units and current_section != section:
            flush_units()
        current_section = section
        units.extend(_split_block_units(b, sent_map, cfg))

    flush_units()
    return chunks

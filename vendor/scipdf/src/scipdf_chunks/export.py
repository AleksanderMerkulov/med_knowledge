from __future__ import annotations
import json
import statistics
from pathlib import Path
from .models import ParsedDocument, Chunk


def export_chunks(out_dir: Path, doc: ParsedDocument, chunks: list[Chunk], discarded: list[dict] | None = None) -> dict:
    chunks_dir = out_dir / "chunks"; md_dir = out_dir / "markdown"; qa_dir = out_dir / "quality"
    chunks_dir.mkdir(parents=True, exist_ok=True); md_dir.mkdir(parents=True, exist_ok=True); qa_dir.mkdir(parents=True, exist_ok=True)
    jsonl = chunks_dir / f"{doc.document_id}.jsonl"
    with jsonl.open('w', encoding='utf-8') as f:
        for c in chunks:
            f.write(json.dumps(c.model_dump(mode='json'), ensure_ascii=False) + "\n")
    txt = chunks_dir / f"{doc.document_id}.txt"
    with txt.open('w', encoding='utf-8') as f:
        for c in chunks:
            f.write(f"{c.chunk_id}: {c.chunk}\n\n")
    md = []
    if doc.meta.title:
        md.append(f"# {doc.meta.title}\n")
    for c in chunks:
        md.append(f"## {c.chunk_id}\n\n**type:** {c.chunk_type}  \n**pages:** {', '.join(map(str,c.pages)) or '-'}  \n**section:** {' > '.join(c.section_path) or '-'}\n\n{c.chunk}\n")
    md_path = md_dir / f"{doc.document_id}.md"
    md_path.write_text("\n".join(md), encoding='utf-8')

    discarded_path = None
    if discarded:
        discarded_path = qa_dir / f"{doc.document_id}.discarded.jsonl"
        with discarded_path.open('w', encoding='utf-8') as f:
            for item in discarded:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    table_review = sum(c.chunk_type == 'table' and c.metadata.get('verification_status') == 'needs_review' for c in chunks)
    text_chunks = [c for c in chunks if c.chunk_type == 'text']
    text_toks = [c.token_count_estimate for c in text_chunks]
    target = next((int(c.metadata.get('target_tokens')) for c in text_chunks if c.metadata.get('target_tokens')), 400)
    max_tokens = next((int(c.metadata.get('max_tokens')) for c in text_chunks if c.metadata.get('max_tokens')), 650)
    return {
        "document_id": doc.document_id,
        "source_filename": doc.source_filename,
        "chunks": len(chunks),
        "text_chunks": len(text_chunks),
        "tables": sum(c.chunk_type == 'table' for c in chunks),
        "figures": sum(c.chunk_type == 'figure' for c in chunks),
        "references_chunks": sum(c.chunk_type == 'references' for c in chunks),
        "front_matter_chunks": sum(c.chunk_type == 'front_matter' for c in chunks),
        "tables_needing_review": table_review,
        "text_tokens_mean": round(statistics.mean(text_toks), 2) if text_toks else 0,
        "text_tokens_median": statistics.median(text_toks) if text_toks else 0,
        "text_tokens_max": max(text_toks) if text_toks else 0,
        "text_chunks_over_target": sum(t > target for t in text_toks),
        "text_chunks_over_max": sum(t > max_tokens for t in text_toks),
        "semantic_boundary_chunks": sum('semantic' in str(c.metadata.get('boundary_reason_after','')) for c in text_chunks),
        "chunks_jsonl": str(jsonl),
        "chunks_map": str(txt),
        "markdown": str(md_path),
        "discarded_jsonl": str(discarded_path) if discarded_path else None,
        "page_coverage": doc.preprocessing.get("page_coverage", []),
        "low_coverage_pages": doc.preprocessing.get("low_coverage_pages", []),
        "warning_coverage_pages": doc.preprocessing.get("warning_coverage_pages", []),
        "duplicates_removed": doc.preprocessing.get("duplicates_removed", 0),
        "figures_downgraded_to_text": doc.preprocessing.get("figures_downgraded_to_text", 0),
    }

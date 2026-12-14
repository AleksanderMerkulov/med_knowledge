from pathlib import Path
import pymupdf

from scipdf_chunks.augment import augment_with_paddle
from scipdf_chunks.models import ArticleMeta, PaddleLayoutBlock, PaddlePage, ParsedDocument
from scipdf_chunks.chunkers.hybrid import hybrid_chunk, HybridConfig
from scipdf_chunks.postprocess import postprocess_chunks


def test_two_column_recovered_line_stays_in_left_column_and_sentence_is_stitched(tmp_path: Path):
    pdf = tmp_path / "two_col.pdf"
    d = pymupdf.open(); p = d.new_page(width=600, height=800)
    # Running header that should not enter chunks on page > 1 is tested elsewhere with real docs;
    # here we model the critical two-column RESULTS split.
    p.insert_text((50, 120), "Earlier left-column prose keeps the column continuous.")
    p.insert_text((50, 300), "More left-column prose before the results section.")
    p.insert_text((50, 500), "RESULTS")
    p.insert_text((60, 535), "All 20 fractures united and consolidated with no secondary")
    p.insert_text((50, 555), "displacement, and no superficial or deep infection.")
    p.insert_text((330, 520), "Right column table commentary.")
    d.save(pdf); d.close()

    doc = ParsedDocument(document_id="doc", source_filename="two_col.pdf", meta=ArticleMeta(), blocks=[], sentences=[])
    pp = PaddlePage(page=1, width_px=600, height_px=800, layout_blocks=[
        PaddleLayoutBlock(layout_id="l0", page=1, label="text", text="Earlier left-column prose keeps the column continuous.", bbox_px=[45,100,300,150], order_index=0),
        PaddleLayoutBlock(layout_id="l1", page=1, label="text", text="More left-column prose before the results section.", bbox_px=[45,260,300,470], order_index=1),
        PaddleLayoutBlock(layout_id="h", page=1, label="paragraph_title", text="RESULTS", bbox_px=[45,485,130,520], order_index=2),
        # Paddle missed the first RESULTS line; recovery must put it before this lower-left block.
        PaddleLayoutBlock(layout_id="l", page=1, label="text", text="displacement, and no superficial or deep infection.", bbox_px=[45,545,300,585], order_index=3),
        PaddleLayoutBlock(layout_id="r", page=1, label="text", text="Right column table commentary.", bbox_px=[320,505,580,545], order_index=4),
    ])
    merged = augment_with_paddle(doc, [pp], pdf)
    text_blocks = [b for b in merged.blocks if b.kind == "paragraph"]
    results_block = next(b for b in text_blocks if "All 20 fractures united" in b.text)
    assert "secondary displacement" in results_block.text
    # Left-column RESULTS prose must precede right-column content in canonical order.
    assert merged.blocks.index(results_block) < next(i for i,b in enumerate(merged.blocks) if "Right column" in b.text)

    chunks = hybrid_chunk(merged, HybridConfig(target_tokens=40, min_tokens=10, max_tokens=120))
    chunks, diag, _ = postprocess_chunks(chunks)
    prose = " ".join(c.chunk for c in chunks if c.chunk_type == "text")
    assert "secondary displacement, and no superficial or deep infection." in prose
    assert not any(c.chunk.startswith("displacement,") for c in chunks if c.chunk_type == "text")

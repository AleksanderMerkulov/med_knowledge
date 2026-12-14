from pathlib import Path

import pymupdf

from scipdf_chunks.augment import augment_with_paddle
from scipdf_chunks.models import (
    ArticleMeta, Coord, DocumentBlock, OCRLine, PaddleAsset, PaddleLayoutBlock,
    PaddlePage, ParsedDocument, SentenceUnit,
)


def test_paddle_table_replaces_duplicate_grobid_text(tmp_path: Path):
    pdf = tmp_path / "doc.pdf"
    d = pymupdf.open()
    p = d.new_page(width=600, height=800)
    p.insert_text((50, 100), "A 1")
    p.insert_text((50, 150), "B 2")
    p.insert_text((50, 380), "After table prose.")
    d.save(pdf); d.close()

    sid = "doc_sent_1"
    bid = "doc_blk_1"
    doc = ParsedDocument(
        document_id="doc", source_filename="doc.pdf", meta=ArticleMeta(title="x"),
        blocks=[DocumentBlock(block_id=bid, kind="paragraph", text="Table 1 A 1 B 2 After table prose.", pages=[1],
                              coords=[Coord(page=1, x=40, y=50, w=500, h=400)], sentence_ids=[sid])],
        sentences=[SentenceUnit(sentence_id=sid, text="Table 1 A 1 B 2 After table prose.", pages=[1],
                                coords=[Coord(page=1, x=40, y=50, w=500, h=400)], source_block_id=bid)],
    )
    pp = PaddlePage(
        page=1, width_px=600, height_px=800,
        layout_blocks=[
            PaddleLayoutBlock(layout_id="l1", page=1, label="table", bbox_px=[0, 0, 600, 250], order_index=0),
            PaddleLayoutBlock(layout_id="l2", page=1, label="text", text="After table prose.", bbox_px=[0, 300, 600, 500], order_index=1),
        ],
        assets=[PaddleAsset(asset_id="doc_p0001_table_01", page=1, kind="table",
                            text="| Column 1 | Column 2 |\n|---|---|\n| A | 1 |\n| B | 2 |",
                            bbox_px=[0, 0, 600, 250], content_format="markdown",
                            metadata={"layout_order": 0})],
    )

    merged = augment_with_paddle(doc, [pp], pdf)
    tables = [b for b in merged.blocks if b.kind == "table"]
    prose = [b for b in merged.blocks if b.kind == "paragraph"]
    assert len(tables) == 1
    assert "| A | 1 |" in tables[0].text
    assert any("After table prose" in b.text for b in prose)
    assert not any("| A | 1 |" in b.text or "Table 1 A 1" in b.text for b in prose)
    assert merged.preprocessing["merge_policy"] == "v6_column_aware_page_fusion_sentence_stitching"

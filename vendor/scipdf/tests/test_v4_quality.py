from pathlib import Path
import pymupdf

from scipdf_chunks.augment import augment_with_paddle
from scipdf_chunks.models import ArticleMeta, Coord, DocumentBlock, PaddleAsset, PaddleLayoutBlock, PaddlePage, ParsedDocument, SentenceUnit, Chunk
from scipdf_chunks.postprocess import postprocess_chunks


def test_line_recovery_restores_text_missed_by_layout(tmp_path: Path):
    pdf = tmp_path / "doc.pdf"
    d = pymupdf.open(); p = d.new_page(width=600, height=800)
    p.insert_text((50, 100), "First visible paragraph.")
    p.insert_text((50, 140), "Missed native line must survive.")
    d.save(pdf); d.close()
    doc = ParsedDocument(document_id="doc", source_filename="doc.pdf", meta=ArticleMeta(), blocks=[], sentences=[])
    pp = PaddlePage(page=1, width_px=600, height_px=800, layout_blocks=[
        PaddleLayoutBlock(layout_id="l1", page=1, label="text", text="First visible paragraph.", bbox_px=[40,70,400,120], order_index=0)
    ])
    merged = augment_with_paddle(doc,[pp],pdf)
    text = " ".join(b.text for b in merged.blocks)
    assert "Missed native line must survive" in text
    assert merged.preprocessing["page_coverage"][0]["coverage"] >= .95


def test_text_dominant_false_figure_is_downgraded(tmp_path: Path):
    pdf = tmp_path / "doc.pdf"
    d = pymupdf.open(); p = d.new_page(width=600, height=800)
    prose = "This is ordinary scientific prose incorrectly labelled as a figure by layout detection. " * 4
    p.insert_textbox(pymupdf.Rect(50,100,550,260), prose, fontsize=10)
    d.save(pdf); d.close()
    doc = ParsedDocument(document_id="doc", source_filename="doc.pdf", meta=ArticleMeta(), blocks=[], sentences=[])
    pp = PaddlePage(page=1,width_px=600,height_px=800,layout_blocks=[
        PaddleLayoutBlock(layout_id="l1",page=1,label="figure",text=prose,bbox_px=[40,80,560,280],order_index=0)
    ],assets=[PaddleAsset(asset_id="fig1",page=1,kind="figure",text=prose,bbox_px=[40,80,560,280],metadata={"layout_order":0})])
    merged=augment_with_paddle(doc,[pp],pdf)
    assert not any(b.kind=="figure" for b in merged.blocks)
    assert any(b.kind=="paragraph" for b in merged.blocks)
    assert merged.preprocessing["figures_downgraded_to_text"] == 1


def test_postprocess_merges_continuation_and_records_noise():
    def c(cid,text,toks):
        return Chunk(chunk_id=cid,document_id="doc",strategy="hybrid_structure_aware",chunk_type="text",chunk=text,
                     section_path=[],pages=[1],source_block_ids=[cid],source_sentence_ids=[],token_count_estimate=toks,char_count=len(text),metadata={})
    chunks=[c("doc_hyb_0001_a","The distal radius and the",6),c("doc_hyb_0002_b","distal ulna form a three-column construction.",10),c("doc_hyb_0003_c","p p g other.",6)]
    out,diag,discarded=postprocess_chunks(chunks)
    assert len(out)==1
    assert "radius and the distal ulna" in out[0].chunk
    assert diag["sentence_boundary_repairs"] + diag["tiny_continuation_merges"] == 1
    assert diag["discarded_noise_chunks"]==1
    assert discarded[0]["reason"]=="mostly_single_letter_tokens"

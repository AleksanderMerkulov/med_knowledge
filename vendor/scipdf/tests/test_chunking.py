from pathlib import Path
from scipdf_chunks.tei import parse_tei
from scipdf_chunks.chunkers.hybrid import hybrid_chunk, HybridConfig

def test_hybrid_preserves_table_and_section_boundaries():
    xml=Path("tests/fixtures/article.tei.xml").read_text(encoding="utf-8")
    doc=parse_tei(xml,"doc_demo","demo.pdf")
    cs=hybrid_chunk(doc,HybridConfig(target_tokens=45,min_tokens=10,max_tokens=80))
    assert any(c.chunk_type=="table" for c in cs)
    table=next(c for c in cs if c.chunk_type=="table")
    assert "| Group | N | Pain |" in table.chunk
    text_chunks=[c for c in cs if c.chunk_type=="text"]
    assert all(c.chunk_id.startswith("doc_demo_hyb_") for c in cs)
    # One text chunk must not mix Methods and Results because section is a hard boundary.
    assert not any("Methods" in c.section_path and "Results" in c.section_path for c in text_chunks)

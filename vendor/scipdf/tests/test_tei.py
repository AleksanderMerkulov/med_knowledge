from pathlib import Path
from scipdf_chunks.tei import parse_tei

def test_parse_scientific_tei():
    xml=Path("tests/fixtures/article.tei.xml").read_text(encoding="utf-8")
    doc=parse_tei(xml,"doc_demo","demo.pdf")
    assert doc.meta.title == "Synthetic distal radius study"
    assert doc.meta.doi == "10.0000/demo"
    assert len(doc.sentences) >= 10
    assert any(b.kind == "table" and "| Group | N | Pain |" in b.text for b in doc.blocks)
    assert {1,2,3}.issuperset({p for s in doc.sentences for p in s.pages})

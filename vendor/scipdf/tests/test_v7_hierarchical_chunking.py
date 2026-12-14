from scipdf_chunks.models import ArticleMeta, DocumentBlock, ParsedDocument, SentenceUnit
from scipdf_chunks.chunkers.hybrid import HybridConfig, hybrid_chunk


class FakeScorer:
    method = "sentence_transformer"
    fallback_reason = None
    def adjacent_similarities(self, texts):
        if len(texts) == 3:
            return [0.9, 0.1]
        return [0.8] * max(0, len(texts) - 1)


def words(prefix, n):
    return " ".join(f"{prefix}{i}" for i in range(n)) + "."


def make_doc(blocks, sentences):
    return ParsedDocument(
        document_id="doc_v7", source_filename="demo.pdf", meta=ArticleMeta(title="Demo"),
        blocks=blocks, sentences=sentences,
    )


def test_hybrid_uses_semantic_drop_as_soft_boundary_inside_section():
    sents=[]; blocks=[]
    for i, n in enumerate([190, 190, 190], 1):
        sid=f"s{i}"; txt=words(f"w{i}_", n)
        sents.append(SentenceUnit(sentence_id=sid,text=txt,section_path=["Treatment"],pages=[1],source_block_id=f"b{i}"))
        blocks.append(DocumentBlock(block_id=f"b{i}",kind="paragraph",text=txt,section_path=["Treatment"],pages=[1],sentence_ids=[sid]))
    cs=hybrid_chunk(make_doc(blocks,sents), HybridConfig(target_tokens=400,min_tokens=150,max_tokens=650,semantic_mode="off"), FakeScorer())
    text=[c for c in cs if c.chunk_type=="text"]
    assert len(text)==2
    assert text[0].metadata["boundary_reason_after"].startswith("semantic_drop")
    assert text[0].source_sentence_ids == ["s1","s2"]
    assert text[1].source_sentence_ids == ["s3"]


def test_hybrid_dense_block_is_split_only_between_sentences():
    sents=[]
    for i in range(6):
        sid=f"s{i}"; txt=words(f"claim{i}_", 95)
        sents.append(SentenceUnit(sentence_id=sid,text=txt,section_path=["Results"],pages=[1],source_block_id="b"))
    block=DocumentBlock(block_id="b",kind="paragraph",text=" ".join(s.text for s in sents),section_path=["Results"],pages=[1],sentence_ids=[s.sentence_id for s in sents])
    cs=hybrid_chunk(make_doc([block],sents), HybridConfig(target_tokens=400,min_tokens=150,max_tokens=650,long_block_split_tokens=450,semantic_mode="off"), FakeScorer())
    text=[c for c in cs if c.chunk_type=="text"]
    assert len(text)>=2
    assert all(c.source_sentence_ids for c in text)
    assert sum(len(c.source_sentence_ids) for c in text)==6
    # No source sentence may be duplicated/split between chunks.
    flat=[sid for c in text for sid in c.source_sentence_ids]
    assert flat == [f"s{i}" for i in range(6)]


def test_references_frontmatter_and_figure_caption_are_non_prose():
    blocks=[
        DocumentBlock(block_id="fm",kind="paragraph",text="University Hospital, Basel, Switzerland",pages=[1]),
        DocumentBlock(block_id="fig",kind="figure",text="<img src='x.png'>",pages=[2]),
        DocumentBlock(block_id="cap",kind="paragraph",text="Figure 1. Radiograph after fixation.",pages=[2]),
        DocumentBlock(block_id="ref",kind="paragraph",text="Smith A. Example reference. 2020.",section_path=["REFERENCES"],pages=[3]),
    ]
    cs=hybrid_chunk(make_doc(blocks,[]), HybridConfig(semantic_mode="off"), FakeScorer())
    types=[c.chunk_type for c in cs]
    assert "front_matter" in types
    assert "references" in types
    fig=next(c for c in cs if c.chunk_type=="figure")
    assert "Caption: Figure 1." in fig.chunk
    assert not any(c.chunk_type=="text" and "Figure 1." in c.chunk for c in cs)

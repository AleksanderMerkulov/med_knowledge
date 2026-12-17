"""Adapter to the supplied hybrid v7. No LLM is used here."""
import json, os, tempfile
from pathlib import Path
import pymupdf

def chunking_sizes():
    """Resolve configurable estimated token budgets; reject inconsistent settings."""
    defaults = {
        'min_tokens': ('CHUNK_MIN_TOKENS', 1000),
        'target_tokens': ('CHUNK_TARGET_TOKENS', 2000),
        'max_tokens': ('CHUNK_MAX_TOKENS', 3200),
        'long_block_split_tokens': ('CHUNK_LONG_BLOCK_SPLIT_TOKENS', 2500),
    }
    sizes = {name: int(os.getenv(env, str(default))) for name, (env, default) in defaults.items()}
    if not 0 < sizes['min_tokens'] <= sizes['target_tokens'] <= sizes['max_tokens']:
        raise ValueError('Require 0 < CHUNK_MIN_TOKENS <= CHUNK_TARGET_TOKENS <= CHUNK_MAX_TOKENS.')
    if not 0 < sizes['long_block_split_tokens'] <= sizes['max_tokens']:
        raise ValueError('Require 0 < CHUNK_LONG_BLOCK_SPLIT_TOKENS <= CHUNK_MAX_TOKENS.')
    return sizes


def extract(data, workspace: Path, filename="source.pdf"):
    from scipdf_chunks.preparation import prepare_one
    from scipdf_chunks.grobid import GrobidClient
    from scipdf_chunks.paddle_adapter import PaddleAnalyzer
    from scipdf_chunks.models import ParsedDocument
    from scipdf_chunks.chunkers.hybrid import HybridConfig, hybrid_chunk
    from scipdf_chunks.semantic_boundary import build_hybrid_semantic_scorer
    from scipdf_chunks.postprocess import PostprocessConfig, postprocess_chunks
    from scipdf_chunks.export import export_chunks
    sizes=chunking_sizes()
    workspace.mkdir(parents=True,exist_ok=False)
    intermediate=workspace/'intermediate'
    client=GrobidClient(os.getenv('GROBID_URL','http://localhost:8070'))
    if not client.is_alive(): raise RuntimeError('GROBID недоступен. Проверьте GROBID_URL.')
    mode=os.getenv('PADDLE_MODE','all')
    paddle=None if mode=='off' else PaddleAnalyzer(recognition_model=os.getenv('PADDLE_RECOGNITION_MODEL','cyrillic_PP-OCRv5_mobile_rec'),device=os.getenv('PADDLE_DEVICE','cpu'),enable_mkldnn=True)
    with tempfile.TemporaryDirectory() as tmp:
        pdf=Path(tmp)/'source.pdf'; pdf.write_bytes(data)
        report=prepare_one(pdf,intermediate,client,paddle,mode,int(os.getenv('PDF_DPI','220')))
    doc=ParsedDocument.model_validate_json((intermediate/'structured'/f"{report['document_id']}.json").read_text(encoding='utf-8'))
    doc.source_filename=filename
    report["source_filename"]=filename
    sem_mode=os.getenv('SEMANTIC_MODE','auto')
    model=os.getenv('SEMANTIC_MODEL','sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')
    cfg=HybridConfig(**sizes,semantic_mode=sem_mode,semantic_model=model)
    scorer=build_hybrid_semantic_scorer(sem_mode,model)
    chunks, diag, discarded=postprocess_chunks(hybrid_chunk(doc,cfg,scorer), PostprocessConfig(sentence_repair_max_tokens=cfg.max_tokens))
    export=export_chunks(workspace/'output',doc,chunks,discarded=discarded)
    with pymupdf.open(stream=data,filetype='pdf') as original:
        pages=[{'page':i+1,'native_text':p.get_text()} for i,p in enumerate(original)]
    normalized=intermediate/'normalized_pdf'/f"{report['document_id']}.pdf"
    with pymupdf.open(normalized) as norm:
        for p,row in zip(norm,pages): row['normalized_text']=p.get_text()
    if not chunks: status='PARTIAL' if report.get('status')!='processed' or report.get('bad_text_pages') else 'EMPTY'
    else: status='PARTIAL' if report.get('status')!='processed' or (mode=='off' and report.get('bad_text_pages')) else 'COMPLETED'
    from .section_support import supplement_pages
    saved_chunks=supplement_pages([c.model_dump(mode='json') for c in chunks],pages,cfg.max_tokens)
    return {'pages':pages,'structured':doc.model_dump(mode='json'),'chunks':saved_chunks,'report':report,'chunk_report':export,'postprocess':diag,'discarded':discarded,'chunking_config':{**sizes,'sentence_repair_max_tokens':cfg.max_tokens,'semantic_mode':sem_mode,'semantic_model':model},'semantic_method':scorer.method,'semantic_fallback_reason':scorer.fallback_reason},status

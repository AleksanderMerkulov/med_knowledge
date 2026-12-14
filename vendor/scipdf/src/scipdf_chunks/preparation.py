from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import pymupdf

from .augment import augment_with_paddle
from .grobid import GrobidClient
from .paddle_adapter import PaddleAnalyzer, load_saved_paddle_page
from .normalize_pdf import build_normalized_pdf
from .tei import parse_tei
from .text_quality import inspect_pdf
from .utils import stable_doc_id


def _render_for_paddle(pdf: Path, page_index: int, out_path: Path, dpi: int):
    doc = pymupdf.open(pdf)
    try:
        p = doc[page_index]
        pix = p.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), alpha=False)
        pix.save(out_path)
    finally:
        doc.close()


def _status(attempted: list[int], success: list[int], bad_pages: list[int], ocr_failed: list[int], low_coverage: list[int] | None = None) -> str:
    if attempted and not success:
        return "paddle_failed"
    if ocr_failed:
        return "partial_ocr_failed"
    if attempted and len(success) < len(attempted):
        return "partial_paddle_failed"
    if low_coverage:
        return "partial_low_coverage"
    return "processed"


def prepare_one(pdf: Path, intermediate: Path, client: GrobidClient, paddle: PaddleAnalyzer | None,
                paddle_mode: str = "all", dpi: int = 220, min_chars: int = 120, min_alnum_ratio: float = 0.55,
                max_replacement_ratio: float = 0.03) -> dict:
    if paddle_mode not in {"all", "bad-only", "off"}:
        raise ValueError("paddle_mode must be all, bad-only, or off")
    total_t0 = time.perf_counter()
    doc_id = stable_doc_id(pdf)
    q = inspect_pdf(pdf, min_chars, min_alnum_ratio, max_replacement_ratio)
    bad_pages = [x.page for x in q if not x.good_text_layer]

    pdir = intermediate / "paddle" / doc_id
    if pdir.exists():
        import shutil
        shutil.rmtree(pdir)
    pdir.mkdir(parents=True, exist_ok=True)

    tmp = Path(tempfile.mkdtemp(prefix="scipdf_render_"))
    pages = []
    paddle_t0 = time.perf_counter()
    try:
        for pq in q:
            should = paddle is not None and (paddle_mode == "all" or (paddle_mode == "bad-only" and not pq.good_text_layer))
            if not should:
                continue
            img = tmp / f"page_{pq.page:04d}.png"
            _render_for_paddle(pdf, pq.page - 1, img, dpi)
            pages.append(paddle.analyze_image(img, pq.page, pdir, doc_id))
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    paddle_seconds = time.perf_counter() - paddle_t0

    pmap = {p.page: p for p in pages}
    norm = intermediate / "normalized_pdf" / f"{doc_id}.pdf"
    t = time.perf_counter()
    norm_info = build_normalized_pdf(pdf, norm, q, pmap, dpi)
    normalize_seconds = time.perf_counter() - t

    t = time.perf_counter()
    tei = client.process_fulltext(norm)
    grobid_seconds = time.perf_counter() - t

    t = time.perf_counter()
    doc = parse_tei(tei, doc_id, pdf.name)
    doc.preprocessing = {
        "page_quality": [x.model_dump() for x in q],
        "paddle_mode": paddle_mode,
        "paddle_model": getattr(paddle, "recognition_model", None),
        "paddle_enable_mkldnn": getattr(paddle, "enable_mkldnn", None),
        "normalized": norm_info,
        "paddle_pages": [p.model_dump() for p in pages],
    }
    doc = augment_with_paddle(doc, pages, norm, bad_text_pages=set(bad_pages))
    parse_seconds = time.perf_counter() - t

    for d in [intermediate / "tei", intermediate / "structured"]:
        d.mkdir(parents=True, exist_ok=True)
    (intermediate / "tei" / f"{doc_id}.tei.xml").write_text(tei, encoding="utf-8")
    (intermediate / "structured" / f"{doc_id}.json").write_text(doc.model_dump_json(indent=2), encoding="utf-8")

    attempted = [p.page for p in pages]
    success = [p.page for p in pages if not p.error]
    failed = [p.page for p in pages if p.error]
    low_coverage = list(doc.preprocessing.get("low_coverage_pages") or [])
    status = _status(attempted, success, bad_pages, norm_info.get("ocr_failed_pages", []), low_coverage)
    return {
        "document_id": doc_id,
        "source_filename": pdf.name,
        "status": status,
        "pages": len(q),
        "good_text_pages": sum(x.good_text_layer for x in q),
        "bad_text_pages": bad_pages,
        "paddle_attempted_pages": attempted,
        "paddle_success_pages": success,
        "paddle_failed_pages": failed,
        # Backward-compatible alias, now explicitly documented as attempted pages.
        "paddle_processed_pages": attempted,
        "paddle_errors": [{"page": p.page, "error": p.error} for p in pages if p.error],
        "tables": sum(a.kind == "table" for p in pages if not p.error for a in p.assets),
        "figures": sum(a.kind == "figure" for p in pages if not p.error for a in p.assets),
        "replacement_pages": doc.preprocessing.get("replacement_pages", []),
        "merge_policy": doc.preprocessing.get("merge_policy"),
        "page_coverage": doc.preprocessing.get("page_coverage", []),
        "low_coverage_pages": low_coverage,
        "warning_coverage_pages": doc.preprocessing.get("warning_coverage_pages", []),
        "duplicates_removed": doc.preprocessing.get("duplicates_removed", 0),
        "figures_downgraded_to_text": doc.preprocessing.get("figures_downgraded_to_text", 0),
        "marginal_boilerplate_removed": doc.preprocessing.get("marginal_boilerplate_removed", 0),
        "continuation_blocks_merged": doc.preprocessing.get("continuation_blocks_merged", 0),
        "floating_asset_sentence_repairs": doc.preprocessing.get("floating_asset_sentence_repairs", 0),
        "tables_needing_review": sum(1 for b in doc.blocks if b.kind == "table" and b.metadata.get("verification_status") == "needs_review"),
        "timing_seconds": {
            "paddle": round(paddle_seconds, 3),
            "normalize_pdf": round(normalize_seconds, 3),
            "grobid": round(grobid_seconds, 3),
            "parse_merge": round(parse_seconds, 3),
            "total": round(time.perf_counter() - total_t0, 3),
        },
        **norm_info,
    }


def rebuild_structured(intermediate: Path) -> dict:
    """Rebuild structured JSON using saved TEI + Paddle JSON, without rerunning OCR/GROBID.

    Useful after changing merge logic. It accepts v2 intermediates as long as page_XXXX.json,
    TEI XML, normalized PDF and prep_report.json are present.
    """
    report_path = intermediate / "prep_report.json"
    old_report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {"documents": []}
    by_id = {x.get("document_id"): x for x in old_report.get("documents", []) if x.get("document_id")}
    out = {"stage": "rebuild_structured", "documents": [], "errors": []}

    for tei_path in sorted((intermediate / "tei").glob("*.tei.xml")):
        doc_id = tei_path.name.removesuffix(".tei.xml")
        item = by_id.get(doc_id, {})
        source_filename = item.get("source_filename", f"{doc_id}.pdf")
        norm = intermediate / "normalized_pdf" / f"{doc_id}.pdf"
        try:
            if not norm.exists():
                raise FileNotFoundError(f"Missing normalized PDF: {norm}")
            tei = tei_path.read_text(encoding="utf-8")
            doc = parse_tei(tei, doc_id, source_filename)
            pdir = intermediate / "paddle" / doc_id
            pages = [load_saved_paddle_page(p, doc_id) for p in sorted(pdir.glob("page_*.json"))] if pdir.exists() else []
            bad_pages = set(item.get("bad_text_pages") or [])
            doc.preprocessing = {
                "reconstructed_from_saved_intermediate": True,
                "paddle_mode": old_report.get("paddle_mode"),
                "paddle_pages": [p.model_dump() for p in pages],
            }
            doc = augment_with_paddle(doc, pages, norm, bad_text_pages=bad_pages)
            sdir = intermediate / "structured"
            sdir.mkdir(parents=True, exist_ok=True)
            out_path = sdir / f"{doc_id}.json"
            out_path.write_text(doc.model_dump_json(indent=2), encoding="utf-8")
            out["documents"].append({
                "document_id": doc_id,
                "source_filename": source_filename,
                "paddle_pages_loaded": len(pages),
                "tables": sum(b.kind == "table" for b in doc.blocks),
                "figures": sum(b.kind == "figure" for b in doc.blocks),
                "replacement_pages": doc.preprocessing.get("replacement_pages", []),
                "merge_policy": doc.preprocessing.get("merge_policy"),
                "page_coverage": doc.preprocessing.get("page_coverage", []),
                "low_coverage_pages": doc.preprocessing.get("low_coverage_pages", []),
                "warning_coverage_pages": doc.preprocessing.get("warning_coverage_pages", []),
                "duplicates_removed": doc.preprocessing.get("duplicates_removed", 0),
                "figures_downgraded_to_text": doc.preprocessing.get("figures_downgraded_to_text", 0),
                "marginal_boilerplate_removed": doc.preprocessing.get("marginal_boilerplate_removed", 0),
                "continuation_blocks_merged": doc.preprocessing.get("continuation_blocks_merged", 0),
                "floating_asset_sentence_repairs": doc.preprocessing.get("floating_asset_sentence_repairs", 0),
                "structured_json": str(out_path),
            })
        except Exception as e:
            out["errors"].append({"document_id": doc_id, "error": f"{type(e).__name__}: {e}"})
    (intermediate / "rebuild_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out

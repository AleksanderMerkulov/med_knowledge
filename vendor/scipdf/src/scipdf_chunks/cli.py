from __future__ import annotations

import json
import os
import time
from pathlib import Path

import typer

from .chunkers.hybrid import HybridConfig, hybrid_chunk
from .export import export_chunks
from .grobid import GrobidClient
from .models import ParsedDocument
from .paddle_adapter import PaddleAnalyzer
from .preparation import prepare_one, rebuild_structured
from .postprocess import postprocess_chunks
from .semantic_boundary import build_hybrid_semantic_scorer

app = typer.Typer(no_args_is_help=True)


@app.command()
def health(
    grobid_url: str = typer.Option(os.getenv("GROBID_URL", "http://localhost:8070")),
    check_paddle: bool = False,
):
    ok = GrobidClient(grobid_url).is_alive()
    typer.echo("GROBID: OK" if ok else "GROBID: unavailable")
    if check_paddle:
        try:
            import paddle
            import paddleocr
            typer.echo(f"PaddleOCR import: OK; PaddlePaddle={paddle.__version__}")
            if str(paddle.__version__).startswith("3.3"):
                typer.echo("WARNING: Windows CPU PP-StructureV3 may fail with PaddlePaddle 3.3.x. Project pins 3.2.0.")
        except Exception as e:
            typer.echo(f"PaddleOCR import: FAILED: {e}")
            ok = False
    raise typer.Exit(0 if ok else 1)


@app.command()
def inspect(input_path: Path, min_chars: int = 120, min_alnum_ratio: float = 0.55, max_replacement_ratio: float = 0.03):
    from .text_quality import inspect_pdf
    for q in inspect_pdf(input_path, min_chars, min_alnum_ratio, max_replacement_ratio):
        typer.echo(f"page={q.page:>3} good={q.good_text_layer} chars={q.native_chars:>5} alnum={q.alnum_ratio:.3f} repl={q.replacement_ratio:.3f} {q.reason}")


def _pdfs(input_path: Path) -> list[Path]:
    return sorted(input_path.glob("*.pdf")) if input_path.is_dir() else ([input_path] if input_path.suffix.lower() == ".pdf" else [])


def _write_prepare_report(intermediate: Path, report: dict):
    docs = report.get("documents", [])
    attempted = sum(len(d.get("paddle_attempted_pages", [])) for d in docs)
    success = sum(len(d.get("paddle_success_pages", [])) for d in docs)
    if attempted and success == 0:
        report.setdefault("warnings", []).append(
            f"PP-StructureV3 failed on all {attempted} attempted pages. Structured output is effectively GROBID-only; do not use it for the intended comparison."
        )
    (intermediate / "prep_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


@app.command()
def prepare(
    input_path: Path,
    intermediate: Path = typer.Option(Path("data/intermediate"), "--intermediate", "-i"),
    grobid_url: str = typer.Option(os.getenv("GROBID_URL", "http://localhost:8070")),
    paddle_mode: str = typer.Option(os.getenv("PADDLE_MODE", "all")),
    recognition_model: str = typer.Option(os.getenv("PADDLE_RECOGNITION_MODEL", "cyrillic_PP-OCRv5_mobile_rec")),
    device: str = typer.Option(os.getenv("PADDLE_DEVICE", "cpu")),
    enable_mkldnn: bool = typer.Option(True, "--enable-mkldnn/--disable-mkldnn"),
    dpi: int = typer.Option(int(os.getenv("PDF_DPI", "220"))),
    min_chars: int = typer.Option(int(os.getenv("TEXT_MIN_CHARS", "120"))),
    min_alnum_ratio: float = typer.Option(float(os.getenv("TEXT_MIN_ALNUM_RATIO", "0.55"))),
    max_replacement_ratio: float = typer.Option(float(os.getenv("TEXT_MAX_REPLACEMENT_RATIO", "0.03"))),
):
    pdfs = _pdfs(input_path)
    if not pdfs:
        raise typer.BadParameter("No PDF files found")
    client = GrobidClient(grobid_url)
    if not client.is_alive():
        raise typer.BadParameter(f"GROBID is not available at {grobid_url}")
    paddle = None
    if paddle_mode != "off":
        typer.echo("Loading PP-StructureV3. First run can download model files...")
        paddle = PaddleAnalyzer(recognition_model=recognition_model, device=device or None, enable_mkldnn=enable_mkldnn)
    report = {"stage": "prepare", "grobid_url": grobid_url, "paddle_mode": paddle_mode, "documents": [], "errors": [], "warnings": []}
    intermediate.mkdir(parents=True, exist_ok=True)
    for pdf in pdfs:
        try:
            item = prepare_one(pdf, intermediate, client, paddle, paddle_mode, dpi, min_chars, min_alnum_ratio, max_replacement_ratio)
            report["documents"].append(item)
            typer.echo(
                f"{pdf.name}: status={item['status']}, bad={len(item['bad_text_pages'])}, "
                f"paddle_ok={len(item['paddle_success_pages'])}/{len(item['paddle_attempted_pages'])}, "
                f"OCR={len(item['ocr_replaced_pages'])}, tables={item['tables']}, figures={item['figures']}, low_coverage={item.get('low_coverage_pages', [])}"
            )
        except Exception as e:
            report["errors"].append({"file": str(pdf), "error": f"{type(e).__name__}: {e}"})
            typer.echo(f"ERROR {pdf.name}: {e}", err=True)
    _write_prepare_report(intermediate, report)


@app.command("rebuild-structured")
def rebuild_structured_command(intermediate: Path = typer.Argument(Path("data/intermediate"))):
    report = rebuild_structured(intermediate)
    for d in report.get("documents", []):
        typer.echo(f"{d['source_filename']}: tables={d['tables']}, figures={d['figures']}, replacement_pages={d['replacement_pages']}, low_coverage={d.get('low_coverage_pages', [])}")
    for e in report.get("errors", []):
        typer.echo(f"ERROR {e['document_id']}: {e['error']}", err=True)
    raise typer.Exit(1 if report.get("errors") else 0)


@app.command()
def chunk(
    intermediate: Path = typer.Argument(Path("data/intermediate")),
    output_dir: Path = typer.Option(Path("data/output"), "--output", "-o"),
    target_tokens: int = typer.Option(400),
    min_tokens: int = typer.Option(180),
    max_tokens: int = typer.Option(650),
    semantic_mode: str = typer.Option("auto", help="Hybrid soft-boundary mode: auto|embedding|lexical|off"),
    semantic_model: str = typer.Option("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
):
    files = sorted((intermediate / "structured").glob("*.json"))
    if not files:
        raise typer.BadParameter(f"No structured JSON found in {intermediate/'structured'}. Run prepare first.")
    cfg = HybridConfig(target_tokens=target_tokens, min_tokens=min_tokens, max_tokens=max_tokens, semantic_mode=semantic_mode, semantic_model=semantic_model)
    scorer = build_hybrid_semantic_scorer(semantic_mode, semantic_model)
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {"strategy": "hybrid_structure_aware", "semantic_boundary_method": scorer.method, "semantic_boundary_fallback_reason": scorer.fallback_reason, "documents": [], "errors": []}
    for f in files:
        try:
            doc = ParsedDocument.model_validate_json(f.read_text(encoding="utf-8"))
            t0 = time.perf_counter(); raw_chunks = hybrid_chunk(doc, cfg, scorer); chunks, post_diag, discarded = postprocess_chunks(raw_chunks); elapsed = time.perf_counter() - t0
            item = export_chunks(output_dir, doc, chunks, discarded=discarded); item["chunking_seconds"] = round(elapsed, 3); item["postprocess"] = post_diag
            report["documents"].append(item)
            typer.echo(f"{doc.source_filename}: {len(chunks)} chunks; tables={item['tables']}; figures={item['figures']}")
        except Exception as e:
            report["errors"].append({"file": str(f), "error": f"{type(e).__name__}: {e}"})
            typer.echo(f"ERROR {f.name}: {e}", err=True)
    (output_dir / "run_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


@app.command()
def process(
    input_path: Path,
    intermediate: Path = typer.Option(Path("data/intermediate"), "--intermediate", "-i"),
    output_dir: Path = typer.Option(Path("data/output"), "--output", "-o"),
    grobid_url: str = typer.Option(os.getenv("GROBID_URL", "http://localhost:8070")),
    paddle_mode: str = typer.Option(os.getenv("PADDLE_MODE", "all")),
    recognition_model: str = typer.Option(os.getenv("PADDLE_RECOGNITION_MODEL", "cyrillic_PP-OCRv5_mobile_rec")),
    device: str = typer.Option(os.getenv("PADDLE_DEVICE", "cpu")),
    enable_mkldnn: bool = typer.Option(True, "--enable-mkldnn/--disable-mkldnn"),
    dpi: int = typer.Option(220),
    target_tokens: int = typer.Option(400), min_tokens: int = typer.Option(180), max_tokens: int = typer.Option(650),
    semantic_mode: str = typer.Option("auto"),
    semantic_model: str = typer.Option("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
):
    pdfs = _pdfs(input_path)
    if not pdfs:
        raise typer.BadParameter("No PDF files found")
    client = GrobidClient(grobid_url)
    if not client.is_alive():
        raise typer.BadParameter(f"GROBID is not available at {grobid_url}")
    paddle = PaddleAnalyzer(recognition_model=recognition_model, device=device or None, enable_mkldnn=enable_mkldnn) if paddle_mode != "off" else None
    prep_report = {"stage": "prepare", "grobid_url": grobid_url, "paddle_mode": paddle_mode, "documents": [], "errors": [], "warnings": []}
    intermediate.mkdir(parents=True, exist_ok=True)
    for pdf in pdfs:
        try:
            prep_report["documents"].append(prepare_one(pdf, intermediate, client, paddle, paddle_mode, dpi))
        except Exception as e:
            prep_report["errors"].append({"file": str(pdf), "error": f"{type(e).__name__}: {e}"})
    _write_prepare_report(intermediate, prep_report)
    chunk(intermediate=intermediate, output_dir=output_dir, target_tokens=target_tokens, min_tokens=min_tokens, max_tokens=max_tokens, semantic_mode=semantic_mode, semantic_model=semantic_model)


if __name__ == "__main__":
    app()

from __future__ import annotations
import tempfile
from pathlib import Path
import pymupdf as fitz
from .models import OCRLine, PageQuality, PaddlePage
from .text_quality import inspect_pdf


def _find_unicode_font() -> Path | None:
    candidates=[
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    ]
    return next((p for p in candidates if p.exists()),None)


def _render_page(page: fitz.Page, png: Path, dpi: int) -> tuple[int,int]:
    scale=dpi/72.0
    pix=page.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False)
    pix.save(png)
    return pix.width,pix.height


def _overlay_ocr(page: fitz.Page, lines: list[OCRLine], img_w: int, img_h: int, font_path: Path | None):
    sx=page.rect.width/max(img_w,1); sy=page.rect.height/max(img_h,1)
    for line in lines:
        if not line.text.strip() or not line.polygon_px: continue
        xs=[float(p[0]) for p in line.polygon_px]; ys=[float(p[1]) for p in line.polygon_px]
        x0,x1=min(xs)*sx,max(xs)*sx; y0,y1=min(ys)*sy,max(ys)*sy
        fs=max(4.0,min(18.0,(y1-y0)*0.82))
        point=fitz.Point(x0,max(y0+fs,min(y1,page.rect.height-1)))
        kwargs=dict(fontsize=fs,render_mode=3,overlay=True)
        if font_path: kwargs.update(fontname="ocrfont",fontfile=str(font_path))
        else: kwargs.update(fontname="helv")
        try: page.insert_text(point,line.text,**kwargs)
        except Exception:
            # keep processing; the prep report will still preserve Paddle OCR JSON
            pass


def build_normalized_pdf(pdf: Path, out_pdf: Path, page_quality: list[PageQuality], paddle_pages: dict[int,PaddlePage], dpi: int = 220) -> dict:
    src=fitz.open(pdf); out=fitz.open(); font=_find_unicode_font(); notes=[]; ocr_pages=[]; failed=[]
    tmp=Path(tempfile.mkdtemp(prefix="scipdf_pages_"))
    try:
        for i,p in enumerate(src):
            q=page_quality[i]
            if q.good_text_layer:
                out.insert_pdf(src,from_page=i,to_page=i)
                continue
            pp=paddle_pages.get(i+1)
            if not pp or pp.error or not pp.ocr_lines:
                out.insert_pdf(src,from_page=i,to_page=i)
                failed.append(i+1)
                notes.append(f"page {i+1}: bad text layer, PaddleOCR unavailable/empty")
                continue
            png=tmp/f"p{i+1:04d}.png"; w,h=_render_page(p,png,dpi)
            np=out.new_page(width=p.rect.width,height=p.rect.height)
            np.insert_image(np.rect,filename=str(png))
            _overlay_ocr(np,pp.ocr_lines,w,h,font)
            ocr_pages.append(i+1)
        out_pdf.parent.mkdir(parents=True,exist_ok=True)
        if out_pdf.exists(): out_pdf.unlink()
        out.save(out_pdf,garbage=4,deflate=True)
    finally:
        out.close(); src.close()
        import shutil; shutil.rmtree(tmp,ignore_errors=True)
    return {"normalized_pdf":str(out_pdf),"ocr_replaced_pages":ocr_pages,"ocr_failed_pages":failed,"font":str(font) if font else None,"notes":notes}

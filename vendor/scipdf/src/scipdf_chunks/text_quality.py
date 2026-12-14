from __future__ import annotations
import math
from pathlib import Path
import pymupdf as fitz
from .models import PageQuality


def _quality(text: str, min_chars: int, min_alnum_ratio: float, max_replacement_ratio: float, page_no: int) -> PageQuality:
    compact = "".join(ch for ch in (text or "") if not ch.isspace())
    n = len(compact)
    alnum = sum(ch.isalnum() for ch in compact)
    repl = sum(ch in "�□" for ch in compact)
    ar = alnum / n if n else 0.0
    rr = repl / n if n else 1.0
    reasons=[]
    if n < min_chars: reasons.append(f"too_few_chars:{n}<{min_chars}")
    if ar < min_alnum_ratio: reasons.append(f"low_alnum_ratio:{ar:.3f}<{min_alnum_ratio:.3f}")
    if rr > max_replacement_ratio: reasons.append(f"replacement_ratio:{rr:.3f}>{max_replacement_ratio:.3f}")
    good = not reasons
    return PageQuality(page=page_no,native_chars=n,alnum_ratio=ar,replacement_ratio=rr,good_text_layer=good,reason="ok" if good else ";".join(reasons))


def inspect_pdf(path: Path, min_chars: int = 120, min_alnum_ratio: float = 0.55, max_replacement_ratio: float = 0.03) -> list[PageQuality]:
    doc=fitz.open(path)
    out=[]
    try:
        for i,p in enumerate(doc):
            out.append(_quality(p.get_text("text"),min_chars,min_alnum_ratio,max_replacement_ratio,i+1))
    finally:
        doc.close()
    return out

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf

from .models import Coord, DocumentBlock, ParsedDocument, PaddlePage, SentenceUnit
from .paddle_adapter import _rows_to_markdown
from .utils import normalize_ws

ASSET_LABELS = {"table", "image", "figure", "chart"}
SKIP_LAYOUT_LABELS = {"number", "page_number", "footer", "header"}
HEADING_LABELS = {"title", "section_title", "paragraph_title", "heading", "doc_title"}
TEXT_LABELS = {
    "text", "paragraph", "content", "abstract", "list", "list_item", "reference",
    "figure_caption", "table_caption", "caption", "formula_caption", "footnote",
} | HEADING_LABELS

STANDARD_HEADINGS = {
    "abstract", "introduction", "background", "methods", "materials and methods", "patients",
    "patients and methods", "results", "discussion", "conclusion", "conclusions", "references",
    "acknowledgements", "acknowledgments", "literature", "литература", "список литературы",
    "материалы и методы", "методы", "результаты", "обсуждение", "заключение", "выводы",
}


def _fallback_sentences(text: str) -> list[str]:
    text = normalize_ws(text)
    if not text:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZА-ЯЁ0-9«\"(])", text)
    return [normalize_ws(x) for x in parts if normalize_ws(x)]


def _tokens(text: str) -> list[str]:
    return re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", (text or "").lower())


def _counter_overlap(reference: str, candidate: str) -> float:
    """Recall-like token overlap: how much of reference is represented by candidate."""
    a = Counter(_tokens(reference))
    b = Counter(_tokens(candidate))
    total = sum(a.values())
    if not total:
        return 1.0
    return sum(min(n, b[t]) for t, n in a.items()) / total


def _rect_overlap_ratio(a: pymupdf.Rect, b: pymupdf.Rect, denominator: str = "a") -> float:
    inter = a & b
    if inter.is_empty:
        return 0.0
    den = a.get_area() if denominator == "a" else min(a.get_area(), b.get_area())
    return inter.get_area() / max(den, 1e-6)


def _coerce_bbox(box: list[float] | tuple[float, ...]) -> list[float]:
    vals = [float(x) for x in box]
    if len(vals) == 4:
        return vals
    if len(vals) >= 8 and len(vals) % 2 == 0:
        xs = vals[0::2]; ys = vals[1::2]
        return [min(xs), min(ys), max(xs), max(ys)]
    return vals[:4]


def _bbox_px_to_pdf(bbox: list[float], pp: PaddlePage, page: pymupdf.Page) -> tuple[pymupdf.Rect, Coord] | None:
    bbox = _coerce_bbox(bbox)
    if len(bbox) < 4 or not pp.width_px or not pp.height_px:
        return None
    sx = page.rect.width / max(pp.width_px, 1)
    sy = page.rect.height / max(pp.height_px, 1)
    x0, y0, x1, y1 = bbox[:4]
    rect = pymupdf.Rect(x0 * sx, y0 * sy, x1 * sx, y1 * sy)
    rect &= page.rect
    if rect.is_empty:
        return None
    return rect, Coord(page=pp.page, x=rect.x0, y=rect.y0, w=rect.width, h=rect.height)


def _page_words(page: pymupdf.Page) -> list[tuple]:
    try:
        return list(page.get_text("words", sort=True))
    except TypeError:
        return list(page.get_text("words"))


def _words_in_rect(words: list[tuple], rect: pymupdf.Rect, margin: float = 0.75) -> list[tuple]:
    out = []
    expanded = pymupdf.Rect(rect.x0 - margin, rect.y0 - margin, rect.x1 + margin, rect.y1 + margin)
    for w in words:
        if len(w) < 5:
            continue
        x0, y0, x1, y1 = map(float, w[:4])
        cx = (x0 + x1) / 2; cy = (y0 + y1) / 2
        if expanded.contains(pymupdf.Point(cx, cy)):
            out.append(w)
    return out


def _text_from_words(words: list[tuple], rect: pymupdf.Rect) -> str:
    selected = _words_in_rect(words, rect)
    if not selected:
        return ""
    # PyMuPDF words carry block_no, line_no, word_no. Reconstruct in that stable order.
    selected.sort(key=lambda w: (w[5] if len(w) > 5 else 0, w[6] if len(w) > 6 else 0,
                                 w[7] if len(w) > 7 else 0, float(w[1]), float(w[0])))
    lines: list[str] = []
    cur_key = None; cur: list[str] = []
    for w in selected:
        key = (w[5] if len(w) > 5 else 0, w[6] if len(w) > 6 else 0)
        if cur_key is not None and key != cur_key:
            if cur:
                lines.append(" ".join(cur))
            cur = []
        cur_key = key
        cur.append(str(w[4]))
    if cur:
        lines.append(" ".join(cur))
    return normalize_ws(" ".join(lines))


def _native_lines(words: list[tuple]) -> list[dict[str, Any]]:
    groups: dict[tuple[int, int], list[tuple]] = {}
    for w in words:
        if len(w) < 8:
            continue
        key = (int(w[5]), int(w[6]))
        groups.setdefault(key, []).append(w)
    out = []
    for key, ws in groups.items():
        ws.sort(key=lambda x: int(x[7]))
        text = normalize_ws(" ".join(str(x[4]) for x in ws))
        rect = pymupdf.Rect(min(float(x[0]) for x in ws), min(float(x[1]) for x in ws),
                            max(float(x[2]) for x in ws), max(float(x[3]) for x in ws))
        out.append({"key": key, "text": text, "rect": rect, "words": ws, "y": rect.y0})
    out.sort(key=lambda x: (x["rect"].y0, x["rect"].x0))
    return out




def _visual_lines(words: list[tuple]) -> list[dict[str, Any]]:
    """Group words by visual baseline, ignoring PDF block/line IDs.

    Tables in born-digital PDFs often encode every column as a separate PDF text line even when
    the cells are visually on the same row.  Grouping by y-center recovers the visual row.
    """
    ws = [w for w in words if len(w) >= 5]
    if not ws:
        return []
    heights = [max(1.0, float(w[3]) - float(w[1])) for w in ws]
    med_h = sorted(heights)[len(heights)//2]
    tol = max(2.0, med_h * 0.55)
    ordered = sorted(ws, key=lambda w: (((float(w[1]) + float(w[3])) / 2), float(w[0])))
    groups: list[list[tuple]] = []
    centers: list[float] = []
    for w in ordered:
        cy = (float(w[1]) + float(w[3])) / 2
        best = None
        best_d = None
        for i, c in enumerate(centers):
            d = abs(cy - c)
            if d <= tol and (best_d is None or d < best_d):
                best = i; best_d = d
        if best is None:
            groups.append([w]); centers.append(cy)
        else:
            groups[best].append(w)
            centers[best] = sum((float(x[1]) + float(x[3])) / 2 for x in groups[best]) / len(groups[best])
    out = []
    for grp in groups:
        grp.sort(key=lambda x: float(x[0]))
        rect = pymupdf.Rect(min(float(x[0]) for x in grp), min(float(x[1]) for x in grp),
                            max(float(x[2]) for x in grp), max(float(x[3]) for x in grp))
        out.append({
            "text": normalize_ws(" ".join(str(x[4]) for x in grp)),
            "rect": rect, "words": grp, "y": (rect.y0 + rect.y1) / 2,
        })
    out.sort(key=lambda x: (x["y"], x["rect"].x0))
    return out

def _norm_number(s: str) -> str:
    return re.sub(r"[^0-9.,]", "", s or "").replace(",", ".")


def _refine_column_boundaries(boundaries: list[float], lines: list[dict[str, Any]], y0: float, y1: float) -> list[float]:
    table_lines = [ln for ln in lines if y0 - 4 <= (ln["rect"].y0 + ln["rect"].y1) / 2 <= y1 + 4]
    refined: list[float] = []
    for b in boundaries:
        best = b; best_score = -1e9
        for step in range(-90, 61, 2):
            c = b + step
            crossing = 0; split = 0; gap_bonus = 0.0
            for ln in table_lines:
                ws = ln["words"]
                if not ws:
                    continue
                if any(float(w[0]) < c < float(w[2]) for w in ws):
                    crossing += 1
                left = [w for w in ws if float(w[2]) <= c]
                right = [w for w in ws if float(w[0]) >= c]
                if left and right:
                    split += 1
                    gap = min(float(w[0]) for w in right) - max(float(w[2]) for w in left)
                    if gap > 0:
                        gap_bonus += min(gap, 60.0) / 30.0
            score = split * 1.8 + gap_bonus - crossing * 8.0 - abs(c - b) * 0.015
            if score > best_score:
                best_score = score; best = c
        refined.append(best)
    # Keep boundaries strictly increasing.
    for i in range(1, len(refined)):
        refined[i] = max(refined[i], refined[i-1] + 8.0)
    return refined



def _is_numeric_token(text: str) -> bool:
    """True for standalone table numbers, percentages and simple inequalities."""
    t = normalize_ws(text).replace("−", "-").replace("–", "-")
    return bool(re.fullmatch(r"[<>≤≥]?\s*\d+(?:[.,]\d+)?%?", t))


def _cluster_positions(values: list[float], tolerance: float) -> list[tuple[float, int]]:
    if not values:
        return []
    clusters: list[list[float]] = []
    for x in sorted(values):
        if not clusters or abs(x - (sum(clusters[-1]) / len(clusters[-1]))) > tolerance:
            clusters.append([x])
        else:
            clusters[-1].append(x)
    return [(sum(c) / len(c), len(c)) for c in clusters]


def _numeric_ranges_from_line(words: list[tuple]) -> list[str]:
    """Recover logical numeric headers such as '90 to 99' from native PDF words."""
    if not words:
        return []
    ws = sorted(words, key=lambda w: float(w[0]))
    text = " ".join(str(w[4]) for w in ws)
    text = text.replace("–", " to ").replace("—", " to ")
    # Range columns are common in clinical tables. Keep order and do not merge adjacent ranges.
    pat = re.compile(r"(?:[<>≤≥]?\s*\d+(?:[.,]\d+)?)(?:\s*(?:to|-)\s*\d+(?:[.,]\d+)?)?", re.I)
    return [normalize_ws(m.group(0)) for m in pat.finditer(text)]


def _native_table_from_geometry(asset, pp: PaddlePage, page: pymupdf.Page, words: list[tuple]) -> dict[str, Any] | None:
    """Infer a born-digital table lattice from native PDF coordinates.

    Paddle remains authoritative for *where the table is*.  For born-digital PDFs we infer
    numeric column centers from repeated x positions across data rows.  This repairs a common
    PP-Structure failure where a multi-level header merges neighbouring columns (for example
    ``70 to 79`` + ``60 to 69``) even though the native PDF text positions clearly separate them.

    The routine is deliberately conservative: it activates only when at least two repeated
    numeric columns can be inferred from two or more data rows.  Simple two-column tables keep
    the existing Paddle/cell-box path.
    """
    mapped = _bbox_px_to_pdf(asset.bbox_px, pp, page)
    if not mapped:
        return None
    rect, _ = mapped
    # PP-Structure may vertically shift/trim cell boxes after unwarping.  Keep its x-range but
    # scan a modestly expanded y-range in the native PDF so the last visual rows are not lost.
    scan_rect = pymupdf.Rect(
        max(page.rect.x0, rect.x0 - 2.0),
        max(page.rect.y0, rect.y0 - 6.0),
        min(page.rect.x1, rect.x1 + 2.0),
        min(page.rect.y1, rect.y1 + max(30.0, rect.height * 0.35)),
    )
    in_words = _words_in_rect(words, scan_rect, margin=1.2)
    lines = _visual_lines(in_words)
    if len(lines) < 3:
        return None

    # A data row normally starts near the left edge with a label and contains >=2 numeric cells.
    # The 27% threshold excludes centered numeric header rows in typical journal tables.
    left_limit = rect.x0 + rect.width * 0.27
    data_lines: list[dict[str, Any]] = []
    numeric_centers: list[float] = []
    for ln in lines:
        lws = sorted(ln["words"], key=lambda w: float(w[0]))
        nums = [w for w in lws if _is_numeric_token(str(w[4]))]
        if len(nums) < 2:
            continue
        alpha = [w for w in lws if any(ch.isalpha() for ch in str(w[4]))]
        if not alpha or float(lws[0][0]) > left_limit:
            continue
        data_lines.append(ln)
        numeric_centers.extend((float(w[0]) + float(w[2])) / 2 for w in nums)

    if len(data_lines) < 2:
        return None

    tol = max(4.0, rect.width * 0.026)
    clusters = _cluster_positions(numeric_centers, tol)
    min_support = max(2, int(round(len(data_lines) * 0.28)))
    centers = [x for x, n in clusters if n >= min_support]
    if len(centers) < 2:
        return None

    # Remove accidental duplicate clusters that are unrealistically close relative to the table.
    centers.sort()
    cleaned: list[float] = []
    for x in centers:
        if not cleaned or x - cleaned[-1] >= max(8.0, rect.width * 0.035):
            cleaned.append(x)
        else:
            cleaned[-1] = (cleaned[-1] + x) / 2
    centers = cleaned
    if len(centers) < 2:
        return None

    first_data_y = min(float(ln["rect"].y0) for ln in data_lines)

    # Label/numeric boundary: use the visible whitespace gap before the first numeric cell.
    label_boundaries: list[float] = []
    for ln in data_lines:
        lws = sorted(ln["words"], key=lambda w: float(w[0]))
        numeric_ws = [w for w in lws if _is_numeric_token(str(w[4]))]
        if not numeric_ws:
            continue
        first_num = min(numeric_ws, key=lambda w: float(w[0]))
        left = [w for w in lws if float(w[2]) <= float(first_num[0]) and not _is_numeric_token(str(w[4]))]
        if left:
            label_end = max(float(w[2]) for w in left)
            label_boundaries.append((label_end + float(first_num[0])) / 2)
    if label_boundaries:
        label_boundary = sorted(label_boundaries)[len(label_boundaries)//2]
    else:
        gap = (centers[1] - centers[0]) if len(centers) > 1 else rect.width * 0.12
        label_boundary = centers[0] - max(gap * 0.6, 12.0)

    numeric_boundaries = [(a + b) / 2 for a, b in zip(centers, centers[1:])]

    def numeric_col(cx: float) -> int:
        j = 0
        while j < len(numeric_boundaries) and cx >= numeric_boundaries[j]:
            j += 1
        return j

    data_rows: list[list[str]] = []
    for ln in sorted(data_lines, key=lambda x: float(x["rect"].y0)):
        buckets: list[list[tuple]] = [[] for _ in range(1 + len(centers))]
        for w in sorted(ln["words"], key=lambda z: float(z[0])):
            cx = (float(w[0]) + float(w[2])) / 2
            if cx < label_boundary:
                buckets[0].append(w)
            else:
                col = 1 + numeric_col(cx)
                # Long label words that slightly cross the boundary should stay in the label cell.
                if not _is_numeric_token(str(w[4])) and float(w[0]) < centers[0] - 5:
                    buckets[0].append(w)
                else:
                    buckets[min(col, len(buckets)-1)].append(w)
        row: list[str] = []
        for bw in buckets:
            bw.sort(key=lambda z: float(z[0]))
            row.append(normalize_ws(" ".join(str(z[4]) for z in bw)))
        if row[0] and sum(bool(c) for c in row[1:]) >= 2:
            data_rows.append(row)

    if len(data_rows) < 2:
        return None

    # Native header line: choose the closest line above the data whose logical numeric ranges
    # match the inferred numeric-column count.
    header_values: list[str] = []
    header_line = None
    for ln in sorted((x for x in lines if float(x["rect"].y0) < first_data_y), key=lambda x: float(x["rect"].y0), reverse=True):
        vals = _numeric_ranges_from_line(ln["words"])
        if len(vals) == len(centers):
            header_values = vals
            header_line = ln
            break
    if not header_values:
        header_values = [f"Column {i+2}" for i in range(len(centers))]

    header_y = float(header_line["rect"].y0) if header_line else first_data_y
    # Spanning header, e.g. "Range of movement" / "Strength".
    span_text = ""
    prior_lines = [x for x in lines if float(x["rect"].y1) <= header_y + 1]
    for ln in sorted(prior_lines, key=lambda x: float(x["rect"].y0), reverse=True):
        txt = normalize_ws(ln["text"])
        if not txt or re.search(r"\btable\b|\bтаблица\b", txt, re.I):
            continue
        if _numeric_ranges_from_line(ln["words"]):
            continue
        # Center/right-positioned short phrase is a likely spanning header.
        if len(txt.split()) <= 6 and any(ch.isalpha() for ch in txt) and float(ln["rect"].x0) >= rect.x0 + rect.width * 0.18:
            span_text = txt
            break

    # Caption starts with Table/Таблица and may continue on the next line(s) before the spanning/header row.
    caption = ""
    caption_start = None
    cutoff_y = float(header_line["rect"].y0) if header_line else first_data_y
    if span_text:
        for ln in prior_lines:
            if normalize_ws(ln["text"]) == span_text:
                cutoff_y = min(cutoff_y, float(ln["rect"].y0))
                break
    ordered = sorted(lines, key=lambda x: (float(x["rect"].y0), float(x["rect"].x0)))
    for i, ln in enumerate(ordered):
        if re.search(r"\btable\s+[ivxlcdm0-9]+\b|\bтаблица\s*\d+\b", normalize_ws(ln["text"]), re.I):
            caption_start = i
            break
    if caption_start is not None:
        cap_parts = []
        for ln in ordered[caption_start:]:
            if float(ln["rect"].y0) >= cutoff_y - 1:
                break
            cap_parts.append(normalize_ws(ln["text"]))
        caption = normalize_ws(" ".join(x for x in cap_parts if x))

    # Keep the label header neutral unless the spanning header clearly gives a safe name.
    label_header = "Row label"
    low_span = span_text.lower()
    if "movement" in low_span:
        label_header = "Movement"
    elif "strength" in low_span:
        label_header = "Group"

    rows = [[label_header] + header_values] + data_rows
    return {
        "rows": rows,
        "has_header": True,
        "column_count": 1 + len(centers),
        "numeric_column_centers_pdf": [round(x, 3) for x in centers],
        "caption": caption,
        "header_spans": ([{"text": span_text, "from_col": 1, "to_col": len(centers)}] if span_text else []),
        "method": "native_pdf_geometry_lattice",
    }


def _native_table_rows_from_anchors(asset, pp: PaddlePage, page: pymupdf.Page, words: list[tuple], paddle_rows: list[list[str]]) -> list[list[str]] | None:
    """Reconstruct rows from native PDF lines using Paddle rows as anchors.

    PP-Structure cell y-coordinates can be shifted after document preprocessing. Numeric anchors
    remain robust: find each Paddle row's distinctive number in the native PDF, then collect all
    native lines until the next row anchor and split columns by Paddle x geometry.
    """
    if len(paddle_rows) < 2:
        return None
    lines = _native_lines(words)
    if not lines:
        return None
    anchors: list[float] = []
    for row in paddle_rows:
        nums = []
        for cell in row:
            nums += re.findall(r"\d+(?:[.,]\d+)?", cell or "")
        nums = [n for n in nums if len(n) >= 1]
        hit = None
        for n in reversed(nums):
            nn = _norm_number(n)
            for line in lines:
                if any(_norm_number(str(w[4])) == nn for w in line["words"]):
                    hit = float(line["rect"].y0); break
            if hit is not None:
                break
        if hit is None:
            return None
        anchors.append(hit)
    if any(b <= a for a, b in zip(anchors, anchors[1:])):
        return None

    boxes = list(asset.metadata.get("cell_box_list") or [])
    row_lengths = [int(x) for x in (asset.metadata.get("table_row_lengths") or [])]
    width = max(row_lengths) if row_lengths else max(len(r) for r in paddle_rows)
    if width < 2 or not boxes:
        return None
    # Infer x column boundaries from Paddle boxes. x coordinates are usually stable even when y
    # coordinates are shifted by unwarping.
    sx = page.rect.width / max(pp.width_px or 1, 1)
    first_row_n = row_lengths[0] if row_lengths else width
    first_boxes = [_coerce_bbox(b) for b in boxes[:first_row_n]]
    if len(first_boxes) < width:
        return None
    boundaries = []
    for j in range(width - 1):
        left_end = first_boxes[j][2] * sx
        right_start = first_boxes[j + 1][0] * sx
        boundaries.append((left_end + right_start) / 2)

    diffs = [b - a for a, b in zip(anchors, anchors[1:])]
    typical = sorted(diffs)[len(diffs)//2] if diffs else 24.0
    boundaries = _refine_column_boundaries(boundaries, lines, anchors[0], anchors[-1] + max(typical * 1.6, 25.0))
    result: list[list[str]] = []
    for i, y0 in enumerate(anchors):
        y1 = anchors[i + 1] - 1.0 if i + 1 < len(anchors) else y0 + max(typical * 1.55, 24.0)
        cell_words: list[list[tuple]] = [[] for _ in range(width)]
        for line in lines:
            cy = (line["rect"].y0 + line["rect"].y1) / 2
            if not (y0 - 2.5 <= cy < y1):
                continue
            for w in line["words"]:
                cx = (float(w[0]) + float(w[2])) / 2
                col = 0
                while col < len(boundaries) and cx >= boundaries[col]:
                    col += 1
                cell_words[col].append(w)
        row_out = []
        for ws in cell_words:
            if not ws:
                row_out.append(""); continue
            ws.sort(key=lambda w: (float(w[1]), float(w[0])))
            row_out.append(normalize_ws(" ".join(str(w[4]) for w in ws)))
        result.append(row_out)
    if sum(bool(c) for r in result for c in r) < max(2, len(result)):
        return None
    return result


def _clip_text(page: pymupdf.Page, rect: pymupdf.Rect, fallback: str = "", words: list[tuple] | None = None) -> str:
    txt = _text_from_words(words if words is not None else _page_words(page), rect)
    if sum(ch.isalnum() for ch in txt) >= 8:
        return txt
    return normalize_ws(fallback)


def _table_from_pdf(asset, pp: PaddlePage, page: pymupdf.Page, words: list[tuple]) -> tuple[str, dict[str, Any]]:
    boxes = list(asset.metadata.get("cell_box_list") or [])
    row_lengths = [int(x) for x in (asset.metadata.get("table_row_lengths") or [])]
    ocr_cells = [normalize_ws(str(x)) for x in (asset.metadata.get("table_cells_ocr") or [])]
    diagnostics: dict[str, Any] = {
        "detection_status": "detected", "transcription_status": "image_only",
        "verification_status": "needs_review", "cell_text_source": "paddle",
    }
    if not row_lengths or sum(row_lengths) != len(ocr_cells):
        diagnostics["table_structure_available"] = False
        diagnostics["table_data"] = None
        return asset.text, diagnostics

    paddle_width = max(row_lengths) if row_lengths else 0
    paddle_rows: list[list[str]] = []
    pos = 0
    for n in row_lengths:
        r = ocr_cells[pos:pos+n] + [""] * max(0, paddle_width - n)
        paddle_rows.append(r); pos += n

    # v5: for born-digital PDFs, infer the real column lattice from repeated native x positions.
    # This is especially important for multi-level headers where PP-Structure may merge adjacent
    # columns even though their data values are geometrically distinct.
    geometry = _native_table_from_geometry(asset, pp, page, words)

    # Existing row-anchor reconstruction remains a useful fallback for two-column tables and
    # cases where a native lattice cannot be inferred conservatively.
    native_rows = _native_table_rows_from_anchors(asset, pp, page, words, paddle_rows)
    rows = native_rows or paddle_rows
    has_header = bool(asset.metadata.get("table_has_header"))
    source = "native_pdf_row_anchor_reconstruction" if native_rows else "paddle_table_ocr"
    caption = ""
    header_spans: list[dict[str, Any]] = []
    native_inferred_width = None

    if geometry:
        native_inferred_width = int(geometry["column_count"])
        # Prefer native geometry when it discovers more columns than Paddle, or when it has the
        # same width but supplies a coherent explicit header + >=2 data rows.  The latter also
        # repairs malformed cell-box boundaries without changing table dimensionality.
        if native_inferred_width >= paddle_width and len(geometry["rows"]) >= 3:
            rows = geometry["rows"]
            has_header = True
            source = geometry["method"]
            caption = geometry.get("caption") or ""
            header_spans = list(geometry.get("header_spans") or [])

    # Prefer the Paddle cell when the legacy native reconstruction is clearly implausible relative
    # to it. Do not run this repair on the geometry-lattice path: its cells intentionally differ
    # when Paddle merged columns.
    if native_rows and source == "native_pdf_row_anchor_reconstruction":
        repaired: list[list[str]] = []
        for nr, pr in zip(native_rows, paddle_rows):
            rr = []
            for native, paddle in zip(nr, pr):
                if native and paddle:
                    nt = set(_tokens(native)); pt = set(_tokens(paddle))
                    agree = len(nt & pt) / max(len(pt), 1)
                    pnums = {_norm_number(x) for x in re.findall(r"\d+(?:[.,]\d+)?", paddle)}
                    nnums = {_norm_number(x) for x in re.findall(r"\d+(?:[.,]\d+)?", native)}
                    numeric_ok = not pnums or bool(pnums & nnums)
                    if agree < 0.25 and not numeric_ok:
                        rr.append(paddle)
                    else:
                        rr.append(native)
                else:
                    rr.append(native or paddle)
            repaired.append(rr)
        rows = repaired

    md_table = _rows_to_markdown(rows, has_header) or asset.text
    md = (caption + "\n\n" + md_table).strip() if caption else md_table
    cells = [c for r in rows for c in r]
    nonempty = sum(bool(c.strip()) for c in cells)
    fill_ratio = nonempty / max(len(cells), 1)
    orphan_numeric_rows = 0
    for r in rows[1:] if has_header and len(rows) > 1 else rows:
        has_number = any(re.search(r"\d", c) for c in r)
        labels = [c for c in r if c and not re.fullmatch(r"[\d\s.,%–—<>≤≥-]+", c)]
        if has_number and not labels:
            orphan_numeric_rows += 1

    schema_conflict = bool(native_inferred_width and native_inferred_width > paddle_width)
    quality = "high"
    if fill_ratio < 0.85 or orphan_numeric_rows or schema_conflict:
        quality = "medium"
    if fill_ratio < 0.6 or orphan_numeric_rows >= 2:
        quality = "low"

    verification_status = "auto_checked"
    if quality == "low":
        verification_status = "needs_review"
    elif schema_conflict:
        # The conflict was resolved by native geometry, but surface it for traceability.
        verification_status = "auto_repaired_schema_conflict"

    width = max((len(r) for r in rows), default=paddle_width)
    diagnostics.update({
        "table_structure_available": True,
        "transcription_status": "parsed" if nonempty else "detected_not_parsed",
        "verification_status": verification_status,
        "table_data": {
            "rows": rows,
            "has_header": has_header,
            "column_count": width,
            "caption": caption or None,
            "header_spans": header_spans,
        },
        "paddle_column_count": paddle_width,
        "native_inferred_column_count": native_inferred_width,
        "schema_conflict": schema_conflict,
        "cell_count": len(cells), "empty_cell_count": len(cells) - nonempty,
        "fill_ratio": round(fill_ratio, 3), "orphan_numeric_rows": orphan_numeric_rows,
        "automatic_quality": quality, "cell_text_source": source,
    })
    if geometry:
        diagnostics["numeric_column_centers_pdf"] = geometry.get("numeric_column_centers_pdf")
    return md, diagnostics

def _coord_union(coords: list[Coord], page_no: int) -> pymupdf.Rect | None:
    cs = [c for c in coords if c.page == page_no]
    if not cs:
        return None
    return pymupdf.Rect(min(c.x for c in cs), min(c.y for c in cs),
                        max(c.x + c.w for c in cs), max(c.y + c.h for c in cs))


def _anchor(block: DocumentBlock) -> tuple[int, float]:
    if block.coords:
        page = min(c.page for c in block.coords)
        ys = [c.y for c in block.coords if c.page == page]
        return page, min(ys) if ys else 0.0
    if block.pages:
        return min(block.pages), 0.0
    return 10**9, 10**9


def _section_resolver(original_blocks: list[DocumentBlock]):
    anchors: list[tuple[int, float, list[str], str]] = []
    for b in original_blocks:
        if not b.section_path or b.kind == "abstract":
            continue
        page, y = _anchor(b)
        if page >= 10**9:
            continue
        anchors.append((page, y, b.section_path.copy(), b.kind))
    anchors.sort(key=lambda x: (x[0], x[1], 0 if x[3] == "heading" else 1))

    def resolve(page: int, y: float) -> list[str]:
        prior = [x for x in anchors if x[0] < page or (x[0] == page and x[1] <= y + 1.0)]
        return prior[-1][2].copy() if prior else []

    return resolve


def _looks_like_heading(text: str, label: str) -> bool:
    t = normalize_ws(text)
    if not t or len(t) > 140:
        return False
    if label in HEADING_LABELS:
        return True
    low = t.lower().strip(" .:")
    if low in STANDARD_HEADINGS:
        return True
    alpha = [c for c in t if c.isalpha()]
    return bool(alpha) and len(t.split()) <= 8 and sum(c.isupper() for c in alpha) / len(alpha) >= 0.88


def _section_after_heading(base: list[str], heading: str) -> list[str]:
    h = normalize_ws(heading)
    low = h.lower().strip(" .:")
    # Canonical top-level headings reset stale GROBID context (e.g. RESULTS -> DISCUSSION).
    if low in STANDARD_HEADINGS or (h.isupper() and len(h.split()) <= 8):
        return [h]
    if base and normalize_ws(base[-1]).lower() == h.lower():
        return base.copy()
    return base + [h]


def _make_sentences(document_id: str, block_id: str, text: str, section: list[str], pages: list[int], coords: list[Coord], start: int):
    out: list[SentenceUnit] = []
    ids: list[str] = []
    n = start
    for part in _fallback_sentences(text):
        n += 1
        sid = f"{document_id}_merge_sent_{n:05d}"
        out.append(SentenceUnit(sentence_id=sid, text=part, section_path=section.copy(), pages=pages.copy(), coords=coords.copy(), source_block_id=block_id))
        ids.append(sid)
    return out, ids, n


def _image_overlap(page: pymupdf.Page, rect: pymupdf.Rect) -> float:
    best = 0.0
    try:
        for info in page.get_image_info(xrefs=True):
            bbox = info.get("bbox")
            if not bbox:
                continue
            r = pymupdf.Rect(bbox)
            best = max(best, _rect_overlap_ratio(rect, r, "a"))
    except Exception:
        pass
    return best


def _validate_figure(page: pymupdf.Page, rect: pymupdf.Rect, words: list[tuple], paddle_text: str) -> dict[str, Any]:
    native = _text_from_words(words, rect)
    alnum = sum(ch.isalnum() for ch in native)
    img_overlap = _image_overlap(page, rect)
    # Large prose regions mislabelled as figures are common. A real raster figure usually has
    # substantial image overlap; a vector figure may not, so only downgrade when text is dominant.
    text_dominant = alnum >= 120 and img_overlap < 0.08
    return {
        "accepted": not text_dominant,
        "image_overlap_ratio": round(img_overlap, 3),
        "native_text_chars": len(native),
        "native_alnum_chars": alnum,
        "downgrade_reason": "text_dominant_no_image_overlap" if text_dominant else None,
        "native_text": native,
    }


def _deduplicate_blocks(blocks: list[DocumentBlock]) -> tuple[list[DocumentBlock], int]:
    kept: list[DocumentBlock] = []
    removed = 0
    for b in blocks:
        if b.kind not in {"paragraph", "heading"} or not b.text.strip():
            kept.append(b); continue
        duplicate = False
        for k in reversed(kept[-12:]):
            if k.kind not in {"paragraph", "heading"} or not set(k.pages) & set(b.pages):
                continue
            if len(_tokens(b.text)) < 4 or len(_tokens(k.text)) < 4:
                continue
            recall_b = _counter_overlap(b.text, k.text)
            recall_k = _counter_overlap(k.text, b.text)
            if min(recall_b, recall_k) >= 0.9:
                duplicate = True; break
        if duplicate:
            removed += 1
        else:
            kept.append(b)
    return kept, removed


def _native_block_recovery(page: pymupdf.Page, page_no: int, existing: list[DocumentBlock], asset_rects: list[pymupdf.Rect],
                           section_resolver, counter_start: int, document_id: str):
    """Recover native text lines missed by Paddle layout without duplicating existing prose.

    Recovery is line-based rather than PyMuPDF-block-based because one PDF text block may span an
    abstract plus the first body paragraph; block-level overlap can therefore hide a genuinely
    missing line. Consecutive missing lines are grouped back into compact paragraphs.
    """
    words = _page_words(page)
    lines = _native_lines(words)
    existing_text = " ".join(b.text for b in existing if page_no in b.pages and b.kind in {"paragraph", "heading"})
    existing_norm = normalize_ws(existing_text).lower()
    missing: list[dict[str, Any]] = []
    for line in lines:
        text = line["text"]
        if len(_tokens(text)) < 3:
            continue
        rect = line["rect"]
        if any(_rect_overlap_ratio(rect, a, "a") > 0.45 for a in asset_rects):
            continue
        tnorm = normalize_ws(text).lower()
        # Exact line containment is the safest signal. For hyphenation/spacing differences, use
        # token recall but demand a high threshold.
        represented = tnorm in existing_norm or _counter_overlap(text, existing_text) >= 0.92
        if not represented:
            missing.append(line)

    groups: list[list[dict[str, Any]]] = []
    for line in missing:
        if not groups:
            groups.append([line]); continue
        prev = groups[-1][-1]
        vertical_gap = float(line["rect"].y0 - prev["rect"].y1)
        same_column = abs(float(line["rect"].x0 - prev["rect"].x0)) < 70
        if vertical_gap <= 14 and same_column:
            groups[-1].append(line)
        else:
            groups.append([line])

    out_b: list[DocumentBlock] = []
    out_s: list[SentenceUnit] = []
    counter = counter_start
    for idx, group in enumerate(groups):
        text = normalize_ws(" ".join(x["text"] for x in group))
        if len(_tokens(text)) < 3:
            continue
        rect = pymupdf.Rect(min(x["rect"].x0 for x in group), min(x["rect"].y0 for x in group),
                            max(x["rect"].x1 for x in group), max(x["rect"].y1 for x in group))
        section = section_resolver(page_no, rect.y0)
        bid = f"{document_id}_p{page_no:04d}_recovered_{idx + 1:03d}"
        coord = Coord(page=page_no, x=rect.x0, y=rect.y0, w=rect.width, h=rect.height)
        # Interpolate a reading-order position from nearby Paddle blocks so recovered lines are not
        # dumped at the end of the page.
        order_hint = None
        candidates = []
        rc = (rect.y0 + rect.y1) / 2
        for eb in existing:
            if not eb.coords or eb.metadata.get("layout_order") is None:
                continue
            er = pymupdf.Rect(eb.coords[0].x, eb.coords[0].y, eb.coords[0].x + eb.coords[0].w, eb.coords[0].y + eb.coords[0].h)
            ec = (er.y0 + er.y1) / 2
            delta = rc - ec
            candidates.append((abs(delta), float(eb.metadata["layout_order"]) + (0.1 if delta >= 0 else -0.1)))
        if candidates:
            gap, hint = min(candidates, key=lambda x: x[0])
            if gap <= 90:
                order_hint = hint
        made, ids, counter = _make_sentences(document_id, bid, text, section, [page_no], [coord], counter)
        out_s.extend(made)
        meta = {"source": "native_pdf_line_recovery", "order_y": rect.y0, "coverage_recovery": True}
        if order_hint is not None:
            meta["layout_order"] = order_hint
        out_b.append(DocumentBlock(
            block_id=bid, kind="paragraph", text=text, section_path=section, pages=[page_no], coords=[coord], sentence_ids=ids,
            metadata=meta,
        ))
    return out_b, out_s, counter

def _page_coverage(page: pymupdf.Page, blocks: list[DocumentBlock], page_no: int) -> dict[str, Any]:
    native = normalize_ws(page.get_text("text", sort=True))
    represented = " ".join(b.text for b in blocks if page_no in b.pages and b.kind != "figure")
    coverage = _counter_overlap(native, represented)
    nwords = len(_tokens(native))
    return {
        "page": page_no,
        "native_word_count": nwords,
        "represented_word_count": len(_tokens(represented)),
        "coverage": round(coverage, 3),
        "status": "ok" if nwords < 30 or coverage >= 0.85 else ("warning" if coverage >= 0.70 else "low"),
    }


def _attach_table_captions(blocks: list[DocumentBlock]) -> list[DocumentBlock]:
    remove: set[str] = set()
    for i, b in enumerate(blocks):
        if b.kind != "table":
            continue
        marker_idx = None
        for j in range(i - 1, max(-1, i - 7), -1):
            prev = blocks[j]
            if prev.block_id in remove or prev.kind not in {"paragraph", "heading"}:
                continue
            if not prev.pages or not b.pages or min(b.pages) - max(prev.pages) not in {0, 1}:
                break
            t = normalize_ws(prev.text)
            if re.match(r"^(?:таблица|table)(?:\s*[ivxlcdm\d]+)?\s*$", t, flags=re.I):
                marker_idx = j
                break
            if re.match(r"^(?:таблица|table)\s*[ivxlcdm\d]+\b", t, flags=re.I):
                marker_idx = j
                break
        if marker_idx is None:
            continue
        caption_parts = []
        total = 0
        marker_text = normalize_ws(blocks[marker_idx].text)
        caption_parts.append(marker_text); total += len(marker_text); remove.add(blocks[marker_idx].block_id)
        # Some PP-Structure outputs place the title line just before the "Table N" marker because
        # the marker bbox is vertically shifted. Recover that short non-sentential title but render
        # it after the marker in canonical order.
        if marker_idx - 1 >= 0:
            prev = blocks[marker_idx - 1]
            pt = normalize_ws(prev.text)
            if (prev.kind in {"paragraph", "heading"} and prev.pages and
                min(b.pages) - max(prev.pages) in {0, 1} and 8 <= len(pt) <= 260 and
                not re.search(r"[.!?]$", pt) and not re.match(r"^(?:таблица|table)", pt, flags=re.I)):
                caption_parts.append(pt); total += len(pt); remove.add(prev.block_id)
        for k in range(marker_idx + 1, i):
            x = blocks[k]
            if x.kind not in {"paragraph", "heading"} or not x.pages or x.block_id in remove:
                continue
            if min(b.pages) - max(x.pages) not in {0, 1}:
                continue
            t = normalize_ws(x.text)
            if not t or len(t) > 360 or re.search(r"[.!?]$", t):
                break
            if total + len(t) > 500:
                break
            caption_parts.append(t); total += len(t); remove.add(x.block_id)
        if caption_parts:
            caption = " ".join(caption_parts)
            b.text = f"{caption}\n\n{b.text}".strip()
            b.metadata["caption_from_native_or_grobid"] = caption
    return [b for b in blocks if b.block_id not in remove]



def _block_rect(block: DocumentBlock, page_no: int) -> pymupdf.Rect | None:
    cs = [c for c in block.coords if c.page == page_no]
    if not cs:
        return None
    return pymupdf.Rect(
        min(c.x for c in cs), min(c.y for c in cs),
        max(c.x + c.w for c in cs), max(c.y + c.h for c in cs),
    )


def _normalize_section_label(text: str) -> str:
    t = normalize_ws(text).lstrip('#').strip()
    low = t.lower().strip(' .:')
    canonical = {
        'abstract': 'ABSTRACT', 'introduction': 'INTRODUCTION', 'background': 'BACKGROUND',
        'methods': 'METHODS', 'materials and methods': 'MATERIALS AND METHODS',
        'patients': 'PATIENTS', 'patients and methods': 'PATIENTS AND METHODS',
        'results': 'RESULTS', 'discussion': 'DISCUSSION', 'conclusion': 'CONCLUSION',
        'conclusions': 'CONCLUSIONS', 'references': 'REFERENCES', 'literature': 'REFERENCES',
        'литература': 'СПИСОК ЛИТЕРАТУРЫ', 'список литературы': 'СПИСОК ЛИТЕРАТУРЫ',
        'материалы и методы': 'МАТЕРИАЛЫ И МЕТОДЫ', 'методы': 'МЕТОДЫ',
        'результаты': 'РЕЗУЛЬТАТЫ', 'обсуждение': 'ОБСУЖДЕНИЕ',
        'заключение': 'ЗАКЛЮЧЕНИЕ', 'выводы': 'ВЫВОДЫ',
    }
    return canonical.get(low, t)


def _is_known_section(text: str) -> bool:
    low = normalize_ws(text).lstrip('#').strip().lower().strip(' .:')
    return low in STANDARD_HEADINGS


def _starts_lower_text(text: str) -> bool:
    for ch in (text or '').lstrip():
        if ch.isalpha():
            return ch.islower()
        if ch.isdigit():
            return False
    return False


def _ends_sentence(text: str) -> bool:
    t = normalize_ws(text)
    return bool(re.search(r'[.!?…][\]\)\"\'»”’]*$', t))


def _section_key(path: list[str]) -> tuple[str, ...]:
    return tuple(_normalize_section_label(x).lower() for x in (path or []) if normalize_ws(x))


def _is_marginal_boilerplate(block: DocumentBlock, page_no: int, page: pymupdf.Page, meta) -> bool:
    if block.kind not in {'paragraph', 'heading'}:
        return False
    rect = _block_rect(block, page_no)
    if rect is None:
        return False
    text = normalize_ws(block.text)
    if not text:
        return False
    h = float(page.rect.height)
    # Footer/running journal line. Keep real captions slightly above the footer zone.
    if rect.y0 >= h * 0.94:
        low = text.lower()
        if re.match(r'^(?:vol\.|the journal\b|page\b|\d+\s*$)', low) or len(_tokens(text)) <= 10:
            return True
    # Running title or running author header on pages after the first page.
    if page_no > 1 and rect.y0 <= h * 0.08:
        title = normalize_ws(getattr(meta, 'title', None) or '')
        if title and len(_tokens(text)) >= 5 and _counter_overlap(text, title) >= 0.82:
            return True
        author_tokens = set()
        for author in getattr(meta, 'authors', []) or []:
            toks = [t for t in _tokens(author) if len(t) >= 4]
            if toks:
                author_tokens.add(toks[-1])
        tt = set(_tokens(text))
        if author_tokens & tt and len(tt) <= 6:
            return True
    return False


def _vertical_bands(blocks: list[DocumentBlock], page_no: int, gap: float = 32.0) -> list[list[DocumentBlock]]:
    items = []
    for b in blocks:
        r = _block_rect(b, page_no)
        if r is not None:
            items.append((r.y0, r.y1, b))
    items.sort(key=lambda x: (x[0], x[1]))
    if not items:
        return []
    bands: list[list[DocumentBlock]] = []
    cur: list[DocumentBlock] = [items[0][2]]
    end = items[0][1]
    for y0, y1, b in items[1:]:
        if y0 <= end + gap:
            cur.append(b); end = max(end, y1)
        else:
            bands.append(cur); cur = [b]; end = y1
    bands.append(cur)
    return bands


def _order_band_column_aware(blocks: list[DocumentBlock], page_no: int, page_width: float) -> list[DocumentBlock]:
    if len(blocks) <= 1:
        return blocks[:]
    mid = page_width / 2.0
    rects = {b.block_id: _block_rect(b, page_no) for b in blocks}
    nonspanning = []
    spanning = []
    for b in blocks:
        r = rects[b.block_id]
        if r is None:
            continue
        crosses = r.x0 < mid - page_width * 0.08 and r.x1 > mid + page_width * 0.08
        if r.width >= page_width * 0.68 or crosses:
            spanning.append(b)
        else:
            nonspanning.append(b)
    left = [b for b in nonspanning if rects[b.block_id].get_area() and (rects[b.block_id].x0 + rects[b.block_id].x1) / 2 < mid]
    right = [b for b in nonspanning if b not in left]
    # Require real evidence of two columns. Otherwise preserve ordinary top-to-bottom geometry.
    two_col = bool(left and right)
    if two_col:
        lc = sum((rects[b.block_id].x0 + rects[b.block_id].x1) / 2 for b in left) / len(left)
        rc = sum((rects[b.block_id].x0 + rects[b.block_id].x1) / 2 for b in right) / len(right)
        two_col = rc - lc >= page_width * 0.25
    if not two_col:
        return sorted(blocks, key=lambda b: (rects[b.block_id].y0 if rects[b.block_id] else 1e9,
                                             rects[b.block_id].x0 if rects[b.block_id] else 1e9,
                                             b.block_id))
    left.sort(key=lambda b: (rects[b.block_id].y0, rects[b.block_id].x0))
    right.sort(key=lambda b: (rects[b.block_id].y0, rects[b.block_id].x0))
    # Most spanning blocks are document/running titles or full-width section objects. Insert them
    # by vertical position and order the surrounding two-column material left-column first.
    if not spanning:
        return left + right
    spans = sorted(spanning, key=lambda b: (rects[b.block_id].y0, rects[b.block_id].x0))
    out: list[DocumentBlock] = []
    remaining_left = left[:]; remaining_right = right[:]
    for sp in spans:
        sr = rects[sp.block_id]
        before_l = [b for b in remaining_left if rects[b.block_id].y1 <= sr.y0 + 3]
        before_r = [b for b in remaining_right if rects[b.block_id].y1 <= sr.y0 + 3]
        out.extend(before_l); out.extend(before_r); out.append(sp)
        remaining_left = [b for b in remaining_left if b not in before_l]
        remaining_right = [b for b in remaining_right if b not in before_r]
    out.extend(remaining_left); out.extend(remaining_right)
    return out


def _canonical_reading_order(blocks: list[DocumentBlock], pdf: pymupdf.Document, meta) -> tuple[list[DocumentBlock], int]:
    """Create prose-friendly reading order for single/two-column scientific pages.

    Paddle order indices are useful hints but are not reliable enough for floating tables/figures
    or recovered native lines. We first remove obvious running headers/footers, split a page into
    horizontal bands using whitespace, then read each two-column band left column top-to-bottom
    followed by right column top-to-bottom. This mirrors common journal reading order and keeps
    recovered fragments in their real column.
    """
    by_page: dict[int, list[DocumentBlock]] = {}
    no_page: list[DocumentBlock] = []
    removed = 0
    for b in blocks:
        pg, _ = _anchor(b)
        if pg >= 10**9 or pg < 1 or pg > len(pdf):
            no_page.append(b); continue
        if _is_marginal_boilerplate(b, pg, pdf[pg - 1], meta):
            removed += 1; continue
        by_page.setdefault(pg, []).append(b)
    ordered: list[DocumentBlock] = []
    seq = 0
    for pg in sorted(by_page):
        page = pdf[pg - 1]
        page_blocks = by_page[pg]
        page_order: list[DocumentBlock] = []
        for band in _vertical_bands(page_blocks, pg):
            page_order.extend(_order_band_column_aware(band, pg, float(page.rect.width)))
        for b in page_order:
            seq += 1
            if 'layout_order' in b.metadata and 'paddle_layout_order_original' not in b.metadata:
                b.metadata['paddle_layout_order_original'] = b.metadata.get('layout_order')
            b.metadata['reading_order'] = seq
            b.metadata['layout_order'] = seq
            ordered.append(b)
    ordered.extend(no_page)
    return ordered, removed


def _recompute_sections(blocks: list[DocumentBlock]) -> list[DocumentBlock]:
    """Reassign section context after canonical reading order.

    This prevents a lower-left RESULTS heading from being applied to text that visually belongs to
    an earlier column and fixes stale GROBID context on the next page. It also splits embedded
    'REFERENCES ...' starts into a real heading plus a reference paragraph.
    """
    out: list[DocumentBlock] = []
    current: list[str] = []
    for b in blocks:
        text = normalize_ws(b.text)
        # Paddle sometimes marks a sentence fragment as paragraph_title. Reject sentence-like
        # pseudo-headings unless they are known scientific section anchors.
        if b.kind == 'heading' and not _is_known_section(text):
            alpha = [c for c in text if c.isalpha()]
            sentence_like = bool(re.search(r'[.!?]$', text)) or (alpha and sum(c.isupper() for c in alpha) / len(alpha) < 0.65)
            if sentence_like:
                b.kind = 'paragraph'
        if b.kind == 'heading' and _is_known_section(text):
            label = _normalize_section_label(text)
            b.text = label
            current = [label]
            b.section_path = current.copy()
            out.append(b); continue
        # If a known heading is duplicated at the start of the following paragraph, remove only the
        # duplicate marker and keep the actual prose.
        if b.kind == 'paragraph' and current:
            marker = current[-1]
            if text.lower().startswith(marker.lower() + ' '):
                text = normalize_ws(text[len(marker):])
                b.text = text
        # REFERENCES is frequently glued to the first citation in one right-column layout block.
        m = re.match(r'^(REFERENCES|СПИСОК ЛИТЕРАТУРЫ|ЛИТЕРАТУРА)\b[\s:.-]*(.*)$', text, flags=re.I)
        if b.kind == 'paragraph' and m and m.group(2).strip():
            label = _normalize_section_label(m.group(1))
            hb = b.model_copy(deep=True)
            hb.block_id = b.block_id + '_heading'
            hb.kind = 'heading'; hb.text = label; hb.section_path = [label]; hb.sentence_ids = []
            out.append(hb)
            b.text = normalize_ws(m.group(2)); current = [label]
        if current:
            b.section_path = current.copy()
        else:
            b.section_path = [_normalize_section_label(x) for x in b.section_path]
        out.append(b)
    return out



def _merge_continuations_across_floats(blocks: list[DocumentBlock], max_lookahead: int = 6) -> tuple[list[DocumentBlock], int]:
    """Repair prose sentences interrupted by floating tables/figures/captions.

    Journal pages often place figures at the top of the next page while the prose sentence continues
    below them. Visual reading order therefore contains an asset between two halves of one sentence.
    We allow a very conservative look-ahead: the left block must be unfinished, the eventual prose
    continuation must start with a lower-case letter in the same section, and every skipped item must
    be a floating asset or a short caption-like paragraph outside that prose section.
    """
    work = [b.model_copy(deep=True) for b in blocks]
    removed: set[int] = set()
    merges = 0
    for i, prev in enumerate(work):
        if i in removed or prev.kind not in {'paragraph', 'abstract', 'list_item'} or _ends_sentence(prev.text):
            continue
        psec = _section_key(prev.section_path)
        for j in range(i + 1, min(len(work), i + 1 + max_lookahead)):
            if j in removed:
                continue
            cand = work[j]
            if cand.kind == 'heading':
                break
            if cand.kind in {'table', 'figure'}:
                continue
            if cand.kind not in {'paragraph', 'abstract', 'list_item'}:
                break
            csec = _section_key(cand.section_path)
            if csec == psec and _starts_lower_text(cand.text):
                between_ok = True
                for k in range(i + 1, j):
                    if k in removed:
                        continue
                    mid = work[k]
                    if mid.kind in {'table', 'figure'}:
                        continue
                    # A short caption/label in another or empty section may float between prose halves.
                    if mid.kind in {'paragraph', 'list_item'} and _section_key(mid.section_path) != psec and len(_tokens(mid.text)) <= 40:
                        continue
                    between_ok = False; break
                if not between_ok:
                    break
                left = prev.text.rstrip(); right = cand.text.lstrip()
                if left.endswith('-') and right and right[0].islower():
                    prev.text = left + right
                else:
                    prev.text = (left + ' ' + right).strip()
                prev.pages = sorted(set(prev.pages + cand.pages))
                prev.coords = prev.coords + [c for c in cand.coords if c not in prev.coords]
                src = list(prev.metadata.get('merged_source_block_ids') or [prev.block_id])
                src.extend(list(cand.metadata.get('merged_source_block_ids') or [cand.block_id]))
                prev.metadata['merged_source_block_ids'] = list(dict.fromkeys(src))
                prev.metadata['floating_asset_sentence_repair'] = True
                removed.add(j); merges += 1
                break
            # A substantive same-section prose block that does not start lower means this is not a
            # safe sentence continuation; do not jump across it.
            if csec == psec and len(_tokens(cand.text)) > 40:
                break
    return [b for idx, b in enumerate(work) if idx not in removed], merges

def _merge_continuation_blocks(blocks: list[DocumentBlock]) -> tuple[list[DocumentBlock], int]:
    """Join layout fragments when a sentence is visibly split across blocks/columns/pages."""
    out: list[DocumentBlock] = []
    merges = 0
    for b in blocks:
        if not out or b.kind not in {'paragraph', 'abstract', 'list_item'} or out[-1].kind not in {'paragraph', 'abstract', 'list_item'}:
            out.append(b); continue
        prev = out[-1]
        same_section = _section_key(prev.section_path) == _section_key(b.section_path)
        if not same_section:
            out.append(b); continue
        # Lower-case starts are the strongest signal for a cross-layout continuation. An explicit
        # trailing hyphen is also safe. We intentionally do not merge merely because a block lacks
        # punctuation: captions, affiliations and bibliography entries often do too.
        continuation = _starts_lower_text(b.text) or normalize_ws(prev.text).endswith('-')
        if not continuation:
            out.append(b); continue
        merged = prev.model_copy(deep=True)
        left = prev.text.rstrip(); right = b.text.lstrip()
        if left.endswith('-') and right and right[0].islower():
            merged.text = left + right
        else:
            merged.text = (left + ' ' + right).strip()
        merged.pages = sorted(set(prev.pages + b.pages))
        merged.coords = prev.coords + [c for c in b.coords if c not in prev.coords]
        src = list(prev.metadata.get('merged_source_block_ids') or [prev.block_id])
        src.extend(list(b.metadata.get('merged_source_block_ids') or [b.block_id]))
        seen=[]
        for x in src:
            if x not in seen: seen.append(x)
        merged.metadata['merged_source_block_ids'] = seen
        merged.metadata['sentence_continuation_merged'] = True
        # Preserve the first block id as stable anchor; provenance carries all merged ids.
        out[-1] = merged; merges += 1
    return out, merges


def _regenerate_sentences(document_id: str, blocks: list[DocumentBlock]) -> list[SentenceUnit]:
    sentences: list[SentenceUnit] = []
    counter = 0
    for b in blocks:
        if b.kind in {'table', 'figure', 'heading'}:
            b.sentence_ids = []
            continue
        made, ids, counter = _make_sentences(document_id, b.block_id, b.text, b.section_path, b.pages, b.coords, counter)
        b.sentence_ids = ids
        sentences.extend(made)
    return sentences

def augment_with_paddle(doc: ParsedDocument, paddle_pages: list[PaddlePage], pdf_path: Path,
                        bad_text_pages: set[int] | None = None) -> ParsedDocument:
    """v4 page-fusion engine.

    Paddle supplies page geometry and table/figure candidates; native PDF words supply born-digital
    prose and table-cell text; OCR remains the fallback for bad text layers; GROBID supplies article
    metadata and scientific section anchors. Every successful Paddle page is rebuilt, not only asset
    pages, preventing cross-page GROBID blocks from losing prose around a replaced page.
    """
    bad_text_pages = set(bad_text_pages or set())
    successful = {p.page: p for p in paddle_pages if not p.error and p.layout_blocks}
    rebuild_pages = set(successful)
    if not rebuild_pages:
        doc.preprocessing.update({
            "merge_policy": "grobid_only_no_successful_paddle_layout_pages",
            "replacement_pages": [], "page_coverage": [], "duplicates_removed": 0,
        })
        return doc

    original_blocks = list(doc.blocks)
    original_sentences = {s.sentence_id: s for s in doc.sentences}
    resolve_section = _section_resolver(original_blocks)
    pdf = pymupdf.open(pdf_path)
    new_blocks: list[DocumentBlock] = []
    new_sentences: list[SentenceUnit] = []
    merge_sent_counter = 0
    downgraded_figures = 0

    # Preserve GROBID material only on pages that were not rebuilt. This avoids partial remnants of
    # giant cross-page blocks. If a sentence has reliable coordinates on a non-rebuilt page, retain it.
    for b in original_blocks:
        if not set(b.pages) & rebuild_pages:
            new_blocks.append(b)
            new_sentences.extend(original_sentences[sid] for sid in b.sentence_ids if sid in original_sentences)
            continue
        if b.kind in {"table", "figure", "heading"}:
            continue
        for sid in b.sentence_ids:
            s = original_sentences.get(sid)
            if not s:
                continue
            outside = sorted(set(s.pages) - rebuild_pages)
            for pg in outside:
                rect = _coord_union(s.coords, pg)
                if rect is None or not (1 <= pg <= len(pdf)):
                    continue
                text = _clip_text(pdf[pg - 1], rect, s.text)
                if not text:
                    continue
                coord = Coord(page=pg, x=rect.x0, y=rect.y0, w=rect.width, h=rect.height)
                bid = f"{b.block_id}_res_p{pg:04d}_{sid.rsplit('_', 1)[-1]}"
                made, ids, merge_sent_counter = _make_sentences(doc.document_id, bid, text, b.section_path, [pg], [coord], merge_sent_counter)
                new_sentences.extend(made)
                new_blocks.append(DocumentBlock(block_id=bid, kind="paragraph", text=text, section_path=b.section_path.copy(),
                                                pages=[pg], coords=[coord], sentence_ids=ids,
                                                metadata={"source": "GROBID residual", "split_from_block": b.block_id, "order_y": rect.y0}))

    # Rebuild every successful page from Paddle geometry + native words.
    carried_section: list[str] = []
    for pg in sorted(rebuild_pages):
        if pg < 1 or pg > len(pdf):
            continue
        pp = successful[pg]
        page = pdf[pg - 1]
        words = _page_words(page)
        assets_by_order = {int(a.metadata.get("layout_order", -1)): a for a in pp.assets}
        page_blocks: list[DocumentBlock] = []
        page_sentences: list[SentenceUnit] = []
        asset_rects: list[pymupdf.Rect] = []
        local_section = resolve_section(pg, 0.0) or carried_section.copy()
        ordered_layout = sorted(pp.layout_blocks, key=lambda x: x.order_index)
        table_marker_numbers: dict[int, str] = {}
        for idx_lb, marker in enumerate(ordered_layout):
            if marker.label not in TEXT_LABELS:
                continue
            mt = normalize_ws(marker.text).lower()
            if mt not in {"таблица", "table"}:
                continue
            for cand in ordered_layout[max(0, idx_lb-1):idx_lb+3]:
                if cand.label != "number" or not normalize_ws(cand.text):
                    continue
                # Require similar vertical position; avoids attaching page numbers.
                if len(marker.bbox_px) >= 4 and len(cand.bbox_px) >= 4:
                    my = (marker.bbox_px[1] + marker.bbox_px[3]) / 2
                    cy = (cand.bbox_px[1] + cand.bbox_px[3]) / 2
                    if abs(my - cy) <= 35:
                        table_marker_numbers[marker.order_index] = normalize_ws(cand.text)
                        break

        for lb in ordered_layout:
            if lb.label in SKIP_LAYOUT_LABELS:
                continue
            conv = _bbox_px_to_pdf(lb.bbox_px, pp, page)
            if conv is None:
                continue
            rect, coord = conv
            base = resolve_section(pg, coord.y)
            if base and not local_section:
                local_section = base

            if lb.label in ASSET_LABELS:
                asset = assets_by_order.get(lb.order_index)
                if not asset:
                    continue
                asset_rects.append(rect)
                if asset.kind == "table":
                    text, table_diag = _table_from_pdf(asset, pp, page, words)
                    if not text:
                        text = f"[Table detected by PP-StructureV3 on page {pg}; see crop image]"
                    page_blocks.append(DocumentBlock(
                        block_id=asset.asset_id, kind="table", text=text, section_path=local_section.copy(), pages=[pg], coords=[coord], sentence_ids=[],
                        metadata={"source": "PP-StructureV3 + native PDF cells", "bbox_px": asset.bbox_px,
                                  "bbox_pdf": [coord.x, coord.y, coord.x + coord.w, coord.y + coord.h],
                                  "content_format": "markdown" if text.startswith("|") else asset.content_format,
                                  "image_paths": asset.image_paths, "layout_order": lb.order_index, "order_y": coord.y,
                                  **asset.metadata, **table_diag},
                    ))
                    continue

                fig = _validate_figure(page, rect, words, asset.text)
                if not fig["accepted"]:
                    downgraded_figures += 1
                    text = fig["native_text"] or _clip_text(page, rect, lb.text, words)
                    if text:
                        bid = f"{doc.document_id}_p{pg:04d}_figure_downgraded_{lb.order_index + 1:03d}"
                        made, ids, merge_sent_counter = _make_sentences(doc.document_id, bid, text, local_section, [pg], [coord], merge_sent_counter)
                        page_sentences.extend(made)
                        page_blocks.append(DocumentBlock(
                            block_id=bid, kind="paragraph", text=text, section_path=local_section.copy(), pages=[pg], coords=[coord], sentence_ids=ids,
                            metadata={"source": "native_pdf_after_false_figure_rejection", "paddle_label": lb.label,
                                      "layout_order": lb.order_index, "order_y": coord.y, "figure_validation": fig},
                        ))
                    continue
                cap = normalize_ws(asset.text) or f"Figure/image detected by PP-StructureV3 on page {pg}"
                page_blocks.append(DocumentBlock(
                    block_id=asset.asset_id, kind="figure", text=cap, section_path=local_section.copy(), pages=[pg], coords=[coord], sentence_ids=[],
                    metadata={"source": "PP-StructureV3", "bbox_px": asset.bbox_px,
                              "bbox_pdf": [coord.x, coord.y, coord.x + coord.w, coord.y + coord.h],
                              "content_format": asset.content_format, "image_paths": asset.image_paths,
                              "layout_order": lb.order_index, "order_y": coord.y, "figure_validation": fig, **asset.metadata},
                ))
                continue

            if lb.label not in TEXT_LABELS:
                continue
            text = _clip_text(page, rect, lb.text, words)
            if lb.order_index in table_marker_numbers and normalize_ws(text).lower() in {"таблица", "table"}:
                text = f"{normalize_ws(text)} {table_marker_numbers[lb.order_index]}"
                # Native clipping of the preceding large text region can swallow this marker.
                # Keep the dedicated caption block and remove only the duplicated trailing marker.
                if page_blocks and page_blocks[-1].kind == "paragraph":
                    prev_text = page_blocks[-1].text.rstrip()
                    if prev_text.lower().endswith(text.lower()):
                        page_blocks[-1].text = prev_text[:-len(text)].rstrip()
                        # Sentence IDs are regenerated only at chunking granularity; mark the trim.
                        page_blocks[-1].metadata["trimmed_trailing_table_marker"] = text
            if not text:
                continue
            is_heading = _looks_like_heading(text, lb.label)
            is_doc_title = lb.label in {"doc_title", "title"} and pg == 1 and coord.y < page.rect.height * 0.45
            if is_heading:
                kind = "heading"
                if is_doc_title:
                    section = []
                else:
                    local_section = _section_after_heading(resolve_section(pg, coord.y) or local_section, text)
                    section = local_section.copy()
            else:
                base = resolve_section(pg, coord.y)
                if base and not local_section:
                    local_section = base
                kind = "paragraph"; section = local_section.copy()
            bid = f"{doc.document_id}_p{pg:04d}_layout_{lb.order_index + 1:03d}"
            made, ids, merge_sent_counter = _make_sentences(doc.document_id, bid, text, section, [pg], [coord], merge_sent_counter)
            page_sentences.extend(made)
            page_blocks.append(DocumentBlock(
                block_id=bid, kind=kind, text=text, section_path=section, pages=[pg], coords=[coord], sentence_ids=ids,
                metadata={"source": "native_pdf_words_in_paddle_layout", "paddle_label": lb.label,
                          "bbox_px": lb.bbox_px, "bbox_pdf": [coord.x, coord.y, coord.x + coord.w, coord.y + coord.h],
                          "layout_order": lb.order_index, "order_y": coord.y},
            ))

        # Recover text blocks Paddle missed. This is a coverage safety net, not the primary parser.
        recovered_b, recovered_s, merge_sent_counter = _native_block_recovery(
            page, pg, page_blocks, asset_rects, resolve_section, merge_sent_counter, doc.document_id
        )
        page_blocks.extend(recovered_b); page_sentences.extend(recovered_s)
        new_blocks.extend(page_blocks); new_sentences.extend(page_sentences)
        if local_section:
            carried_section = local_section.copy()

    # v6: canonical reading order is geometry-driven instead of trusting Paddle order_index.
    # This is critical for two-column journals and for native lines recovered outside Paddle boxes.
    new_blocks, marginal_boilerplate_removed = _canonical_reading_order(new_blocks, pdf, doc.meta)
    new_blocks = _attach_table_captions(new_blocks)
    new_blocks, duplicates_removed = _deduplicate_blocks(new_blocks)
    new_blocks = _recompute_sections(new_blocks)
    floating_asset_sentence_repairs = 0
    # Multiple passes are intentional: one pass may first stitch two adjacent layout fragments;
    # the resulting still-incomplete sentence can then be joined across floating figures/tables.
    for _ in range(4):
        new_blocks, repaired_now = _merge_continuations_across_floats(new_blocks)
        floating_asset_sentence_repairs += repaired_now
        if repaired_now == 0:
            break
    new_blocks, continuation_blocks_merged = _merge_continuation_blocks(new_blocks)
    # Section reassignment / continuation merge changes sentence boundaries, so rebuild sentences
    # from the final canonical blocks rather than keeping stale pre-fusion sentence units.
    new_sentences = _regenerate_sentences(doc.document_id, new_blocks)

    coverage = [_page_coverage(pdf[pg - 1], new_blocks, pg) for pg in range(1, len(pdf) + 1)]
    low_pages = [x["page"] for x in coverage if x["status"] == "low"]
    warning_pages = [x["page"] for x in coverage if x["status"] == "warning"]
    pdf.close()

    doc.blocks = new_blocks
    doc.sentences = new_sentences
    doc.preprocessing.update({
        "merge_policy": "v6_column_aware_page_fusion_sentence_stitching",
        "replacement_pages": sorted(rebuild_pages),
        "page_coverage": coverage,
        "low_coverage_pages": low_pages,
        "warning_coverage_pages": warning_pages,
        "duplicates_removed": duplicates_removed,
        "figures_downgraded_to_text": downgraded_figures,
        "marginal_boilerplate_removed": marginal_boilerplate_removed,
        "continuation_blocks_merged": continuation_blocks_merged,
        "floating_asset_sentence_repairs": floating_asset_sentence_repairs,
        "bad_text_pages": sorted(bad_text_pages),
    })
    return doc

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from lxml import html as lxml_html

from .models import OCRLine, PaddleAsset, PaddleLayoutBlock, PaddlePage


def _plain(v):
    if hasattr(v, "tolist"):
        return v.tolist()
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def _unwrap(raw: Any) -> dict:
    raw = _plain(raw)
    if isinstance(raw, dict) and isinstance(raw.get("res"), dict):
        if "parsing_res_list" not in raw and "overall_ocr_res" not in raw:
            return raw["res"]
    return raw if isinstance(raw, dict) else {}


def _table_html_structure(table_html: str) -> tuple[list[list[str]], bool]:
    if not table_html:
        return [], False
    try:
        node = lxml_html.fromstring(table_html)
        rows: list[list[str]] = []
        has_header = False
        for ri, tr in enumerate(node.xpath(".//tr")):
            ths = tr.xpath("./th")
            cells_nodes = tr.xpath("./th|./td")
            cells = [" ".join(c.text_content().split()).replace("|", "\\|") for c in cells_nodes]
            if cells:
                rows.append(cells)
                if ri == 0 and ths:
                    has_header = True
        return rows, has_header
    except Exception:
        return [], False


def _rows_to_markdown(rows: list[list[str]], has_header: bool = False) -> str:
    if not rows:
        return ""
    width = max(map(len, rows))
    rows = [r + [""] * (width - len(r)) for r in rows]
    if has_header:
        header = rows[0]
        data = rows[1:]
    else:
        header = [f"Column {i+1}" for i in range(width)]
        data = rows
    md = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    md += ["| " + " | ".join(r) + " |" for r in data]
    return "\n".join(md)


def _html_to_markdown(table_html: str) -> str:
    if not table_html:
        return ""
    rows, has_header = _table_html_structure(table_html)
    if rows:
        return _rows_to_markdown(rows, has_header)
    try:
        node = lxml_html.fromstring(table_html)
        return " ".join(node.text_content().split())
    except Exception:
        return " ".join(re.sub(r"<[^>]+>", " ", table_html).split())

def _looks_like_html_table(text: str) -> bool:
    s = (text or "").lower()
    return "<table" in s or ("<tr" in s and "<td" in s)


def _infer_crop_paths(out_dir: Path, page_prefix: str, label: str, ordinal: int) -> list[str]:
    crop_dir = out_dir / "crops"
    if not crop_dir.exists():
        return []
    exact = crop_dir / f"{page_prefix}_{label}_{ordinal:02d}.png"
    if exact.exists():
        return [str(exact)]
    # v2 files may use image/figure/chart labels slightly differently. Accept a conservative wildcard.
    candidates = sorted(crop_dir.glob(f"{page_prefix}_{label}_*.png"))
    return [str(candidates[ordinal - 1])] if len(candidates) >= ordinal else []


def _page_from_raw(raw: dict, page_no: int, out_dir: Path, document_id: str, json_path: Path | None = None,
                   markdown_path: Path | None = None, image_paths: list[str] | None = None,
                   source_image_path: Path | None = None) -> PaddlePage:
    width = int(raw.get("width") or 0) or None
    height = int(raw.get("height") or 0) or None
    page_prefix = f"page_{page_no:04d}"

    ocr = raw.get("overall_ocr_res") or {}
    texts = list(ocr.get("rec_texts") or [])
    scores = list(ocr.get("rec_scores") or [])
    polys = list(ocr.get("rec_polys") or ocr.get("dt_polys") or [])
    lines: list[OCRLine] = []
    for i, t in enumerate(texts):
        if not str(t).strip():
            continue
        score = float(scores[i]) if i < len(scores) else None
        poly = _plain(polys[i]) if i < len(polys) else []
        lines.append(OCRLine(text=str(t), score=score, polygon_px=poly))

    layout_blocks: list[PaddleLayoutBlock] = []
    assets: list[PaddleAsset] = []
    table_results = list(raw.get("table_res_list") or [])
    table_i = 0
    figure_i = 0

    source_img = None
    if source_image_path is not None:
        try:
            from PIL import Image
            source_img = Image.open(source_image_path)
        except Exception:
            source_img = None

    crop_dir = out_dir / "crops"
    crop_dir.mkdir(parents=True, exist_ok=True)

    for order_index, block in enumerate(raw.get("parsing_res_list") or []):
        label = str(block.get("block_label") or "").lower().strip() or "unknown"
        bbox = [float(x) for x in (_plain(block.get("block_bbox")) or [])]
        content = str(block.get("block_content") or "").strip()
        content_format = "text"

        table_meta: dict[str, Any] = {}
        if label == "table":
            fallback_html = ""
            table_result = table_results[table_i] if table_i < len(table_results) else {}
            if table_result:
                fallback_html = str(table_result.get("pred_html") or "")
                rows, has_header = _table_html_structure(fallback_html)
                table_meta = {
                    "cell_box_list": _plain(table_result.get("cell_box_list") or []),
                    "table_row_lengths": [len(r) for r in rows],
                    "table_has_header": has_header,
                    "table_cells_ocr": [c for r in rows for c in r],
                }
            raw_table = content or fallback_html
            if _looks_like_html_table(raw_table):
                content = _html_to_markdown(raw_table)
                content_format = "markdown"
            elif fallback_html:
                content = _html_to_markdown(fallback_html)
                content_format = "markdown"
            else:
                content_format = "text" if content else "image_only"

        layout_id = f"{document_id}_p{page_no:04d}_layout_{order_index + 1:03d}"
        layout_blocks.append(PaddleLayoutBlock(
            layout_id=layout_id,
            page=page_no,
            label=label,
            text=content,
            bbox_px=bbox,
            order_index=order_index,
            content_format=content_format,
            metadata={"source": "PP-StructureV3"},
        ))

        if label not in {"table", "image", "figure", "chart"}:
            continue

        crop_paths: list[str] = []
        if label == "table":
            table_i += 1
            ordinal = table_i
            asset_kind = "table"
        else:
            figure_i += 1
            ordinal = figure_i
            asset_kind = "figure"

        if source_img is not None and len(bbox) >= 4:
            try:
                x0, y0, x1, y1 = [int(round(x)) for x in bbox[:4]]
                x0 = max(0, x0); y0 = max(0, y0)
                x1 = min(source_img.width, x1); y1 = min(source_img.height, y1)
                if x1 > x0 and y1 > y0:
                    cp = crop_dir / f"{page_prefix}_{label}_{ordinal:02d}.png"
                    source_img.crop((x0, y0, x1, y1)).save(cp)
                    crop_paths = [str(cp)]
            except Exception:
                crop_paths = []
        elif json_path is not None:
            crop_paths = _infer_crop_paths(out_dir, page_prefix, label, ordinal)

        if asset_kind == "table":
            asset_text = content
            asset_format = content_format
            assets.append(PaddleAsset(
                asset_id=f"{document_id}_p{page_no:04d}_table_{ordinal:02d}",
                page=page_no,
                kind="table",
                text=asset_text,
                bbox_px=bbox,
                content_format=asset_format,
                image_paths=crop_paths,
                metadata={"source": "PP-StructureV3", "layout_order": order_index,
                          "recognition_status": "parsed" if asset_text else "detected_not_parsed", **table_meta},
            ))
        else:
            caption = content or f"Figure/image detected by PP-StructureV3 on page {page_no}"
            assets.append(PaddleAsset(
                asset_id=f"{document_id}_p{page_no:04d}_figure_{ordinal:02d}",
                page=page_no,
                kind="figure",
                text=caption,
                bbox_px=bbox,
                content_format="text",
                image_paths=crop_paths or list(image_paths or []),
                metadata={"source": "PP-StructureV3", "layout_label": label, "layout_order": order_index,
                          "recognition_status": "caption_or_placeholder"},
            ))

    if source_img is not None:
        source_img.close()

    return PaddlePage(
        page=page_no,
        width_px=width,
        height_px=height,
        ocr_lines=lines,
        layout_blocks=layout_blocks,
        assets=assets,
        json_path=str(json_path) if json_path else None,
        markdown_path=str(markdown_path) if markdown_path else None,
        image_paths=list(image_paths or []),
    )


class PaddleAnalyzer:
    """Lazy PP-StructureV3 adapter.

    The default recognition model supports Cyrillic + English. PaddlePaddle 3.2.0 is pinned in
    the project extra because newer Windows CPU/oneDNN combinations have shown PIR conversion
    failures in PP-StructureV3.
    """

    def __init__(self, recognition_model: str = "cyrillic_PP-OCRv5_mobile_rec", device: str | None = None,
                 use_unwarping: bool = True, use_orientation: bool = True, enable_mkldnn: bool = True):
        try:
            from paddleocr import PPStructureV3
        except ImportError as e:
            raise RuntimeError('PaddleOCR is not installed. Run: pip install -e ".[paddle]"') from e

        kwargs = dict(
            text_recognition_model_name=recognition_model,
            use_doc_orientation_classify=use_orientation,
            use_doc_unwarping=use_unwarping,
            use_textline_orientation=True,
            use_table_recognition=True,
            format_block_content=True,
            use_formula_recognition=False,
            use_chart_recognition=False,
            enable_mkldnn=enable_mkldnn,
        )
        if device:
            kwargs["device"] = device
        self.pipeline = PPStructureV3(**kwargs)
        self.recognition_model = recognition_model
        self.enable_mkldnn = enable_mkldnn

    def analyze_image(self, image_path: Path, page_no: int, out_dir: Path, document_id: str) -> PaddlePage:
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            results = list(self.pipeline.predict(str(image_path)))
            if not results:
                return PaddlePage(page=page_no, error="PP-StructureV3 returned no result")
            res = results[0]
            raw = _unwrap(getattr(res, "json", {}))
            page_prefix = f"page_{page_no:04d}"
            json_path = out_dir / f"{page_prefix}.json"
            json_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

            markdown_path = None
            image_paths: list[str] = []
            md = getattr(res, "markdown", None)
            if isinstance(md, dict):
                md_text = md.get("markdown_texts") or ""
                markdown_path = out_dir / f"{page_prefix}.md"
                markdown_path.write_text(md_text, encoding="utf-8")
                imgs = md.get("markdown_images") or {}
                img_dir = out_dir / "images"
                img_dir.mkdir(exist_ok=True)
                for k, img in imgs.items():
                    safe = Path(str(k)).name or f"img_{len(image_paths) + 1}.png"
                    dest = img_dir / f"{page_prefix}_{safe}"
                    try:
                        img.save(dest)
                        image_paths.append(str(dest))
                    except Exception:
                        pass

            return _page_from_raw(raw, page_no, out_dir, document_id, json_path=json_path,
                                  markdown_path=markdown_path, image_paths=image_paths,
                                  source_image_path=image_path)
        except Exception as e:
            return PaddlePage(page=page_no, error=f"{type(e).__name__}: {e}")


def load_saved_paddle_page(json_path: Path, document_id: str) -> PaddlePage:
    """Rehydrate a PaddlePage from a v2/v3 saved PP-StructureV3 JSON without rerunning OCR."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    m = re.search(r"page_(\d+)", json_path.stem)
    if not m:
        raise ValueError(f"Cannot infer page number from {json_path.name}")
    page_no = int(m.group(1))
    out_dir = json_path.parent
    md = out_dir / f"page_{page_no:04d}.md"
    image_dir = out_dir / "images"
    image_paths = [str(p) for p in sorted(image_dir.glob(f"page_{page_no:04d}_*"))] if image_dir.exists() else []
    return _page_from_raw(raw, page_no, out_dir, document_id, json_path=json_path,
                          markdown_path=md if md.exists() else None, image_paths=image_paths)

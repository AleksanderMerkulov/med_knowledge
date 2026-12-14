from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from lxml import etree

from .models import ArticleMeta, Coord, DocumentBlock, ParsedDocument, SentenceUnit
from .utils import normalize_ws

NS = {"tei": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _text(el) -> str:
    if el is None:
        return ""
    return normalize_ws(" ".join(el.itertext()))


def _coords(el) -> list[Coord]:
    raw = el.get("coords") if el is not None else None
    if not raw:
        return []
    out = []
    for box in raw.split(";"):
        parts = box.split(",")
        if len(parts) != 5:
            continue
        try:
            out.append(Coord(page=int(float(parts[0])), x=float(parts[1]), y=float(parts[2]), w=float(parts[3]), h=float(parts[4])))
        except ValueError:
            pass
    return out


def _pages(coords: list[Coord]) -> list[int]:
    return sorted({c.page for c in coords})


def _fallback_sentences(text: str) -> list[str]:
    # Fallback только если GROBID не создал <s>. Основной путь — segmentSentences=1.
    return [normalize_ws(x) for x in re.split(r"(?<=[.!?])\s+(?=[A-ZА-Я0-9])", text) if normalize_ws(x)]


def _table_to_markdown(fig) -> tuple[str, dict]:
    caption = _text(fig.find("tei:head", NS)) or _text(fig.find("tei:figDesc", NS))
    table = fig.find("tei:table", NS)
    rows = []
    if table is not None:
        for row in table.findall(".//tei:row", NS):
            cells = [_text(c).replace("|", "\\|") for c in row.findall("tei:cell", NS)]
            if cells:
                rows.append(cells)
    if not rows:
        body = _text(table) if table is not None else _text(fig)
        return normalize_ws((caption + "\n" + body).strip()), {"caption": caption, "table_rows": 0}
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header = rows[0]
    md = []
    if caption:
        md.append(caption)
    md.append("| " + " | ".join(header) + " |")
    md.append("| " + " | ".join(["---"] * width) + " |")
    for r in rows[1:]:
        md.append("| " + " | ".join(r) + " |")
    return "\n".join(md), {"caption": caption, "table_rows": len(rows)}


def parse_tei(tei_xml: str, document_id: str, source_filename: str) -> ParsedDocument:
    root = etree.fromstring(tei_xml.encode("utf-8"))
    title = _text(root.find(".//tei:teiHeader//tei:titleStmt/tei:title", NS)) or None
    authors = []
    for pers in root.findall(".//tei:teiHeader//tei:sourceDesc//tei:author/tei:persName", NS):
        name = _text(pers)
        if name and name not in authors:
            authors.append(name)
    if not authors:
        for pers in root.findall(".//tei:teiHeader//tei:titleStmt//tei:author", NS):
            name = _text(pers)
            if name and name not in authors:
                authors.append(name)
    doi = None
    for idno in root.findall(".//tei:teiHeader//tei:idno", NS):
        if (idno.get("type") or "").lower() == "doi":
            doi = _text(idno) or None
            if doi: break
    lang = root.get("{http://www.w3.org/XML/1998/namespace}lang")
    text_el = root.find("tei:text", NS)
    if text_el is not None and text_el.get("{http://www.w3.org/XML/1998/namespace}lang"):
        lang = text_el.get("{http://www.w3.org/XML/1998/namespace}lang")

    blocks: list[DocumentBlock] = []
    sentences: list[SentenceUnit] = []
    counters = Counter()

    def next_id(prefix: str) -> str:
        counters[prefix] += 1
        return f"{document_id}_{prefix}_{counters[prefix]:04d}"

    def add_text_block(kind: str, el, section_path: list[str]):
        text = _text(el)
        if not text:
            return
        bid = next_id("blk")
        coords = _coords(el)
        sentence_ids = []
        sent_els = el.findall(".//tei:s", NS)
        sent_texts = []
        if sent_els:
            for s_el in sent_els:
                stext = _text(s_el)
                if not stext: continue
                sid = next_id("sent")
                sc = _coords(s_el)
                # Если у предложения нет своих coords, наследуем paragraph coords.
                if not sc: sc = coords
                sentences.append(SentenceUnit(sentence_id=sid, text=stext, section_path=section_path.copy(), pages=_pages(sc), coords=sc, source_block_id=bid))
                sentence_ids.append(sid); sent_texts.append(stext)
        else:
            for stext in _fallback_sentences(text):
                sid = next_id("sent")
                sentences.append(SentenceUnit(sentence_id=sid, text=stext, section_path=section_path.copy(), pages=_pages(coords), coords=coords, source_block_id=bid))
                sentence_ids.append(sid); sent_texts.append(stext)
        blocks.append(DocumentBlock(block_id=bid, kind=kind, text=text, section_path=section_path.copy(), pages=_pages(coords), coords=coords, sentence_ids=sentence_ids))

    # Abstract сохраняем отдельно, но он также доступен semantic chunker как предложения.
    abstract = root.find(".//tei:teiHeader//tei:profileDesc/tei:abstract", NS)
    if abstract is not None and _text(abstract):
        # В abstract часто несколько <p>; сохраняем каждый, чтобы структура не терялась.
        ps = abstract.findall(".//tei:p", NS)
        if ps:
            for p in ps: add_text_block("abstract", p, ["Abstract"])
        else:
            add_text_block("abstract", abstract, ["Abstract"])

    body = root.find(".//tei:text/tei:body", NS)

    def walk(parent, path: list[str]):
        # path для div обновляется его direct head.
        local_path = path.copy()
        head = parent.find("tei:head", NS)
        if head is not None and _text(head):
            htxt = _text(head)
            local_path = path + [htxt]
            hc = _coords(head)
            blocks.append(DocumentBlock(block_id=next_id("blk"), kind="heading", text=htxt, section_path=local_path.copy(), pages=_pages(hc), coords=hc))
        for child in parent:
            tag = etree.QName(child).localname
            if tag == "head":
                continue
            if tag == "div":
                walk(child, local_path)
            elif tag == "p":
                add_text_block("paragraph", child, local_path)
            elif tag == "list":
                for item in child.findall("tei:item", NS):
                    add_text_block("list_item", item, local_path)
            elif tag == "figure":
                typ = (child.get("type") or "").lower()
                coords = _coords(child)
                if typ == "table" or child.find("tei:table", NS) is not None:
                    txt, md = _table_to_markdown(child)
                    if txt:
                        blocks.append(DocumentBlock(block_id=next_id("blk"), kind="table", text=txt, section_path=local_path.copy(), pages=_pages(coords), coords=coords, metadata=md))
                else:
                    cap = _text(child.find("tei:head", NS)) or _text(child.find("tei:figDesc", NS)) or _text(child)
                    if cap:
                        blocks.append(DocumentBlock(block_id=next_id("blk"), kind="figure", text=cap, section_path=local_path.copy(), pages=_pages(coords), coords=coords))
            # Формулы/notes не делаем chunks по умолчанию: их можно добавить позже как отдельный policy.

    if body is not None:
        walk(body, [])

    return ParsedDocument(
        document_id=document_id,
        source_filename=source_filename,
        meta=ArticleMeta(title=title, authors=authors, doi=doi, language=lang),
        blocks=blocks,
        sentences=sentences,
    )

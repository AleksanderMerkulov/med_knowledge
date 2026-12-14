from __future__ import annotations

import re
from collections import Counter
from math import log, sqrt
from typing import Iterable

from .models import DocumentBlock

REFERENCE_MARKERS = {
    "references", "reference", "bibliography", "literature", "список литературы",
    "литература", "библиография", "источники",
}

_FRONT_PATTERNS = [
    r"\be-?mail\b", r"\bcorrespondence\b", r"\breceived\b", r"\baccepted\b",
    r"\bcopyright\b", r"©", r"\buniversity\b", r"\bhospital\b", r"\bdepartment\b",
    r"\bj\s+bone\s+joint\s+surg\b", r"\bdoi\b", r"\bkeywords?\s*:",
    r"\bудк\b", r"\bуниверситет\b", r"\bкафедр", r"\bключевые слова\s*:",
]

_CAPTION_PATTERNS = [
    r"^fig(?:ure)?\.?\s*\d", r"^рис\.?\s*\d", r"^diagram\b", r"^radiographs?\b",
    r"^the\s+.+?\bshowing\b", r"^image\b", r"^схема\b",
]

_TRANSITION_PATTERNS = [
    r"^however\b", r"^in contrast\b", r"^by contrast\b", r"^therefore\b",
    r"^operative treatment\b", r"^conservative treatment\b", r"^diagnos(?:is|tic)\b",
    r"^complications?\b", r"^rehabilitation\b", r"^prevention\b", r"^results?\b",
    r"^discussion\b", r"^currently\b", r"^at present\b",
    r"^однако\b", r"^в настоящее время\b", r"^при этом\b", r"^оперативное лечение\b",
    r"^консервативное лечение\b", r"^рентгенологическая диагностика\b", r"^диагностик",
    r"^осложнен", r"^реабилитац", r"^профилактик", r"^показанием\b",
    r"^общепризнанным методом\b",
]

_STOPWORDS = {
    # English
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "as",
    "is", "are", "was", "were", "be", "been", "that", "this", "these", "those", "from",
    "at", "it", "its", "into", "than", "after", "before", "but", "can", "may", "had", "has",
    # Russian
    "и", "в", "во", "на", "с", "со", "к", "ко", "по", "из", "у", "о", "об", "от", "до",
    "для", "при", "что", "как", "а", "но", "или", "это", "его", "ее", "их", "были", "был",
    "была", "является", "являются", "может", "могут", "после", "также", "так",
}


def normalize_section(path: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    out = []
    for x in path or []:
        s = re.sub(r"^#+\s*", "", (x or "").strip()).lower()
        s = re.sub(r"\s+", " ", s)
        if s:
            out.append(s)
    return tuple(out)


def is_reference_section(path: list[str] | tuple[str, ...] | None) -> bool:
    for s in normalize_section(path):
        if s in REFERENCE_MARKERS:
            return True
        if "список литературы" in s or "reference" in s or "bibliograph" in s:
            return True
    return False


def looks_front_matter(block: DocumentBlock, token_count: int) -> bool:
    if block.kind != "paragraph" or not block.pages or min(block.pages) != 1:
        return False
    if block.section_path and is_reference_section(block.section_path):
        return False
    text = " ".join((block.text or "").split())
    if not text or token_count > 90:
        return False
    low = text.lower()
    if any(re.search(p, low, flags=re.I) for p in _FRONT_PATTERNS):
        return True
    # Author-like lines: several initials / surnames, commas, little prose.
    initials = len(re.findall(r"\b[A-ZА-ЯЁ][A-Za-zА-Яа-яЁё-]+\s+[A-ZА-ЯЁ]\.?(?:\s*[A-ZА-ЯЁ]\.)?", text))
    short_initials = len(re.findall(r"\b[A-ZА-ЯЁ]\.[A-ZА-ЯЁ]?\.?", text))
    if token_count <= 60 and (initials >= 2 or short_initials >= 3 or text.count(",") >= 4):
        return True
    return False


def looks_figure_caption(block: DocumentBlock, token_count: int) -> bool:
    if block.kind not in ("paragraph", "list_item") or token_count > 110:
        return False
    text = " ".join((block.text or "").split())
    if not text:
        return False
    low = text.lower()
    if any(re.search(p, low, flags=re.I) for p in _CAPTION_PATTERNS):
        return True
    # Captions often mention one or more figure labels even if the sentence begins normally.
    return bool(re.search(r"\b(?:fig(?:ure)?\.?|рис\.?)\s*\d", low, flags=re.I)) and token_count <= 80


def build_figure_caption_map(blocks: list[DocumentBlock], estimate_tokens) -> tuple[dict[str, DocumentBlock], set[str]]:
    captions: dict[str, DocumentBlock] = {}
    consumed: set[str] = set()
    for i, b in enumerate(blocks):
        if not looks_figure_caption(b, estimate_tokens(b.text)):
            continue
        # Attach to the nearest preceding figure on the same page, allowing a short run of figures/headings.
        for j in range(i - 1, max(-1, i - 5), -1):
            prev = blocks[j]
            if prev.kind == "figure" and set(prev.pages) & set(b.pages):
                captions[prev.block_id] = b
                consumed.add(b.block_id)
                break
            if prev.kind not in ("figure", "heading"):
                break
    return captions, consumed


def starts_topic_transition(text: str) -> bool:
    t = " ".join((text or "").split()).strip().lower()
    return any(re.search(p, t, flags=re.I) for p in _TRANSITION_PATTERNS)


def lexical_tfidf_adjacent_similarities(texts: list[str]) -> list[float]:
    """Dependency-free fallback semantic signal.

    It is intentionally only a fallback for Hybrid when SentenceTransformer is unavailable.
    The method builds TF-IDF vectors over the paragraph units of one structural segment and
    returns adjacent cosine similarities.
    """
    if len(texts) < 2:
        return []
    docs: list[Counter[str]] = []
    df: Counter[str] = Counter()
    for text in texts:
        toks = [
            t.lower() for t in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", text or "")
            if len(t) > 2 and t.lower() not in _STOPWORDS
        ]
        c = Counter(toks)
        docs.append(c)
        for term in c:
            df[term] += 1
    n = len(docs)
    vecs: list[dict[str, float]] = []
    norms: list[float] = []
    for c in docs:
        v = {}
        for term, tf in c.items():
            idf = log((n + 1) / (df[term] + 1)) + 1.0
            v[term] = (1.0 + log(tf)) * idf
        norm = sqrt(sum(x * x for x in v.values())) or 1.0
        vecs.append(v); norms.append(norm)
    sims = []
    for i in range(n - 1):
        a, b = vecs[i], vecs[i + 1]
        if len(a) > len(b):
            a, b = b, a
        dot = sum(w * b.get(t, 0.0) for t, w in a.items())
        sims.append(float(dot / (norms[i] * norms[i + 1])))
    return sims

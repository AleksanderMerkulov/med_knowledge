"""Preserve uncovered text pages as explicit editable chunks."""

from .knowledge import digest, norm
import re


def supplement_pages(chunks, pages, max_tokens=3200):
    chunks = list(chunks)

    def append(page, txt, kind):
        # Split fallback text only on existing whitespace, preserving source wording.
        words = txt.split()
        buf = []
        size = 0
        for word in words:
            n = len(word.encode()) + 1
            if buf and size + n > max_tokens * 4:
                add(page, " ".join(buf), kind)
                buf = []
                size = 0
            buf.append(word)
            size += n
        if buf:
            add(page, " ".join(buf), kind)

    def add(page, txt, kind):
        chunks.append(
            dict(
                chunk_id="page_" + digest([page, txt]),
                chunk_type=kind,
                chunk=txt,
                pages=[page],
                section_path=["Список литературы"] if kind == "references" else [],
                metadata={"page_fallback": True},
                char_count=len(txt),
                token_count_estimate=(len(txt.encode()) + 3) // 4,
                source_block_ids=[],
                source_sentence_ids=[],
            )
        )

    covered = {p for c in chunks for p in c.get("pages", [])}
    in_refs = False
    for p in pages:
        txt = p.get("normalized_text") or p.get("native_text") or ""
        if not txt.strip():
            continue
        # Supplement bibliography on mixed reference/appendix pages when chunker retained only part.
        heading = re.search(
            r"(?im)^\s*(?:список литературы|references|bibliography)\s*$", txt
        )
        if heading:
            in_refs = True
        region = txt[heading.end() :] if heading else txt
        end = re.search(r"(?im)^\s*(?:приложение\s+[АAБBВVГG]|appendix\b)", region)
        if in_refs:
            region = region[: end.start()] if end else region
            # Existing chunks may wrap lines; exact normalized matching avoids duplicate supplemental regions.
            existing = " ".join(
                norm(c["chunk"]) for c in chunks if p["page"] in c.get("pages", [])
            )
            lines = [
                line.strip()
                for line in region.splitlines()
                if len(norm(line)) > 18 and norm(line) not in existing
            ]
            if p["page"] in covered and lines and len(" ".join(lines)) > 80:
                append(p["page"], region, "references")
            if end:
                in_refs = False
        if p["page"] not in covered:
            append(p["page"], txt, "references" if in_refs and not end else "text")
    return sorted(chunks, key=lambda c: min(c.get("pages") or [10**9]))

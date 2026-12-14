# Hybrid v7 architecture

## Preprocessing

Paddle/PP-StructureV3 supplies visual layout, table and figure regions. PyMuPDF supplies native text and coordinates. GROBID supplies scientific metadata, sections and sentence units. Page Fusion resolves reading order, reconstructs tables and validates figures. This produces `structured.json`.

## Chunking hierarchy

1. **Hard structural boundaries**: section change, table, figure, references, conservative front matter.
2. **Structural units**: paragraphs/list items; layout blocks that are too dense are split only at source sentence boundaries.
3. **Soft semantic boundaries**: adjacent paragraph-unit similarity using SentenceTransformer (or TF-IDF fallback) plus topic-transition cues.
4. **Size objective**: target ~400, min 180, max 650. A soft cap discourages very long evidence chunks when a safe earlier boundary exists.
5. **Sentence integrity**: no character/token split inside a source sentence. One pathological long sentence may exceed max.
6. **Postprocess**: conservative noise removal and sentence-continuation repair; never crosses table/figure boundaries.

This keeps author structure dominant while improving topical coherence within large sections.

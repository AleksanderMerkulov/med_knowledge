from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class Coord(BaseModel):
    page: int
    x: float
    y: float
    w: float
    h: float


class SentenceUnit(BaseModel):
    sentence_id: str
    text: str
    section_path: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    coords: list[Coord] = Field(default_factory=list)
    source_block_id: str | None = None


class DocumentBlock(BaseModel):
    block_id: str
    kind: Literal["abstract", "heading", "paragraph", "list_item", "table", "figure"]
    text: str
    section_path: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    coords: list[Coord] = Field(default_factory=list)
    sentence_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ArticleMeta(BaseModel):
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    doi: str | None = None
    language: str | None = None


class ParsedDocument(BaseModel):
    document_id: str
    source_filename: str
    meta: ArticleMeta
    blocks: list[DocumentBlock]
    sentences: list[SentenceUnit]
    parser: str = "GROBID"
    parser_output: str = "TEI XML"
    preprocessing: dict[str, Any] = Field(default_factory=dict)


class Chunk(BaseModel):
    chunk_id: str
    document_id: str
    strategy: str
    chunk_type: Literal["text", "table", "figure", "references", "front_matter"]
    chunk: str
    context_before: str = ""
    context_after: str = ""
    section_path: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    source_block_ids: list[str] = Field(default_factory=list)
    source_sentence_ids: list[str] = Field(default_factory=list)
    token_count_estimate: int
    char_count: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class PageQuality(BaseModel):
    page: int
    native_chars: int
    alnum_ratio: float
    replacement_ratio: float
    good_text_layer: bool
    reason: str


class OCRLine(BaseModel):
    text: str
    score: float | None = None
    polygon_px: list[list[float]] = Field(default_factory=list)


class PaddleLayoutBlock(BaseModel):
    layout_id: str
    page: int
    label: str
    text: str = ""
    bbox_px: list[float] = Field(default_factory=list)
    order_index: int = 0
    content_format: str = "text"
    metadata: dict[str, Any] = Field(default_factory=dict)


class PaddleAsset(BaseModel):
    asset_id: str
    page: int
    kind: Literal["table", "figure"]
    text: str = ""
    bbox_px: list[float] = Field(default_factory=list)
    content_format: str = "text"
    image_paths: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PaddlePage(BaseModel):
    page: int
    width_px: int | None = None
    height_px: int | None = None
    ocr_lines: list[OCRLine] = Field(default_factory=list)
    layout_blocks: list[PaddleLayoutBlock] = Field(default_factory=list)
    assets: list[PaddleAsset] = Field(default_factory=list)
    json_path: str | None = None
    markdown_path: str | None = None
    image_paths: list[str] = Field(default_factory=list)
    error: str | None = None

"""Turn page extraction into retrieval chunks. Each chunk keeps its source block + bbox, and carries a
contextual header (document / page / table title / units) that is embedded and searched with the text."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

MAX_CHARS = 1100
MIN_CHARS = 25
TABLE_ROWS_PER_CHUNK = 28


@dataclass
class ChunkSpec:
    kind: str  # text | table | figure
    text: str  # raw content (what the LLM sees / citation evidence)
    context: str  # header prepended for embedding + full-text
    block_ref: int  # index into the page's block list the chunk belongs to
    bbox: list[float]
    seq: int

    @property
    def embed_text(self) -> str:
        return f"{self.context}\n{self.text}" if self.context else self.text

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.embed_text.encode("utf-8")).hexdigest()


def split_text(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return [text]
    sentences = re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9(\"'])", text)
    parts: list[str] = []
    cur = ""
    for s in sentences:
        while len(s) > max_chars:  # unbreakable run: hard split on spaces
            cut = s.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(s[:cut].strip())
            s = s[cut:].strip()
        if len(cur) + len(s) + 1 > max_chars and cur:
            parts.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        parts.append(cur)
    return parts


def doc_context(doc_name: str, page_no: int) -> str:
    return f"[{doc_name} | page {page_no}]"


def page_heading(blocks: list[dict]) -> str | None:
    """Best-effort section heading: first short, title-like text block on the page."""
    for b in blocks[:6]:
        t = b["text"].strip()
        if 6 <= len(t) <= 90 and not t.endswith(".") and (t.isupper() or t.istitle() or t[:1].isupper()):
            if sum(ch.isdigit() for ch in t) < len(t) * 0.3:
                return t
    return None


def table_chunks(grid: list[list[str]], header_rows: int, title: str | None, unit: str | None, ctx: str) -> list[str]:
    from app.extraction.layout import table_markdown

    if not grid:
        return []
    body = grid[header_rows:]
    head = grid[:header_rows]
    chunks = []
    for i in range(0, max(1, len(body)), TABLE_ROWS_PER_CHUNK):
        part = head + body[i : i + TABLE_ROWS_PER_CHUNK]
        md = table_markdown(part, header_rows)
        label = " | ".join(x for x in [title, f"units: {unit}" if unit else None] if x)
        chunks.append((label + "\n" if label else "") + md)
    return chunks

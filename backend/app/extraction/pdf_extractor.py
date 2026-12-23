"""Per-page extraction: text blocks, tables, figures, scanned-page detection. Coordinates are
PDF points in the *displayed* page orientation (origin top-left), matching PDF.js after rotation."""
from __future__ import annotations

import io
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

import pymupdf

from app.core.config import get_settings
from app.extraction import ocr as ocr_mod
from app.extraction.layout import DetectedTable, Span, bbox_overlap_ratio, detect_tables, table_markdown

logger = logging.getLogger(__name__)
_ODD_SPACES = re.compile(r"[\u00a0\u2000-\u200b\u202f\u205f\u3000]")


def _clean(t: str) -> str:
    return _ODD_SPACES.sub(" ", t).replace("\ufffd", "")


@dataclass
class BlockX:
    type: str  # text | ocr_text
    bbox: list[float]
    text: str
    confidence: float | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class TableX:
    bbox: list[float]
    title: str | None
    unit_hint: str | None
    header_rows: int
    grid: list[list[str]]
    cell_bboxes: list[list[list[float] | None]]
    markdown: str
    confidence: float | None
    warnings: list[str]
    source: str


@dataclass
class FigureX:
    bbox: list[float]
    kind: str  # image | chart
    caption: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class PageX:
    page_no: int
    width: float
    height: float
    rotation: int
    is_scanned: bool
    native_chars: int
    blocks: list[BlockX]
    tables: list[TableX]
    figures: list[FigureX]
    warnings: list[str]
    ocr_confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _disp(page: pymupdf.Page, rect) -> list[float]:
    r = pymupdf.Rect(rect)
    if page.rotation:
        r = r * page.rotation_matrix
        r.normalize()
    return [round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)]


def _native_spans(page: pymupdf.Page) -> list[Span]:
    """Word-level boxes (exact glyph extents, no padding whitespace)."""
    spans: list[Span] = []
    for w in page.get_text("words"):
        t = _clean(w[4]).strip()
        if not t:
            continue
        x0, y0, x1, y1 = _disp(page, w[:4])
        if len(t) > 1 and t[-1] in "$€£¥" and t[:-1].replace(",", "").replace(".", "").isdigit():
            cut = x0 + (x1 - x0) * (len(t) - 1) / len(t)
            spans.append(Span(t[:-1], x0, y0, cut, y1))
            spans.append(Span(t[-1], cut, y0, x1, y1))
        else:
            spans.append(Span(t, x0, y0, x1, y1))
    return spans


def _native_blocks(page: pymupdf.Page) -> list[BlockX]:
    out: list[BlockX] = []
    for b in page.get_text("blocks"):
        x0, y0, x1, y1, text, _no, btype = b[:7]
        if btype != 0:
            continue
        text = " ".join(_clean(text).split())
        if not text:
            continue
        out.append(BlockX("text", _disp(page, (x0, y0, x1, y1)), text))
    return out


def _convert_tables(dts: list[DetectedTable], source_note: str | None = None) -> list[TableX]:
    out = []
    for t in dts:
        w = list(t.warnings)
        if source_note:
            w.append(source_note)
        out.append(
            TableX(
                bbox=[round(v, 2) for v in t.bbox], title=t.title, unit_hint=t.unit_hint, header_rows=t.header_rows,
                grid=t.grid, cell_bboxes=[[None if b is None else [round(v, 2) for v in b] for b in r] for r in t.cell_bboxes],
                markdown=table_markdown(t.grid, t.header_rows), confidence=t.confidence, warnings=w, source=t.source,
            )
        )
    return out


def _ruled_tables(page: pymupdf.Page, existing: list[list[float]]) -> list[TableX]:
    """Ruled (line-bordered) tables that the numeric detector did not cover, e.g. text matrices."""
    out: list[TableX] = []
    try:
        found = page.find_tables(strategy="lines").tables
    except Exception as e:  # pragma: no cover - PyMuPDF internal failures
        logger.warning("find_tables failed: %s", e)
        return out
    for t in found:
        # find_tables already reports boxes in displayed (rotated) orientation, so no _disp here
        bbox = [round(float(v), 2) for v in t.bbox]
        if any(bbox_overlap_ratio(bbox, e) > 0.4 for e in existing):
            continue
        rows = t.extract()
        rows = [[_clean(c or "").replace("\n", " ").strip() for c in r] for r in rows]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2 or max(len(r) for r in rows) < 2:
            continue
        ncols = max(len(r) for r in rows)
        rows = [r + [""] * (ncols - len(r)) for r in rows]
        keep = [i for i in range(ncols) if any(r[i] for r in rows)]
        rows = [[r[i] for i in keep] for r in rows]
        cell_bb: list[list[list[float] | None]] = [[None] * len(keep) for _ in rows]
        out.append(
            TableX(bbox=bbox, title=None, unit_hint=None, header_rows=1, grid=rows, cell_bboxes=cell_bb,
                   markdown=table_markdown(rows, 1), confidence=None,
                   warnings=["ruled table: cell coordinates unavailable, citing table region"], source="lines")
        )
    return out


def _figures(page: pymupdf.Page, table_boxes: list[list[float]], is_scanned: bool, blocks: list[BlockX]) -> list[FigureX]:
    figs: list[FigureX] = []
    pw, ph = page.rect.width, page.rect.height
    if not is_scanned:
        try:
            infos = page.get_image_info()
        except Exception:
            infos = []
        for info in infos:
            b = _disp(page, info["bbox"])
            w, h = b[2] - b[0], b[3] - b[1]
            if w < 60 or h < 40 or (w * h) > 0.85 * pw * ph:
                continue
            if any(bbox_overlap_ratio(b, t) > 0.5 for t in table_boxes):
                continue
            figs.append(FigureX(b, "image"))
        try:
            clusters = page.cluster_drawings()
        except Exception:
            clusters = []
        for r in clusters:
            b = _disp(page, r)
            w, h = b[2] - b[0], b[3] - b[1]
            if w < 120 or h < 80 or w * h < 15000 or w > 0.97 * pw and h > 0.9 * ph:
                continue
            if any(bbox_overlap_ratio(b, t) > 0.3 for t in table_boxes) or any(bbox_overlap_ratio(b, f.bbox) > 0.5 for f in figs):
                continue
            try:
                n_items = len(page.get_drawings_in(r)) if hasattr(page, "get_drawings_in") else len(
                    [d for d in page.get_drawings() if pymupdf.Rect(d["rect"]).intersects(r)]
                )
            except Exception:
                n_items = 0
            if n_items < 12:
                continue
            figs.append(FigureX(b, "chart"))
    # captions: nearest text block below/above starting with Figure/Chart/Graph
    for f in figs:
        for blk in blocks:
            low = blk.text[:12].lower()
            if low.startswith(("figure", "chart", "graph", "exhibit")) and abs(blk.bbox[1] - f.bbox[3]) < 40:
                f.caption = blk.text[:300]
                break
    return figs


def extract_page(doc: pymupdf.Document, page_index: int, tesseract_ok: bool | None = None) -> tuple[PageX, dict[int, bytes]]:
    """Returns the extraction and figure crops {figure_index: png_bytes}."""
    s = get_settings()
    page = doc[page_index]
    r = page.rect
    warnings: list[str] = []
    native_text = page.get_text("text") or ""
    native_chars = len("".join(native_text.split()))
    n_images = len(page.get_images())
    is_scanned = native_chars < s.scanned_text_threshold and (n_images > 0 or native_chars == 0)
    px = PageX(page_index + 1, round(r.width, 2), round(r.height, 2), page.rotation, is_scanned, native_chars, [], [], [], warnings)

    if is_scanned:
        words, mean_conf, ocr_warn = ocr_mod.ocr_words(page, s.ocr_dpi)
        warnings.extend(ocr_warn)
        px.ocr_confidence = mean_conf
        spans = [Span(w.text, w.x0, w.y0, w.x1, w.y1, w.conf) for w in words]
        dts = detect_tables(spans, r.width, r.height) if spans else []
        tables = _convert_tables(dts, "extracted from OCR: values may contain recognition errors")
        px.tables = tables
        tb = [t.bbox for t in tables]
        for blk in ocr_mod.paragraph_blocks(words):
            if any(bbox_overlap_ratio(blk.bbox, t) > 0.5 for t in tb):
                continue
            if blk.confidence is not None and blk.confidence < s.ocr_min_confidence:
                blk.warnings.append(f"low OCR confidence ({blk.confidence:.0f})")
            px.blocks.append(blk)
        if s.vision_ocr_assist and s.gemini_api_key:
            # Tesseract gives word boxes (precise highlights) but garbles faint scans, handwriting and table layouts.
            # A vision transcript of the same page is added alongside it, best effort: if the model is unavailable the
            # page keeps its Tesseract text and says so.
            try:
                vt = ocr_mod.vision_transcript(page, s.ocr_dpi)
            except Exception as e:  # noqa: BLE001 - quota or outage must not fail the page
                warnings.append(f"vision transcript unavailable ({type(e).__name__}); Tesseract text only")
            else:
                if vt:
                    px.blocks.append(BlockX("ocr_text", [0.0, 0.0, round(r.width, 2), round(r.height, 2)], vt, 80.0,
                                            ["vision transcript of the whole page: citations to it highlight the full page"]))
        if not px.blocks and not px.tables:
            warnings.append("scanned page: no text recognised (blank or unreadable)")
        elif mean_conf is not None and mean_conf < s.ocr_min_confidence:
            warnings.append(f"low average OCR confidence ({mean_conf:.0f}); text may be unreliable")
        return px, {}

    spans = _native_spans(page)
    dts = detect_tables(spans, r.width, r.height)
    tables = _convert_tables(dts)
    tb = [t.bbox for t in tables]
    tables += _ruled_tables(page, tb)
    px.tables = tables
    tb = [t.bbox for t in tables]
    for blk in _native_blocks(page):
        if any(bbox_overlap_ratio(blk.bbox, t) > 0.6 for t in tb):
            continue
        px.blocks.append(blk)
    px.figures = _figures(page, tb, False, px.blocks)
    crops: dict[int, bytes] = {}
    for i, f in enumerate(px.figures):
        try:
            clip = pymupdf.Rect(f.bbox)
            if page.rotation:
                clip = clip * page.derotation_matrix
            pm = page.get_pixmap(clip=clip, dpi=130)
            crops[i] = pm.tobytes("png")
        except Exception as e:
            f.warnings.append(f"figure crop failed: {e}")
    if native_chars < 200 and not px.tables and not px.figures:
        warnings.append("page has very little text")
    return px, crops

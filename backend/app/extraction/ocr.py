"""OCR with Tesseract. Falls back to Gemini vision (text only, no word boxes) if Tesseract is absent."""
from __future__ import annotations

import io
import logging
import shutil
from dataclasses import dataclass

import pymupdf

logger = logging.getLogger(__name__)


@dataclass
class OcrWord:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float
    block: int
    par: int
    line: int


_WIN_PATHS = [r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]


def tesseract_available() -> bool:
    if shutil.which("tesseract"):
        return True
    import os

    for p in _WIN_PATHS:
        if os.path.exists(p):
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = p
            return True
    return False


def render_page(page: pymupdf.Page, dpi: int) -> bytes:
    pm = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    return pm.tobytes("png")


def ocr_words(page: pymupdf.Page, dpi: int) -> tuple[list[OcrWord], float | None, list[str]]:
    warnings: list[str] = []
    if not tesseract_available():
        warnings.append("tesseract not installed; used vision-model OCR (no word coordinates)")
        return _vision_fallback(page, dpi, warnings)
    import pytesseract
    from PIL import Image

    img = Image.open(io.BytesIO(render_page(page, dpi)))
    scale = 72.0 / dpi
    data = pytesseract.image_to_data(img, lang="eng", config="--psm 3", output_type=pytesseract.Output.DICT)
    words: list[OcrWord] = []
    for i, txt in enumerate(data["text"]):
        t = (txt or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not t or conf < 0:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append(OcrWord(t, x * scale, y * scale, (x + w) * scale, (y + h) * scale, conf,
                             data["block_num"][i], data["par_num"][i], data["line_num"][i]))
    mean = sum(w.conf for w in words) / len(words) if words else None
    return words, mean, warnings


def _vision_fallback(page: pymupdf.Page, dpi: int, warnings: list[str]):
    """Text-only OCR via the vision model. It has no word coordinates, so the whole page is one region:
    citations to this page highlight the full page instead of an invented sub-region."""
    from app.providers.gemini import get_gateway

    text = get_gateway().ocr_image(render_page(page, dpi)).strip()
    r = page.rect
    words: list[OcrWord] = []
    if text:
        words.append(OcrWord(" ".join(text.split()), 0.0, 0.0, r.width, r.height, 70.0, 1, 1, 1))
        warnings.append("region coordinates unavailable (vision OCR): citations for this page highlight the whole page")
    return words, 70.0 if words else None, warnings


def vision_transcript(page: pymupdf.Page, dpi: int) -> str:
    """Whole-page transcript from the vision model (tables as Markdown). No coordinates."""
    from app.providers.gemini import get_gateway

    return get_gateway().ocr_image(render_page(page, dpi), tables_as_markdown=True).strip()


def paragraph_blocks(words: list[OcrWord]):
    from app.extraction.pdf_extractor import BlockX

    groups: dict[tuple[int, int], list[OcrWord]] = {}
    for w in words:
        groups.setdefault((w.block, w.par), []).append(w)
    blocks = []
    for ws in groups.values():
        lines: dict[int, list[OcrWord]] = {}
        for w in ws:
            lines.setdefault(w.line, []).append(w)
        text = " ".join(" ".join(x.text for x in sorted(l, key=lambda z: z.x0)) for _, l in sorted(lines.items()))
        if len(text.strip()) < 2:
            continue
        bbox = [round(min(w.x0 for w in ws), 2), round(min(w.y0 for w in ws), 2),
                round(max(w.x1 for w in ws), 2), round(max(w.y1 for w in ws), 2)]
        conf = sum(w.conf for w in ws) / len(ws)
        blocks.append(BlockX("ocr_text", bbox, text, conf))
    blocks.sort(key=lambda b: (round(b.bbox[1] / 8), b.bbox[0]))
    return blocks

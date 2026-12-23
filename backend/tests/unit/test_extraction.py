import pymupdf
import pytest

from app.extraction.layout import Span, detect_tables
from app.extraction.pdf_extractor import extract_page

ROWS = [("Net sales", "391,035", "383,285"), ("Cost of sales", "210,352", "214,137"), ("Gross margin", "180,683", "169,148"),
        ("Operating income", "123,216", "114,301")]


def _spans(with_header=True):
    out = []
    y = 100.0
    if with_header:
        out += [Span("In millions", 40, 70, 100, 80), Span("2024", 380, 90, 410, 100), Span("2023", 460, 90, 490, 100)]
        y = 115.0
    for label, a, b in ROWS:
        out += [Span(label, 40, y, 40 + 6 * len(label), y + 10), Span(a, 380, y, 410, y + 10), Span(b, 460, y, 490, y + 10)]
        y += 14
    return out


def test_detects_table_header_unit_and_cells():
    tables = detect_tables(_spans(), 612, 792)
    assert len(tables) == 1
    t = tables[0]
    assert t.header_rows == 1 and t.unit_hint == "In millions"
    assert t.grid[0][1:] == ["2024", "2023"]
    body = {r[0]: r[1:] for r in t.grid[1:]}
    assert body["Gross margin"] == ["180,683", "169,148"]


def test_prose_is_not_a_table():
    spans = [Span("This is a paragraph of text that goes on", 40, 100 + 14 * i, 560, 110 + 14 * i) for i in range(8)]
    assert detect_tables(spans, 612, 792) == []


def test_bare_page_number_not_a_table_row():
    spans = [Span("49", 300, 750, 312, 760)]
    assert detect_tables(spans, 612, 792) == []


def _pdf(rotation=0):
    """A page whose text reads upright when displayed, whatever /Rotate is (like a real landscape scan)."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    if rotation:
        page.set_rotation(rotation)

    def put(x, y, text):  # (x, y) are in *displayed* coordinates
        pt = pymupdf.Point(x, y) * page.derotation_matrix
        page.insert_text(pt, text, fontsize=10 if y > 120 else 11, rotate=rotation)

    put(72, 100, "Quarterly report body text that is long enough to count as native text content.")
    y = 140
    for label, a, b in [("Revenue", "1,000", "900"), ("Costs", "400", "380"), ("Profit", "600", "520"), ("Tax", "100", "90")]:
        put(72, y, label)
        put(380, y, a)
        put(470, y, b)
        y += 16
    return doc


def test_native_extraction_finds_table_and_prose():
    px, _ = extract_page(_pdf(), 0)
    assert not px.is_scanned and len(px.tables) == 1
    assert any("Quarterly report" in b.text for b in px.blocks)
    assert {r[0] for r in px.tables[0].grid} >= {"Revenue", "Profit"}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_bbox_is_in_displayed_orientation(rotation):
    """Citation boxes must match what PDF.js draws: displayed page size, origin top-left."""
    doc = _pdf(rotation)
    px, _ = extract_page(doc, 0)
    page = doc[0]
    assert (px.width, px.height) == (page.rect.width, page.rect.height)
    for t in px.tables:
        x0, y0, x1, y1 = t.bbox
        assert 0 <= x0 < x1 <= px.width + 1 and 0 <= y0 < y1 <= px.height + 1
    # same displayed layout for every rotation, so the displayed table box must be (about) the unrotated one
    base_px, _ = extract_page(_pdf(0), 0)
    assert len(px.tables) == 1
    want, got = base_px.tables[0].bbox, px.tables[0].bbox
    assert all(abs(a - b) < 3 for a, b in zip(want, got)), (rotation, want, got)


def test_scanned_page_is_detected_and_ocr_flagged():
    from app.extraction import ocr

    src = pymupdf.open()
    p = src.new_page(width=400, height=300)
    p.insert_text((40, 80), "Invoice total 1,234.50", fontsize=18)
    pix = p.get_pixmap(dpi=150)
    doc = pymupdf.open()
    pg = doc.new_page(width=400, height=300)
    pg.insert_image(pg.rect, stream=pix.tobytes("png"))
    if not ocr.tesseract_available():
        pytest.skip("tesseract not installed")
    px, _ = extract_page(doc, 0)
    assert px.is_scanned and px.native_chars == 0
    assert "1,234.50" in " ".join(b.text for b in px.blocks) + " ".join(" ".join(" ".join(r) for r in t.grid) for t in px.tables)
    assert px.ocr_confidence is not None

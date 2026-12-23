"""Span-based table reconstruction. Works for native PDF text spans and OCR words alike."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.transformation.numbers import is_year, parse_cell, scale_from_text

_UNIT_RE = re.compile(r"[^()]*\bin\s+(?:thousands|millions|billions|thousand|million|billion)\b[^()]*", re.I)


def _unit_phrase(txt: str) -> str:
    m = _UNIT_RE.search(txt)
    phrase = (m.group(0) if m else txt).strip(" ()")
    return re.sub(r"\s+(?:19|20)\d{2}\b.*$", "", phrase).strip()


@dataclass
class Span:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float | None = None  # OCR word confidence

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def bbox(self) -> list[float]:
        return [self.x0, self.y0, self.x1, self.y1]


@dataclass
class DetectedTable:
    bbox: list[float]
    title: str | None
    unit_hint: str | None
    header_rows: int
    grid: list[list[str]]  # includes header rows first
    cell_bboxes: list[list[list[float] | None]]
    confidence: float | None = None
    warnings: list[str] = field(default_factory=list)
    source: str = "spans"
    used_span_ids: set[int] = field(default_factory=set)


ROW_TOL = 3.0
MERGE_GAP = 5.5
COL_TOL = 14.0
MAX_ROW_GAP = 34.0


def _is_symbol(t: str) -> bool:
    return t in {"$", "€", "£", "¥"}


def _is_suffix(t: str) -> bool:
    return t in {")", "%", "%)", ")%"}


def _cluster_rows(spans: list[Span]) -> list[list[Span]]:
    spans = sorted(spans, key=lambda s: (s.yc, s.x0))
    rows: list[list[Span]] = []
    ys: list[float] = []
    for s in spans:
        if rows and abs(s.yc - ys[-1]) <= ROW_TOL:
            rows[-1].append(s)
            ys[-1] = sum(x.yc for x in rows[-1]) / len(rows[-1])
        else:
            rows.append([s])
            ys.append(s.yc)
    return [sorted(r, key=lambda s: s.x0) for r in rows]


def _merge_row(row: list[Span]) -> list[Span]:
    """Join words of one cell; glue currency symbols / closing parens to their numbers."""
    out: list[Span] = []
    for s in row:
        if out:
            p = out[-1]
            gap = s.x0 - p.x1
            glue = (_is_symbol(p.text) and gap < 90 and parse_cell(s.text).numeric is not None) or (_is_suffix(s.text) and gap < 6)
            if parse_cell(p.text).numeric is not None and parse_cell(s.text).numeric is not None and gap > 0.5:
                out.append(Span(s.text, s.x0, s.y0, s.x1, s.y1, s.conf))
                continue
            if _is_symbol(s.text) and not _is_symbol(p.text):
                out.append(Span(s.text, s.x0, s.y0, s.x1, s.y1, s.conf))
                continue
            if glue or gap < MERGE_GAP:
                sep = "" if (glue or gap < 0.8) else " "
                out[-1] = Span(
                    p.text + sep + s.text, p.x0, min(p.y0, s.y0), s.x1, max(p.y1, s.y1),
                    None if p.conf is None or s.conf is None else min(p.conf, s.conf),
                )
                continue
        out.append(Span(s.text, s.x0, s.y0, s.x1, s.y1, s.conf))
    return out


def _numeric(s: Span) -> bool:
    p = parse_cell(s.text)
    return p.numeric is not None and not (is_year(s.text) and len(s.text.strip()) == 4)


def _row_kind(cells: list[Span], page_w: float) -> str:
    if not cells:
        return "blank"
    nums = [c for c in cells if _numeric(c)]
    if nums and (len(cells) >= 2 or len(nums[0].text.strip()) > 0):
        # a row that is only a single bare number is a page number / list marker, not data
        if len(cells) == 1 and nums[0].x0 < 90:
            return "other"
        return "num"
    if len(cells) == 1:
        c = cells[0]
        if (c.x1 - c.x0) > 0.55 * page_w:
            return "prose"
        return "label"
    if all(is_year(c.text) or len(c.text) <= 40 for c in cells):
        return "hdr"
    return "other"


def detect_tables(spans: list[Span], page_w: float, page_h: float, min_rows: int = 3) -> list[DetectedTable]:
    rows = [_merge_row(r) for r in _cluster_rows(spans)]
    kinds = [_row_kind(r, page_w) for r in rows]
    for idx, (r, kd) in enumerate(zip(rows, kinds)):
        if kd == "num" and len(r) == 1:
            prev_ok = idx > 0 and kinds[idx - 1] in ("num", "blank") and rows[idx - 1] and (r[0].y0 - max(c.y1 for c in rows[idx - 1])) <= 12
            if not prev_ok:
                kinds[idx] = "other"
    tables: list[DetectedTable] = []
    i, n = 0, len(rows)
    while i < n:
        if kinds[i] != "num":
            i += 1
            continue
        start = i
        last_num = i
        j = i + 1
        while j < n:
            gap = rows[j][0].y0 - max(c.y1 for c in rows[j - 1])
            if gap > MAX_ROW_GAP:
                break
            if kinds[j] == "prose" and j + 1 < n and kinds[j + 1] == "num" and \
                    rows[j + 1][0].y0 - max(c.y1 for c in rows[j]) <= 6 and (rows[j][0].x0 < 120):
                kinds[j] = "label"  # wrapped row label
            if kinds[j] == "num":
                last_num = j
            elif kinds[j] in ("label", "blank", "hdr", "other") and j - last_num <= 2:
                pass
            else:
                break
            j += 1
        end = last_num
        num_rows = [k for k in range(start, end + 1) if kinds[k] == "num"]
        if len(num_rows) >= min_rows:
            t = _build_table(rows, kinds, start, end, page_w, page_h)
            if t:
                tables.append(t)
        i = end + 1
    return tables


def _cluster_columns(num_cells: list[Span]) -> list[tuple[float, float]]:
    """Cluster numeric cells by right edge -> list of (x_left_min, x_right_mean)."""
    cells = sorted(num_cells, key=lambda c: c.x1)
    clusters: list[list[Span]] = []
    for c in cells:
        if clusters and c.x1 - clusters[-1][-1].x1 <= COL_TOL:
            clusters[-1].append(c)
        else:
            clusters.append([c])
    return [(min(c.x0 for c in cl), sum(c.x1 for c in cl) / len(cl)) for cl in clusters]


def _build_table(rows, kinds, start, end, page_w, page_h) -> DetectedTable | None:
    data_idx = list(range(start, end + 1))
    num_cells = [c for k in data_idx if kinds[k] == "num" for c in rows[k] if _numeric(c)]
    cols = _cluster_columns(num_cells)
    # drop columns supported by a single cell when the table has many rows (stray numbers)
    support = [sum(1 for c in num_cells if abs(c.x1 - cx) <= COL_TOL) for _, cx in cols]
    keep = [i for i, s in enumerate(support) if s >= 2 or len(data_idx) <= 4]
    cols = [cols[i] for i in keep]
    if not cols:
        return None
    n_num_rows = sum(1 for k in data_idx if kinds[k] == "num")
    if len(cols) < 2 and n_num_rows < 5:
        return None
    first_col_left = min(x0 for x0, _ in cols)

    # leading section labels (e.g. "Net sales:") belong to the body, not the header
    k = start - 1
    while k >= 0 and kinds[k] in ("label", "blank") and (
        not rows[k] or (rows[k][-1].x1 < cols[0][0] - 10 and rows[start][0].y0 - max(c.y1 for c in rows[k]) <= 22)
    ):
        start = k
        k -= 1

    # header rows above the table
    hdr_rows: list[int] = []
    while k >= 0 and len(hdr_rows) < 5:
        r = rows[k]
        if not r:
            k -= 1
            continue
        nxt = hdr_rows[0] if hdr_rows else start
        gap = rows[nxt][0].y0 - max(c.y1 for c in r) if rows[nxt] else 0
        if gap > 26:
            break
        short = all(len(c.text) <= 45 for c in r)
        over_cols = any(cols[0][0] - 25 <= c.xc <= cols[-1][1] + 25 for c in r)
        wide = any((c.x1 - c.x0) > 0.5 * page_w for c in r)
        if short and over_cols and not wide and kinds[k] in ("hdr", "label", "other"):
            hdr_rows.append(k)
            k -= 1
        else:
            break
    hdr_rows.sort()

    # unit hint & title from lines above the table + header
    scan_from = hdr_rows[0] if hdr_rows else start
    context_lines: list[str] = []
    title = None
    unit_hint = None
    for q in range(max(0, scan_from - 4), end + 1):
        if q in hdr_rows or kinds[q] in ("label", "prose", "other", "hdr"):
            txt = " ".join(c.text for c in rows[q])
            if scale_from_text(txt)[0] and unit_hint is None:
                unit_hint = _unit_phrase(txt)
    for q in range(scan_from - 1, max(-1, scan_from - 5), -1):
        r = rows[q]
        if not r or q in hdr_rows:
            continue
        txt = " ".join(c.text for c in r).strip()
        if kinds[q] in ("label", "prose") and len(txt) > 6 and not scale_from_text(txt)[0]:
            title = txt
            break
    if unit_hint is None:
        for q in range(end + 1, min(len(rows), end + 3)):
            txt = " ".join(c.text for c in rows[q])
            if scale_from_text(txt)[0]:
                unit_hint = _unit_phrase(txt)
                break

    ncols = len(cols) + 1
    grid: list[list[str]] = []
    bbs: list[list[list[float] | None]] = []

    def col_of_numeric(c: Span) -> int:
        return min(range(len(cols)), key=lambda i: abs(cols[i][1] - c.x1))

    def col_of_header(c: Span) -> list[int]:
        covered = [i for i, (x0, x1) in enumerate(cols) if c.x0 - 3 <= (x0 + x1) / 2 <= c.x1 + 3]
        if len(covered) >= 1 and (c.x1 - c.x0) > 1.25 * max(1.0, cols[0][1] - cols[0][0] + 20):
            return covered
        return [min(range(len(cols)), key=lambda i: abs((cols[i][0] + cols[i][1]) / 2 - c.xc))]

    # header grid: one grid row per physical header line
    for hr in hdr_rows:
        cells_text = [""] * ncols
        cells_bb: list[list[float] | None] = [None] * ncols
        spanning = len(rows[hr]) == 1 and len(cols) > 2 and not re.search(r"\b(?:19|20)\d{2}\b", rows[hr][0].text) \
            and rows[hr][0].x0 > first_col_left - 40 and not scale_from_text(rows[hr][0].text)[0]
        for c in rows[hr]:
            if spanning:
                idx = list(range(1, ncols))
            elif c.x1 < first_col_left - 4 and c.xc < first_col_left - 4:
                idx = [0]
            else:
                idx = [i + 1 for i in col_of_header(c)]
            for i in idx:
                cells_text[i] = (cells_text[i] + " " + c.text).strip()
                cells_bb[i] = c.bbox
        grid.append(cells_text)
        bbs.append(cells_bb)

    conf_vals: list[float] = []
    for k in range(start, end + 1):
        if kinds[k] in ("blank",):
            continue
        cells_text = [""] * ncols
        cells_bb = [None] * ncols
        label_parts: list[Span] = []
        for c in rows[k]:
            if _numeric(c) and c.x1 >= first_col_left - 6:
                i = col_of_numeric(c) + 1
                cells_text[i] = (cells_text[i] + " " + c.text).strip()
                cells_bb[i] = c.bbox
                if c.conf is not None:
                    conf_vals.append(c.conf)
            elif c.x0 < first_col_left - 2 or kinds[k] == "label":
                label_parts.append(c)
            else:
                # text inside the numeric area of a data row (e.g. "N/M" or a note) -> nearest column
                i = col_of_numeric(c) + 1
                cells_text[i] = (cells_text[i] + " " + c.text).strip()
                cells_bb[i] = c.bbox
        if label_parts:
            cells_text[0] = " ".join(p.text for p in label_parts)
            cells_bb[0] = [
                min(p.x0 for p in label_parts), min(p.y0 for p in label_parts),
                max(p.x1 for p in label_parts), max(p.y1 for p in label_parts),
            ]
        if not any(cells_text):
            continue
        grid.append(cells_text)
        bbs.append(cells_bb)

    all_bb = [b for row in bbs for b in row if b]
    if not all_bb:
        return None
    bbox = [min(b[0] for b in all_bb), min(b[1] for b in all_bb), max(b[2] for b in all_bb), max(b[3] for b in all_bb)]
    warnings: list[str] = []
    if not hdr_rows:
        warnings.append("no column header rows detected")
    t = DetectedTable(
        bbox=bbox, title=title, unit_hint=unit_hint, header_rows=len(hdr_rows), grid=grid, cell_bboxes=bbs,
        confidence=(sum(conf_vals) / len(conf_vals)) if conf_vals else None, warnings=warnings,
    )
    return t


def bbox_overlap_ratio(a: list[float], b: list[float]) -> float:
    """Intersection area / area of a."""
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    area = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    return ((ix1 - ix0) * (iy1 - iy0)) / area


def table_markdown(t_grid: list[list[str]], header_rows: int) -> str:
    if not t_grid:
        return ""
    ncols = max(len(r) for r in t_grid)
    def fmt(r):
        r = list(r) + [""] * (ncols - len(r))
        return "| " + " | ".join(x.replace("|", "/") for x in r) + " |"
    lines = []
    hdr = t_grid[:header_rows] if header_rows else []
    if hdr:
        merged = [" ".join(filter(None, (h[i] if i < len(h) else "" for h in hdr))) for i in range(ncols)]
        lines.append(fmt(merged))
    else:
        lines.append(fmt([""] * ncols))
    lines.append("| " + " | ".join(["---"] * ncols) + " |")
    for r in t_grid[header_rows:]:
        lines.append(fmt(r))
    return "\n".join(lines)

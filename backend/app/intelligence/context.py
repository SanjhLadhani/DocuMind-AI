"""Turn retrieved candidates into LLM evidence with short citable IDs (b# text passages, x# table cells)."""
from __future__ import annotations

from app.database.db import get_conn, query
from app.retrieval.search import Candidate
from app.transformation.numbers import scale_from_text

MAX_TABLES = 6
MAX_TABLE_ROWS = 80
MAX_CHARS = 64000
ROWS_PER_CHUNK = 28


def build_evidence(cands: list[Candidate]) -> tuple[str, dict[str, dict]]:
    aliases: dict[str, dict] = {}
    parts: list[str] = []
    used = 0

    table_cands = [c for c in cands if c.kind == "table"]
    seen_blocks: list[str] = []
    for c in table_cands:
        if c.block_id not in seen_blocks:
            seen_blocks.append(c.block_id)
    seen_blocks = seen_blocks[:MAX_TABLES]
    part_index: dict[str, int] = {}
    if seen_blocks:
        with get_conn() as conn:
            for bid in seen_blocks:
                ids = [str(r["id"]) for r in query(conn, "SELECT id FROM chunks WHERE block_id=%s ORDER BY seq", (bid,))]
                for c in table_cands:
                    if c.block_id == bid and c.chunk_id in ids:
                        part_index.setdefault(bid, ids.index(c.chunk_id))

    xn = 0
    for ti, bid in enumerate(seen_blocks, 1):
        with get_conn() as conn:
            t = query(
                conn,
                """SELECT t.id, t.title, t.unit_hint, t.header_rows, t.warnings, b.bbox, p.page_no, p.version_id, v.document_id, d.original_filename
                   FROM tables_extracted t JOIN blocks b ON b.id=t.block_id JOIN pages p ON p.id=b.page_id
                   JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=v.document_id WHERE t.block_id=%s""",
                (bid,),
            )
            if not t:
                continue
            t = t[0]
            cells = query(
                conn,
                """SELECT id, row_idx, col_idx, header_text, raw_value, numeric_value, unit, currency, bbox, row_label, is_header
                   FROM table_cells WHERE table_id=%s ORDER BY row_idx, col_idx""",
                (t["id"],),
            )
        _, mult = scale_from_text(t["unit_hint"])
        with get_conn() as conn:
            above = query(
                conn,
                """SELECT b2.raw_content FROM blocks b2 WHERE b2.page_id=(SELECT page_id FROM blocks WHERE id=%s)
                   AND b2.block_type IN ('text','ocr_text') AND (b2.bbox->>3)::float <= %s + 4
                   ORDER BY (b2.bbox->>3)::float DESC LIMIT 1""",
                (bid, float(t["bbox"][1])),
            )
        heading_above = (above[0]["raw_content"][:160] if above else None)
        is_ocr_table = any("OCR" in w for w in (t["warnings"] or []))
        body_rows = sorted({c["row_idx"] for c in cells if not c["is_header"]})
        if len(body_rows) > MAX_TABLE_ROWS:
            idx = part_index.get(bid, 0)
            keep = set(body_rows[idx * ROWS_PER_CHUNK : (idx + 1) * ROWS_PER_CHUNK])
        else:
            keep = set(body_rows)
        col_headers: dict[int, str] = {}
        for c in cells:
            if c["is_header"] and c["raw_value"]:
                col_headers[c["col_idx"]] = (col_headers.get(c["col_idx"], "") + " " + c["raw_value"]).strip()
        for c in cells:
            if not c["is_header"] and c["header_text"] and c["col_idx"] not in col_headers:
                col_headers[c["col_idx"]] = c["header_text"]
        ncols = max((c["col_idx"] for c in cells), default=0)
        head = f"[T{ti}] {t['original_filename']} | page {t['page_no']} | table: {t['title'] or 'untitled'}"
        if heading_above and heading_above != t["title"]:
            head += f" | text just above the table: \"{heading_above}\""
        if t["unit_hint"]:
            head += f" | units: {t['unit_hint']}"
        note = []
        if any("OCR" in w for w in (t["warnings"] or [])):
            note.append("values come from OCR and may contain recognition errors")
        if any("inherited" in w or "continuation" in w for w in (t["warnings"] or [])):
            note.append("table continues across pages; headers may be inherited")
        lines = [head + (f" ({'; '.join(note)})" if note else "")]
        lines.append("Columns: " + " | ".join(f"C{ci} = {col_headers.get(ci, '?')}" for ci in range(1, ncols + 1)))
        by_row: dict[int, list[dict]] = {}
        for c in cells:
            if c["row_idx"] in keep and not c["is_header"]:
                by_row.setdefault(c["row_idx"], []).append(c)
        for ri in sorted(by_row):
            row = by_row[ri]
            label = next((c["raw_value"] for c in row if c["col_idx"] == 0), "") or ""
            segs = [label]
            for c in row:
                if c["col_idx"] == 0:
                    continue
                xn += 1
                a = f"x{xn}"
                aliases[a] = {
                    "type": "cell", "cell_id": str(c["id"]), "block_id": bid, "table_id": str(t["id"]), "document_id": str(t["document_id"]),
                    "version_id": str(t["version_id"]), "doc_name": t["original_filename"], "page_no": t["page_no"], "bbox": c["bbox"],
                    "table_bbox": t["bbox"], "tlabel": f"T{ti}", "row_label": label, "col_header": col_headers.get(c["col_idx"], ""), "raw": c["raw_value"],
                    "numeric": c["numeric_value"], "scale_mult": mult, "currency": c["currency"], "unit": c["unit"] if c["unit"] == "%" else None,
                    "unit_hint": t["unit_hint"], "title": t["title"] or heading_above, "ocr": is_ocr_table,
                }
                aliases[a]["text"] = f"{label} | {aliases[a]['col_header']}: {c['raw_value']}"
                segs.append(f"C{c['col_idx']}: {c['raw_value']} [{a}]")
            lines.append(" | ".join(segs))
        block = "\n".join(lines)
        if used + len(block) > MAX_CHARS:
            break
        parts.append(block)
        used += len(block)

    ocr_blocks: dict[str, float | None] = {}
    ids = [c.block_id for c in cands if c.kind != "table"]
    if ids:
        with get_conn() as conn:
            for r in query(conn, "SELECT id, confidence FROM blocks WHERE id = ANY(%s::uuid[]) AND block_type='ocr_text'", (ids,)):
                ocr_blocks[str(r["id"])] = float(r["confidence"]) if r["confidence"] is not None else None
    bn = 0
    for c in cands:
        if c.kind == "table":
            continue
        bn += 1
        a = f"b{bn}"
        txt = c.text[:1400]
        tag = "figure description" if c.kind == "figure" else "text" + (", adjacent passage" if c.role == "neighbor" else "")
        block = f"[{a}] {c.doc_name} | page {c.page_no} ({tag}): {txt}"
        if used + len(block) > MAX_CHARS:
            break
        aliases[a] = {
            "type": "chunk", "chunk_id": c.chunk_id, "block_id": c.block_id, "document_id": c.document_id, "version_id": c.version_id,
            "doc_name": c.doc_name, "page_no": c.page_no, "bbox": c.bbox, "text": c.text, "kind": c.kind,
            "ocr": c.block_id in ocr_blocks, "ocr_confidence": ocr_blocks.get(c.block_id),
        }
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts), aliases

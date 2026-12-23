import uuid

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import require_auth
from app.database.db import get_conn, one

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_auth)])


@router.get("/citations/{citation_id}")
def get_citation(citation_id: uuid.UUID):
    with get_conn() as conn:
        c = one(
            conn,
            """SELECT ci.id, ci.page_no, ci.bbox, ci.evidence_text, ci.source_checksum, ci.block_id, ci.table_cell_id, ci.claim_id,
                      v.document_id, d.original_filename AS document_name, ci.document_version_id AS version_id,
                      p.width AS page_width, p.height AS page_height, p.rotation,
                      b.block_type, tc.row_label, tc.header_text, tc.raw_value, te.title AS table_title, te.unit_hint
               FROM citations ci
               JOIN document_versions v ON v.id=ci.document_version_id
               JOIN documents d ON d.id=v.document_id
               LEFT JOIN pages p ON p.version_id=ci.document_version_id AND p.page_no=ci.page_no
               LEFT JOIN blocks b ON b.id=ci.block_id
               LEFT JOIN table_cells tc ON tc.id=ci.table_cell_id
               LEFT JOIN tables_extracted te ON te.id=tc.table_id
               WHERE ci.id=%s AND d.deleted_at IS NULL""",
            (citation_id,),
        )
    if not c:
        raise HTTPException(404, "citation not found")
    c["coordinate_system"] = "pdf_points_top_left_origin_displayed_orientation"
    c["source_kind"] = "table_cell" if c["table_cell_id"] else (c["block_type"] or "block")
    return c

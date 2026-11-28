"""审计查询与执行回执联查。"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect, rows_to_list
from receipts import (
    proposal_executed_without_receipt,
    queue_executed_without_receipt,
    receipt_digest_mismatches,
)

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("")
def list_audit(limit: int = 100, user=Depends(current_user)):
    limit = max(1, min(limit, 500))
    with connect() as conn:
        return rows_to_list(
            conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        )


@router.get("/execution-integrity")
def execution_integrity(user=Depends(current_user)):
    """执行回执联查：三态不同源一律列为违规，供报表与回执页核对。"""
    with connect() as conn:
        violations = []
        for row in proposal_executed_without_receipt(conn):
            violations.append(
                {
                    "kind": "proposal_executed_without_receipt",
                    "ref": row["code"],
                    "proposal_id": row["id"],
                    "detail": "提案状态 executed 但无正式回执",
                }
            )
        for row in queue_executed_without_receipt(conn):
            violations.append(
                {
                    "kind": "timelock_executed_without_receipt",
                    "ref": row["code"],
                    "queue_id": row["id"],
                    "detail": "时锁状态 executed 但无正式回执",
                }
            )
        for row in receipt_digest_mismatches(conn):
            violations.append(
                {
                    "kind": "receipt_digest_mismatch",
                    "ref": row["code"],
                    "receipt_id": row["id"],
                    "detail": "正式回执摘要无法按链/时锁/提案/调用数据复算",
                }
            )
    return {"ok": not violations, "violations": violations}

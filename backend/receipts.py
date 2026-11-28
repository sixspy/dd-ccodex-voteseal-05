"""执行回执：正式口径与联查。

本模块只回答一件事——一笔执行是否「同源三态」：
正式回执存在 + 时锁 executed + 提案 executed，三者缺一即不算核销。
"""
from __future__ import annotations

import hashlib

RECEIPT_DIGEST_PREFIX = "voteseal-receipt-v1"

# 正式回执（口径唯一，报表/审计/总览均引用此处）
OFFICIAL_RECEIPT_FOR_PROPOSAL = (
    "SELECT * FROM execution_receipts r "
    "WHERE r.proposal_id=? AND r.status='official'"
)

PROPOSAL_EXECUTED_WITHOUT_RECEIPT = (
    "SELECT p.id, p.code FROM proposals p "
    "WHERE p.status='executed' AND NOT EXISTS ("
    "  SELECT 1 FROM execution_receipts r "
    "  WHERE r.proposal_id=p.id AND r.status='official'"
    ") ORDER BY p.id"
)

QUEUE_EXECUTED_WITHOUT_RECEIPT = (
    "SELECT q.id, q.code FROM timelock_queue q "
    "WHERE q.status='executed' AND NOT EXISTS ("
    "  SELECT 1 FROM execution_receipts r "
    "  WHERE r.queue_id=q.id AND r.status='official'"
    ") ORDER BY q.id"
)

COUNT_PROPOSALS_EXECUTED_VERIFIED = (
    "SELECT COUNT(*) c FROM proposals p WHERE p.status='executed' AND EXISTS ("
    "  SELECT 1 FROM execution_receipts r "
    "  WHERE r.proposal_id=p.id AND r.status='official'"
    ")"
)

COUNT_QUEUES_EXECUTED_VERIFIED = (
    "SELECT COUNT(*) c FROM timelock_queue q WHERE q.status='executed' AND EXISTS ("
    "  SELECT 1 FROM execution_receipts r "
    "  WHERE r.queue_id=q.id AND r.status='official'"
    ")"
)


def canonical_digest(chain_id: int, queue_code: str, proposal_code: str, calldata: str) -> str:
    """回执摘要：由链、时锁、提案、调用数据确定性复算，供链上摘要对账。"""
    raw = (
        f"{RECEIPT_DIGEST_PREFIX}|chain:{chain_id}|queue:{queue_code}|"
        f"proposal:{proposal_code}|calldata:{calldata}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def official_receipt(conn, proposal_id: int):
    return conn.execute(OFFICIAL_RECEIPT_FOR_PROPOSAL, (proposal_id,)).fetchone()


def receipt_digest_mismatches(conn) -> list:
    """正式回执摘要必须能按 链/时锁/提案/调用数据 复算；对不上的列为违规。"""
    rows = conn.execute(
        "SELECT r.id, r.code, r.tx_digest, q.code AS queue_code, "
        "p.code AS proposal_code, p.calldata_digest, c.chain_id "
        "FROM execution_receipts r "
        "LEFT JOIN timelock_queue q ON q.id=r.queue_id "
        "LEFT JOIN proposals p ON p.id=r.proposal_id "
        "LEFT JOIN councils c ON c.id=q.council_id "
        "WHERE r.status='official'"
    ).fetchall()
    bad = []
    for row in rows:
        if row["queue_code"] is None or row["proposal_code"] is None or row["chain_id"] is None:
            bad.append(dict(row))
            continue
        expected = canonical_digest(
            row["chain_id"], row["queue_code"], row["proposal_code"], row["calldata_digest"]
        )
        if expected != row["tx_digest"]:
            bad.append(dict(row))
    return bad


def proposal_executed_without_receipt(conn) -> list:
    return conn.execute(PROPOSAL_EXECUTED_WITHOUT_RECEIPT).fetchall()


def queue_executed_without_receipt(conn) -> list:
    return conn.execute(QUEUE_EXECUTED_WITHOUT_RECEIPT).fetchall()

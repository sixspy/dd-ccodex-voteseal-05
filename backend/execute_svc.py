"""执行回执。

口径（甲路径，当班锁死）：仅 ready 时可执行；执行在同一事务内写正式回执、
改时锁 executed、改提案 executed；任一环失败整笔回滚，正式执行零增。
占锁名「执行落账互斥」：两路并发，败方不落正式成功行，只记争用。
"""
from __future__ import annotations

import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list
from policies import assert_proposal_status, assert_queue_status
from receipts import canonical_digest, official_receipt

router = APIRouter(prefix="/api/execute", tags=["execute"])

EXEC_LOCK_PREFIX = "执行落账互斥"
BUSY_TIMEOUT_MS = 10_000


class ExecuteIn(BaseModel):
    code: str
    queue_id: int
    note: str = ""


def lock_key(queue_id: int) -> str:
    return f"{EXEC_LOCK_PREFIX}:{queue_id}"


@router.get("/receipts")
def list_receipts(user=Depends(current_user)):
    """回执列表：附带时锁终态与提案三态，供执行回执页做同刻对照。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT r.*, q.code AS queue_code, q.status AS queue_status, "
            "q.executed_at AS queue_executed_at, p.code AS proposal_code, "
            "p.status AS proposal_status "
            "FROM execution_receipts r "
            "LEFT JOIN timelock_queue q ON q.id=r.queue_id "
            "LEFT JOIN proposals p ON p.id=r.proposal_id "
            "ORDER BY r.id DESC"
        ).fetchall()
        return rows_to_list(rows)


def _release_lock(conn, key: str, holder: str) -> None:
    conn.execute("DELETE FROM resource_locks WHERE resource_key=? AND holder=?", (key, holder))


def _execute_locked(conn: sqlite3.Connection, body: ExecuteIn, user: dict) -> dict:
    """在已开启的写事务内完成三态回写；任何异常由外层整笔回滚。"""
    key = lock_key(body.queue_id)
    held = conn.execute(
        "SELECT * FROM resource_locks WHERE resource_key=?", (key,)
    ).fetchone()
    if held and held["holder"] != user["username"]:
        raise HTTPException(409, f"执行落账互斥被 {held['holder']} 持有")
    if not held:
        conn.execute(
            "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (key, user["username"], EXEC_LOCK_PREFIX, time.time()),
        )

    q = conn.execute("SELECT * FROM timelock_queue WHERE id=?", (body.queue_id,)).fetchone()
    assert_queue_status(q, "ready")
    prop = conn.execute("SELECT * FROM proposals WHERE id=?", (q["proposal_id"],)).fetchone()
    assert_proposal_status(prop, "queued")
    if official_receipt(conn, prop["id"]) is not None:
        raise HTTPException(409, "已有正式执行回执")

    council = conn.execute("SELECT * FROM councils WHERE id=?", (q["council_id"],)).fetchone()
    if council is None:
        raise HTTPException(404, "议事会不存在")
    digest = canonical_digest(
        council["chain_id"], q["code"], prop["code"], prop["calldata_digest"]
    )
    now = time.time()

    # 回执号撞号等写入冲突 → IntegrityError，由外层整笔回滚
    cur = conn.execute(
        "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,tx_digest,executed_by,created_at,note) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (body.code, prop["id"], body.queue_id, "official", digest, user["username"], now, body.note),
    )
    rid = int(cur.lastrowid)

    # 时锁终态：与回执 created_at 同刻
    changed = conn.execute(
        "UPDATE timelock_queue SET status='executed', executed_at=? WHERE id=? AND status='ready'",
        (now, body.queue_id),
    )
    if changed.rowcount != 1:
        raise HTTPException(409, "时锁状态在落账时变动，整笔回滚")

    changed = conn.execute(
        "UPDATE proposals SET status='executed' WHERE id=? AND status='queued'", (prop["id"],)
    )
    if changed.rowcount != 1:
        raise HTTPException(409, "提案状态在落账时变动，整笔回滚")

    audit(conn, user["username"], "execute.official", body.code, digest)
    _release_lock(conn, key, user["username"])

    return row_to_dict(
        conn.execute("SELECT * FROM execution_receipts WHERE id=?", (rid,)).fetchone()
    )


def _record_contention_if_any(queue_id: int, actor: str) -> None:
    """败方只记争用：仅在时锁已终态或被他人持锁时补一条审计，绝不落正式成功行。"""
    key = lock_key(queue_id)
    with connect() as conn:
        q = conn.execute("SELECT status FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
        held = conn.execute(
            "SELECT holder FROM resource_locks WHERE resource_key=?", (key,)
        ).fetchone()
        if q is not None and q["status"] == "executed":
            audit(conn, actor, "execute.contended", key, "时锁已终态 executed，败方只记争用")
            conn.commit()
        elif held is not None and held["holder"] != actor:
            audit(conn, actor, "execute.contended", key, f"执行落账互斥被 {held['holder']} 持有，败方只记争用")
            conn.commit()


@router.post("")
def execute(body: ExecuteIn, user=Depends(require_roles("admin", "delegate"))):
    conn = connect()
    conn.isolation_level = None  # 显式事务：BEGIN IMMEDIATE / COMMIT / ROLLBACK
    try:
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.execute("BEGIN IMMEDIATE")
        try:
            receipt = _execute_locked(conn, body, user)
            conn.execute("COMMIT")
            return receipt
        except HTTPException:
            conn.execute("ROLLBACK")
            _record_contention_if_any(body.queue_id, user["username"])
            raise
        except sqlite3.IntegrityError as exc:
            conn.execute("ROLLBACK")
            _record_contention_if_any(body.queue_id, user["username"])
            raise HTTPException(409, f"回执写入冲突，整笔回滚：{exc}") from exc
        except sqlite3.OperationalError as exc:
            conn.execute("ROLLBACK")
            _record_contention_if_any(body.queue_id, user["username"])
            raise HTTPException(409, f"执行落账互斥等待超时，未落账：{exc}") from exc
    finally:
        conn.close()

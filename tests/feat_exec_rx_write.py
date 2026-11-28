"""〈入队戊册〉执行回执落账（甲路径）。

当班锁死：甲路径——非 ready 或缺正式回执，整笔回滚，正式执行零增。
本册只谈执行回执落账与三态回写，不跨题粘贴。
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import db as dbmod

ROOT = Path(__file__).resolve().parents[1]
_ORIGINAL_DB = None


@pytest.fixture(scope="module")
def client():
    global _ORIGINAL_DB
    _ORIGINAL_DB = dbmod.DB_PATH
    path = ROOT / "data" / "feat_exec_rx_write.db"
    if path.exists():
        path.unlink()
    dbmod.DB_PATH = path
    dbmod.init_db()

    from app import app  # noqa: E402

    with TestClient(app) as c:
        yield c
    dbmod.DB_PATH = _ORIGINAL_DB


def _login(client: TestClient) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _tag() -> str:
    return f"{int(time.time() * 1000)}"


def _new_passed_proposal(tag: str) -> int:
    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                f"PROP-RXW-{tag}",
                1,
                1,
                "回执写测提案",
                "回执写测",
                f"cd_rxw_{tag}",
                "passed",
                "admin",
                time.time(),
                "",
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def _enqueue(client: TestClient, h: dict, proposal_id: int, tag: str) -> dict:
    r = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-RXW-{tag}", "proposal_id": proposal_id, "note": "write-test"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _mark_ready(client: TestClient, h: dict, queue_id: int) -> None:
    # 到期锚点直接下压，避免墙钟等待
    with dbmod.connect() as conn:
        conn.execute(
            "UPDATE timelock_queue SET eta_at=? WHERE id=?", (time.time() - 5, queue_id)
        )
        conn.commit()
    r = client.post(f"/api/timelock/{queue_id}/mark-ready", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ready"


def _official_receipts(proposal_id: int) -> list:
    with dbmod.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM execution_receipts WHERE proposal_id=? AND status='official'",
                (proposal_id,),
            ).fetchall()
        ]


def _queue_row(queue_id: int) -> dict:
    with dbmod.connect() as conn:
        return dict(
            conn.execute("SELECT * FROM timelock_queue WHERE id=?", (queue_id,)).fetchone()
        )


def _proposal_row(proposal_id: int) -> dict:
    with dbmod.connect() as conn:
        return dict(
            conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        )


def _canonical_digest(chain_id: int, queue_code: str, proposal_code: str, calldata: str) -> str:
    raw = (
        f"voteseal-receipt-v1|chain:{chain_id}|queue:{queue_code}|"
        f"proposal:{proposal_code}|calldata:{calldata}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def test_queued_timelock_cannot_execute_and_official_zero(client):
    """时锁仍 queued 时直打执行口：拒绝、正式回执零增、提案不得伪装已执行。"""
    h = _login(client)
    tag = _tag()
    pid = _new_passed_proposal(tag)
    q = _enqueue(client, h, pid, tag)
    assert q["status"] == "queued"

    # 已过 ETA 但未标 ready，仍是 queued
    with dbmod.connect() as conn:
        conn.execute("UPDATE timelock_queue SET eta_at=? WHERE id=?", (time.time() - 5, q["id"]))
        conn.commit()

    before = _official_receipts(pid)
    r = client.post(
        "/api/execute",
        headers=h,
        json={"code": f"RX-RAW-{tag}", "queue_id": q["id"], "note": "直打"},
    )
    assert r.status_code == 409, r.text

    assert _official_receipts(pid) == before
    assert _queue_row(q["id"])["status"] == "queued"
    assert _proposal_row(pid)["status"] == "queued"


def test_ready_execute_writes_three_states_and_verifiable_digest(client):
    """ready 执行：正式回执、时锁 executed、提案 executed 同事务同刻；摘要可复算。"""
    h = _login(client)
    tag = _tag()
    pid = _new_passed_proposal(tag)
    q = _enqueue(client, h, pid, tag)
    _mark_ready(client, h, q["id"])

    code = f"RX-OK-{tag}"
    r = client.post("/api/execute", headers=h, json={"code": code, "queue_id": q["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "official"
    assert body["code"] == code
    assert body["tx_digest"]

    receipts = _official_receipts(pid)
    assert len(receipts) == 1
    receipt = receipts[0]
    queue = _queue_row(q["id"])
    prop = _proposal_row(pid)

    assert queue["status"] == "executed"
    assert queue["executed_at"] is not None
    assert prop["status"] == "executed"
    # 三态同刻：回执落账时刻与时锁终态一致
    assert abs(float(queue["executed_at"]) - float(receipt["created_at"])) < 1e-6
    assert receipt["queue_id"] == q["id"]

    expected = _canonical_digest(1, q["code"], f"PROP-RXW-{tag}", f"cd_rxw_{tag}")
    assert receipt["tx_digest"] == expected


def test_failed_receipt_insert_rolls_back_whole_transaction(client):
    """回执写入冲突（缺回执/撞号）时整笔回滚：时锁仍 ready、提案仍 queued、正式执行零增。"""
    h = _login(client)
    tag = _tag()
    pid = _new_passed_proposal(tag)
    q = _enqueue(client, h, pid, tag)
    _mark_ready(client, h, q["id"])

    dup = f"RX-DUP-{tag}"
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,tx_digest,executed_by,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (dup, 5, 2, "official", "tx_reserved", "admin", time.time(), "占号"),
        )
        conn.commit()

    r = client.post("/api/execute", headers=h, json={"code": dup, "queue_id": q["id"]})
    assert r.status_code == 409, r.text

    assert _official_receipts(pid) == []
    assert _queue_row(q["id"])["status"] == "ready"
    assert _proposal_row(pid)["status"] == "queued"
    with dbmod.connect() as conn:
        leaked = conn.execute(
            "SELECT 1 FROM execution_receipts WHERE queue_id=?", (q["id"],)
        ).fetchone()
    assert leaked is None


def test_execute_rejects_proposal_not_queued(client):
    """时锁 ready 但提案不在 queued：拒绝且不改三态。"""
    h = _login(client)
    tag = _tag()
    pid = _new_passed_proposal(tag)
    q = _enqueue(client, h, pid, tag)
    _mark_ready(client, h, q["id"])
    with dbmod.connect() as conn:
        conn.execute("UPDATE proposals SET status='passed' WHERE id=?", (pid,))
        conn.commit()

    r = client.post("/api/execute", headers=h, json={"code": f"RX-BAD-{tag}", "queue_id": q["id"]})
    assert r.status_code == 409, r.text
    assert _official_receipts(pid) == []
    assert _queue_row(q["id"])["status"] == "ready"
    assert _proposal_row(pid)["status"] == "passed"

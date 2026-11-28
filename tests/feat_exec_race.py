"""〈入队戊册〉执行落账互斥（争用失败测 race_exec_receipt）。

占锁名「执行落账互斥」。两路并发执行同一时锁：胜方落正式回执并回写三态，
败方不得落正式成功行，只记争用。
"""
from __future__ import annotations

import threading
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
    path = ROOT / "data" / "feat_exec_race.db"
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


def _ready_queue(h: dict, client: TestClient, tag: str) -> tuple[int, int]:
    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                f"PROP-RACE-{tag}",
                1,
                1,
                "并发执行",
                "争用",
                f"cd_race_{tag}",
                "passed",
                "admin",
                time.time(),
                "",
            ),
        )
        pid = int(cur.lastrowid)
        conn.commit()
    r = client.post(
        "/api/timelock/enqueue",
        headers=h,
        json={"code": f"TL-RACE-{tag}", "proposal_id": pid},
    )
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    with dbmod.connect() as conn:
        conn.execute("UPDATE timelock_queue SET eta_at=? WHERE id=?", (time.time() - 5, qid))
        conn.commit()
    r = client.post(f"/api/timelock/{qid}/mark-ready", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ready"
    return pid, qid


def _receipts_for(proposal_id: int) -> list:
    with dbmod.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM execution_receipts WHERE proposal_id=? AND status='official'",
                (proposal_id,),
            ).fetchall()
        ]


def _contention_audits() -> list:
    with dbmod.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM audit_logs WHERE action='execute.contended' ORDER BY id"
            ).fetchall()
        ]


def test_race_exec_receipt(client):
    """race_exec_receipt：并发双请求，恰一路 200、一路 409，正式回执恰一行。"""
    h = _login(client)
    for round_no in range(6):
        tag = f"{_tag()}-{round_no}"
        pid, qid = _ready_queue(h, client, tag)

        barrier = threading.Barrier(2)
        results: list[dict] = []
        guard = threading.Lock()

        def worker(suffix: str) -> None:
            barrier.wait(timeout=10)
            resp = client.post(
                "/api/execute",
                headers=h,
                json={"code": f"RX-RACE-{tag}-{suffix}", "queue_id": qid},
            )
            with guard:
                results.append(
                    {
                        "suffix": suffix,
                        "status": resp.status_code,
                        "body": resp.text,
                    }
                )

        threads = [threading.Thread(target=worker, args=(s,)) for s in ("A", "B")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        assert all(not t.is_alive() for t in threads), "并发执行未收敛"

        statuses = sorted(r["status"] for r in results)
        assert statuses == [200, 409], f"争用结果应为 200/409，实得 {results}"

        receipts = _receipts_for(pid)
        assert len(receipts) == 1, "败方落了正式回执"
        winner_code = receipts[0]["code"]
        winner = next(r for r in results if r["status"] == 200)
        assert winner["body"].find(winner_code) >= 0

        with dbmod.connect() as conn:
            q = dict(conn.execute("SELECT * FROM timelock_queue WHERE id=?", (qid,)).fetchone())
            p = dict(conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone())
        assert q["status"] == "executed"
        assert p["status"] == "executed"

        loser_code = next(
            f"RX-RACE-{tag}-{r['suffix']}" for r in results if r["status"] == 409
        )
        with dbmod.connect() as conn:
            assert conn.execute(
                "SELECT 1 FROM execution_receipts WHERE code=?", (loser_code,)
            ).fetchone() is None, "败方留下了回执行"

    audits = _contention_audits()
    assert len(audits) >= 6, "争用未留痕"
    assert all("执行落账互斥" in a["target"] or "执行落账互斥" in a["detail"] for a in audits)


def test_lock_held_by_other_blocks_and_leaves_no_state(client):
    """锁「执行落账互斥」被他人持有时：409、无回执、三态零改。"""
    h = _login(client)
    tag = _tag()
    pid, qid = _ready_queue(h, client, tag)
    key = f"执行落账互斥:{qid}"
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (key, "other-request", "hold", time.time()),
        )
        conn.commit()

    r = client.post("/api/execute", headers=h, json={"code": f"RX-BLK-{tag}", "queue_id": qid})
    assert r.status_code == 409, r.text
    assert _receipts_for(pid) == []
    with dbmod.connect() as conn:
        q = dict(conn.execute("SELECT * FROM timelock_queue WHERE id=?", (qid,)).fetchone())
        p = dict(conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone())
    assert q["status"] == "ready"
    assert p["status"] == "queued"

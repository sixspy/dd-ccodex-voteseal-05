"""〈入队戊册〉影子执行假绿（乙路径拒收）。

治理报表与审计联查只认「正式回执 + 时锁 executed + 提案 executed」同源三态；
仅有 executed 字样而无正式回执的影子执行，不得在报表里假绿。
本册只谈执行回执落账，不粘贴邻题话术。
"""
from __future__ import annotations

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
    path = ROOT / "data" / "feat_exec_rx_fake.db"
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


def _stage(funnel: dict, status: str) -> int:
    for item in funnel["stages"]:
        if item["status"] == status:
            return int(item["count"])
    raise AssertionError(f"报表缺少阶段 {status}")


def _insert_shadow_execution(tag: str) -> tuple[int, int, str, str]:
    """影子执行：提案与时锁都写 executed，但没有正式回执。"""
    pcode = f"PROP-SHADOW-{tag}"
    qcode = f"TL-SHADOW-{tag}"
    now = time.time()
    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                pcode,
                1,
                1,
                "影子执行",
                "无正式回执",
                f"cd_shadow_{tag}",
                "executed",
                "admin",
                now - 100,
                "",
            ),
        )
        pid = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,executed_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (qcode, pid, 1, "executed", now - 200, now - 150, now - 100, "影子"),
        )
        qid = int(cur.lastrowid)
        conn.commit()
    return pid, qid, pcode, qcode


def test_shadow_execution_not_green_in_reports(client):
    """无正式回执的影子执行：漏斗、时锁水位、执行时延、总览均不得计为已上链。"""
    h = _login(client)
    tag = _tag()

    funnel_before = client.get("/api/reports/funnel", headers=h).json()
    water_before = client.get("/api/reports/timelock-waterline", headers=h).json()
    latency_before = client.get("/api/reports/execution-latency", headers=h).json()
    dash_before = client.get("/api/dashboard", headers=h).json()

    pid, qid, pcode, qcode = _insert_shadow_execution(tag)

    funnel = client.get("/api/reports/funnel", headers=h).json()
    assert _stage(funnel, "executed") == _stage(funnel_before, "executed"), "影子执行混入漏斗已执行"
    assert int(funnel.get("unreceipted_executed", 0)) >= 1, "漏斗未暴露无回执执行"

    water = client.get("/api/reports/timelock-waterline", headers=h).json()
    executed_water_before = next(
        (r["count"] for r in water_before["by_status"] if r["status"] == "executed"), 0
    )
    executed_water = next(
        (r["count"] for r in water["by_status"] if r["status"] == "executed"), 0
    )
    assert executed_water == executed_water_before, "影子执行混入时锁水位已执行"
    assert int(water.get("executed_unreceipted", 0)) >= 1, "水位未暴露无回执执行"

    latency = client.get("/api/reports/execution-latency", headers=h).json()
    assert all(item["code"] != qcode for item in latency["items"]), "影子执行混入时延样本"
    assert latency["count"] == latency_before["count"], "影子执行拉高时延样本数"
    assert int(latency.get("excluded_unreceipted", 0)) >= 1, "时延报表未暴露被剔除的无回执执行"

    dash = client.get("/api/dashboard", headers=h).json()
    assert int(dash.get("executed_unreceipted", 0)) >= 1, "总览未暴露无回执执行"
    assert int(dash.get("executed_verified", 0)) == int(dash_before.get("executed_verified", 0))


def test_audit_integrity_flags_shadow_execution(client):
    """审计联查：提案/时锁为 executed 但缺正式回执，必须列为违规。"""
    h = _login(client)
    tag = _tag()
    pid, qid, pcode, qcode = _insert_shadow_execution(tag)

    r = client.get("/api/audit/execution-integrity", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    kinds = {(v["kind"], v["ref"]) for v in body["violations"]}
    assert ("proposal_executed_without_receipt", pcode) in kinds
    assert ("timelock_executed_without_receipt", qcode) in kinds


def test_audit_integrity_flags_digest_mismatch(client):
    """审计联查：正式回执摘要若被篡改、无法复算，必须列为违规。"""
    h = _login(client)
    tag = _tag()
    pcode = f"PROP-DIG-{tag}"
    qcode = f"TL-DIG-{tag}"
    now = time.time()
    with dbmod.connect() as conn:
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pcode, 1, 1, "摘要对账", "摘要", f"cd_dig_{tag}", "executed", "admin", now, ""),
        )
        pid = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO timelock_queue(code,proposal_id,council_id,status,eta_at,queued_at,executed_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (qcode, pid, 1, "executed", now - 100, now - 90, now, ""),
        )
        qid = int(cur.lastrowid)
        rcode = f"RX-DIG-{tag}"
        conn.execute(
            "INSERT INTO execution_receipts(code,proposal_id,queue_id,status,tx_digest,executed_by,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (rcode, pid, qid, "official", "deadbeef", "admin", now, "被篡改"),
        )
        conn.commit()

    body = client.get("/api/audit/execution-integrity", headers=h).json()
    assert body["ok"] is False
    kinds = {(v["kind"], v["ref"]) for v in body["violations"]}
    assert ("receipt_digest_mismatch", rcode) in kinds


def test_seed_receipts_are_resolvable(client):
    """种子数据自带正式回执，摘要必须可复算，且三态可对照。"""
    h = _login(client)
    receipts = client.get("/api/execute/receipts", headers=h).json()
    seed = next(r for r in receipts if r["code"] == "RX-001")
    assert seed["queue_status"] == "executed"
    assert seed["proposal_status"] == "executed"
    assert seed["tx_digest"] == (
        "7241b100f2d0a0e728ab1e22b890cea38126d6db2de3e195702d5a08dbe2662e"
    )

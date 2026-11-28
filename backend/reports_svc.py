"""治理报表：提案漏斗、时锁水位、算力集中度、执行时延。

联查口径：只有「正式回执 + 时锁 executed + 提案 executed」三态同源才计入已上链。
仅有 executed 字样而无正式回执的影子执行一律剔除，并单列暴露。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect
from receipts import COUNT_QUEUES_EXECUTED_VERIFIED, COUNT_PROPOSALS_EXECUTED_VERIFIED

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/funnel")
def proposal_funnel(user=Depends(current_user)):
    stages = [
        "draft",
        "published",
        "voting",
        "passed",
        "failed",
        "queued",
        "executed",
        "vetoed",
        "cancelled",
    ]
    with connect() as conn:
        raw = {
            r["status"]: r["c"]
            for r in conn.execute(
                "SELECT status, COUNT(*) c FROM proposals GROUP BY status"
            ).fetchall()
        }
        verified = conn.execute(COUNT_PROPOSALS_EXECUTED_VERIFIED).fetchone()["c"]
        executed_total = int(raw.get("executed", 0))
        # 漏斗的 executed 只认正式回执同源，影子执行不计；合计仍按真实提案数
        stages_out = []
        for s in stages:
            count = int(raw.get(s, 0))
            if s == "executed":
                count = int(verified)
            stages_out.append({"status": s, "count": count})
        return {
            "stages": stages_out,
            "total": sum(int(c) for c in raw.values()),
            "executed_verified": int(verified),
            "unreceipted_executed": executed_total - int(verified),
        }


@router.get("/timelock-waterline")
def timelock_waterline(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c, "
            "MIN(eta_at) min_eta, MAX(eta_at) max_eta "
            "FROM timelock_queue GROUP BY status"
        ).fetchall()
        overdue_ready = conn.execute(
            "SELECT COUNT(*) c FROM timelock_queue "
            "WHERE status='queued' AND eta_at <= strftime('%s','now')"
        ).fetchone()["c"]
        verified = conn.execute(COUNT_QUEUES_EXECUTED_VERIFIED).fetchone()["c"]
        executed_total = next((r["c"] for r in rows if r["status"] == "executed"), 0)
        by_status = []
        for r in rows:
            count = int(r["c"])
            if r["status"] == "executed":
                count = int(verified)
            by_status.append(
                {
                    "status": r["status"],
                    "count": count,
                    "min_eta": r["min_eta"],
                    "max_eta": r["max_eta"],
                }
            )
        return {
            "by_status": by_status,
            "queued_past_eta": overdue_ready,
            "executed_verified": int(verified),
            "executed_unreceipted": int(executed_total) - int(verified),
        }


@router.get("/power-concentration")
def power_concentration(user=Depends(current_user)):
    with connect() as conn:
        dels = conn.execute(
            "SELECT address, display_name, voting_power FROM delegates "
            "WHERE status='active' ORDER BY voting_power DESC"
        ).fetchall()
        total = sum(float(d["voting_power"]) for d in dels) or 1.0
        top = []
        cum = 0.0
        for i, d in enumerate(dels[:10], start=1):
            share = float(d["voting_power"]) / total
            cum += share
            top.append(
                {
                    "rank": i,
                    "address": d["address"],
                    "display_name": d["display_name"],
                    "voting_power": d["voting_power"],
                    "share": round(share, 6),
                    "cumulative_share": round(cum, 6),
                }
            )
        herfindahl = sum((float(d["voting_power"]) / total) ** 2 for d in dels)
        return {
            "active_delegates": len(dels),
            "total_power": total,
            "herfindahl": round(herfindahl, 6),
            "top": top,
        }


@router.get("/execution-latency")
def execution_latency(user=Depends(current_user)):
    """从入队到执行的时延分布：只取有正式回执的已执行条目，影子执行剔除并单列。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT q.code, q.proposal_id, q.queued_at, q.executed_at, "
            "(q.executed_at - q.queued_at) AS latency_secs "
            "FROM timelock_queue q WHERE q.status='executed' AND q.executed_at IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM execution_receipts r "
            "  WHERE r.queue_id=q.id AND r.status='official') "
            "ORDER BY q.id DESC"
        ).fetchall()
        excluded = conn.execute(
            "SELECT COUNT(*) c FROM timelock_queue q "
            "WHERE q.status='executed' AND NOT EXISTS ("
            "  SELECT 1 FROM execution_receipts r "
            "  WHERE r.queue_id=q.id AND r.status='official'"
            ")"
        ).fetchone()["c"]
        latencies = [float(r["latency_secs"]) for r in rows if r["latency_secs"] is not None]
        avg = sum(latencies) / len(latencies) if latencies else 0.0
        return {
            "count": len(latencies),
            "avg_latency_secs": avg,
            "max_latency_secs": max(latencies) if latencies else 0.0,
            "min_latency_secs": min(latencies) if latencies else 0.0,
            "excluded_unreceipted": int(excluded),
            "items": [
                {
                    "code": r["code"],
                    "proposal_id": r["proposal_id"],
                    "queued_at": r["queued_at"],
                    "executed_at": r["executed_at"],
                    "latency_secs": r["latency_secs"],
                }
                for r in rows
            ],
        }

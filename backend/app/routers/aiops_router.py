"""AIOps 运维管理 API — 维护人员日常监控、AI 能力调优、可用性、策略调整

端点：
- GET  /aiops/dashboard          监控告警台总览（Incident/变更/告警/图谱统计）
- POST /aiops/auto-correlate    一键自动关联（事件→Incident→Runbook→告警）
- GET  /aiops/ai-availability   AI 可用性监控（LLM 后端状态/响应时间/错误率/降级链）
- POST /aiops/ai/warmup         AI 能力调优（模型预热/连通测试/embedding 检查）
- GET  /aiops/ai/cost           AI 成本统计（token 用量/费用趋势）
- GET  /aiops/strategy          策略调整（关联窗口/告警阈值/自动动作配置）
- POST /aiops/strategy          更新策略配置
"""
from __future__ import annotations

from datetime import datetime, timezone

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import verify_token

logger = structlog.get_logger()
router = APIRouter()

# ── 策略配置持久化 ──
_STRATEGY_DB = "data/aiops_strategy.db"


def _strategy_conn():
    import sqlite3
    from pathlib import Path

    db_path = Path(__file__).parent.parent.parent / _STRATEGY_DB
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strategy_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


# ── 监控告警台 ──

@router.get("/aiops/dashboard", dependencies=[Depends(verify_token)])
async def aiops_dashboard() -> dict:
    """监控告警台总览——维护人员一屏掌握全局

    返回：Incident 统计 / 变更统计 / 图谱统计 / 最近告警 / AI 状态
    """
    from app.knowledge import get_graph_store

    # Incident 统计
    incident_stats = {"open": 0, "closed": 0, "total": 0}
    try:

        # 直接查 DB
        import sqlite3
        from pathlib import Path

        db = Path(__file__).parent.parent.parent / "data" / "events.db"
        if db.exists():
            conn = sqlite3.connect(str(db))
            conn.row_factory = sqlite3.Row
            try:
                total = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
                open_count = conn.execute(
                    "SELECT COUNT(*) FROM incidents WHERE status IN ('open','investigating','mitigating')"
                ).fetchone()[0]
                incident_stats = {"open": open_count, "closed": total - open_count, "total": total}
            except Exception:
                pass
            conn.close()
    except Exception:
        pass

    # 图谱统计
    graph_stats = {"entities": 0, "relations": 0}
    try:
        store = get_graph_store()
        stats = store.get_stats()
        graph_stats = {
            "entities": stats.get("total_entities", 0),
            "relations": stats.get("total_relations", 0),
        }
    except Exception:
        pass

    # AI 可用性快照
    ai_status = {"backend": "unknown", "available": False}
    try:
        from app.config import get_settings

        settings = get_settings()
        ai_status["backend"] = settings.llm_backend
        ai_status["model"] = settings.ollama_model if settings.llm_backend == "ollama" else settings.llm_model
        ai_status["available"] = True  # 后端进程存活即视为可用
    except Exception:
        pass

    return {
        "incidents": incident_stats,
        "graph": graph_stats,
        "ai_status": ai_status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/aiops/auto-correlate", dependencies=[Depends(verify_token)])
async def aiops_auto_correlate() -> dict:
    """一键自动关联——事件→Incident→Runbook→告警通知

    维护人员一键触发：系统自动扫描近期事件，关联生成 Incident，
    自动生成 Runbook 建议，并返回处理建议。
    """
    results: dict = {"events_scanned": 0, "incidents_created": 0, "runbooks_generated": 0, "details": []}

    # 1. 扫描近期事件并关联
    try:
        from app.events_router import correlate_events

        corr = await correlate_events(since_minutes=60, max_events=500)
        incidents = corr.get("incidents", [])
        results["events_scanned"] = corr.get("stats", {}).get("events_scanned", 0)
        results["incidents_created"] = len(incidents)
        for inc in incidents[:10]:
            results["details"].append({
                "incident_id": inc.get("incident_id", ""),
                "severity": inc.get("severity", ""),
                "scope": inc.get("scope", {}),
                "runbook_hint": inc.get("runbook_hint", ""),
            })
            # 2. 自动生成 Runbook 建议
            symptom = inc.get("runbook_hint", "")
            if symptom and isinstance(symptom, str):
                try:
                    from app.knowledge import get_runbook_generator

                    gen = get_runbook_generator()
                    rb = gen.generate(symptom, "", "", 3)
                    if rb.get("runbook_md"):
                        results["runbooks_generated"] += 1
                except Exception:
                    pass
    except Exception as e:
        results["error"] = str(e)

    return results


# ── AI 可用性监控 ──

@router.get("/aiops/ai-availability", dependencies=[Depends(verify_token)])
async def aiops_ai_availability() -> dict:
    """AI 可用性监控——LLM 后端状态/响应时间/错误率/降级链

    维护人员监控 AI 能力可用性：后端连通性、模型加载状态、响应延迟、降级链路。
    """
    from app.config import get_settings
    from app.core.llm import get_llm_client

    settings = get_settings()
    backend = settings.llm_backend
    model = settings.ollama_model if backend == "ollama" else settings.llm_model

    # 连通性测试
    available = False
    response_ms = 0
    error = ""
    try:
        import time as _time

        from app.core.llm import ChatMessage

        client = get_llm_client()
        t0 = _time.monotonic()
        resp = await client.chat(
            messages=[ChatMessage(role="user", content="ping")],
            max_tokens=5,
        )
        response_ms = int((_time.monotonic() - t0) * 1000)
        available = bool(resp.text)
    except Exception as e:
        error = str(e)[:200]

    # 降级链状态
    fallbacks = []
    fb_raw = settings.llm_fallback_backends.strip()
    if fb_raw:
        fallbacks = [b.strip() for b in fb_raw.split(",") if b.strip()]

    # 指标快照
    metrics = {"calls_total": 0, "errors_total": 0, "error_rate": 0.0}
    try:
        from app.observability.metrics import REGISTRY

        for metric in REGISTRY.collect():
            if metric.name == "opskg_llm_calls_total":
                for sample in metric.samples:
                    metrics["calls_total"] += int(sample.value)
                    if sample.labels.get("status") == "error":
                        metrics["errors_total"] += int(sample.value)
        if metrics["calls_total"] > 0:
            metrics["error_rate"] = round(metrics["errors_total"] / metrics["calls_total"] * 100, 2)
    except Exception:
        pass

    return {
        "backend": backend,
        "model": model,
        "available": available,
        "response_ms": response_ms,
        "error": error,
        "fallbacks": fallbacks,
        "metrics": metrics,
        "concurrency_limit": settings.llm_concurrency_limit,
        "compile_concurrency": settings.compile_concurrency,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


class WarmupRequest(BaseModel):
    backend: str = Field("", description="指定后端（空=主后端）")


@router.post("/aiops/ai/warmup", dependencies=[Depends(verify_token)])
async def aiops_ai_warmup(body: WarmupRequest) -> dict:
    """AI 能力调优——模型预热/连通测试/embedding 检查

    维护人员一键预热 LLM 模型（避免首次调用冷启动延迟），
    同时检查 embedding 可用性。
    """
    results: dict = {"warmup": None, "embedding": None}

    # 1. 模型预热
    try:
        from app.config import get_settings
        from app.core.llm import ChatMessage, get_llm_client

        settings = get_settings()
        client = get_llm_client()
        resp = await client.chat(
            messages=[ChatMessage(role="user", content="hi")],
            max_tokens=16,
        )
        results["warmup"] = {
            "success": bool(resp.text),
            "backend": settings.llm_backend,
            "model": settings.ollama_model if settings.llm_backend == "ollama" else settings.llm_model,
        }
    except Exception as e:
        results["warmup"] = {"success": False, "error": str(e)[:200]}

    # 2. Embedding 可用性
    try:
        from app.config import get_settings
        from app.core.llm import embed_texts

        settings = get_settings()
        if settings.embedding_model:
            emb = await embed_texts(["test"], batch_size=1)
            results["embedding"] = {
                "available": emb is not None and len(emb) > 0,
                "model": settings.embedding_model,
            }
        else:
            results["embedding"] = {"available": False, "model": "", "note": "未配置 embedding 模型"}
    except Exception as e:
        results["embedding"] = {"available": False, "error": str(e)[:200]}

    return results


@router.get("/aiops/ai/cost", dependencies=[Depends(verify_token)])
async def aiops_ai_cost() -> dict:
    """AI 成本统计——token 用量/费用趋势"""
    try:
        from app.observability.cost_tracker import get_cost_tracker

        tracker = get_cost_tracker()
        summary = tracker.summary()
        return {
            "total_calls": summary.total_calls,
            "total_tokens": summary.total_tokens,
            "total_cost": summary.total_cost,
            "by_backend": summary.by_backend,
        }
    except Exception as e:
        return {"error": str(e)[:200], "total_calls": 0, "total_tokens": 0, "total_cost": 0.0}


# ── 策略调整 ──

class StrategyUpdate(BaseModel):
    key: str = Field(..., description="配置键")
    value: str = Field(..., description="配置值")


@router.get("/aiops/strategy", dependencies=[Depends(verify_token)])
async def aiops_strategy() -> dict:
    """策略调整——关联窗口/告警阈值/自动动作配置

    维护人员调整 AIOps 策略参数：事件关联窗口、告警阈值、
    自动 Runbook 生成开关、Incident 自动关闭规则等。
    """
    # 读取持久化配置 + 默认值
    defaults = {
        "correlate_window_minutes": "60",
        "max_events_per_correlation": "500",
        "auto_runbook": "true",
        "auto_close_hours": "24",
        "alert_severity_threshold": "warning",
        "compile_concurrency": "4",
        "llm_concurrency_limit": "10",
        "lint_blacklist_enabled": "true",
        "index_shard_excluded": "true",
    }
    config = dict(defaults)
    try:
        conn = _strategy_conn()
        rows = conn.execute("SELECT key, value FROM strategy_config").fetchall()
        conn.close()
        for r in rows:
            config[r[0]] = r[1]
    except Exception:
        pass
    return {"config": config}


@router.post("/aiops/strategy", dependencies=[Depends(verify_token)])
async def aiops_strategy_update(body: StrategyUpdate) -> dict:
    """更新策略配置"""
    conn = _strategy_conn()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO strategy_config (key, value, updated_at) VALUES (?, ?, ?)",
        (body.key, body.value, now),
    )
    conn.commit()
    conn.close()
    return {"updated": True, "key": body.key, "value": body.value}

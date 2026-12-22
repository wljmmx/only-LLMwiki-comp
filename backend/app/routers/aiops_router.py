"""AIOps 运维管理 API — 维护人员日常监控、AI 能力调优、可用性、策略调整

端点：
- GET  /aiops/dashboard          监控告警台总览（Incident/变更/告警/图谱统计）
- POST /aiops/auto-correlate    一键自动关联（事件→Incident→Runbook→告警）
- GET  /aiops/infra-health      基础设施健康（CPU/内存/磁盘/DB/Neo4j/LLM 后端）
- GET  /aiops/ai-availability   AI 可用性监控（LLM 后端状态/响应时间/错误率/降级链）
- POST /aiops/ai/warmup         AI 能力调优（模型预热/连通测试/embedding 检查）
- GET  /aiops/models           模型注册表（各后端可用模型列表）
- POST /aiops/models/switch    切换活跃模型
- GET  /aiops/models/stage-config  按阶段分工配置（摘要/编写/审核/编译/分类）
- POST /aiops/models/stage-config 更新阶段模型配置
- POST /aiops/models/benchmark 模型性能基准测试（多模型对比延迟/质量）
- GET  /aiops/models/recommend  场景化模型推荐
- GET  /aiops/ai/cost           AI 成本统计（token 用量/费用趋势）
- GET  /aiops/strategy          策略调整（关联窗口/告警阈值/自动动作配置）
- POST /aiops/strategy          更新策略配置
"""
from __future__ import annotations

import json
import platform
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import verify_token

logger = structlog.get_logger()
router = APIRouter()

# ── 策略配置持久化 ──
_STRATEGY_DB = "data/aiops_strategy.db"


def _strategy_conn():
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


# ── 基础设施健康监控 ──

@router.get("/aiops/infra-health", dependencies=[Depends(verify_token)])
async def aiops_infra_health() -> dict:
    """基础设施健康——CPU/内存/磁盘/数据库/Neo4j/LLM 后端

    维护人员全盘监控基础设施：操作系统资源、SQLite 数据库、
    Neo4j 图谱、LLM 后端连通性。
    """
    health: dict = {}

    # 1. 操作系统资源
    try:
        import psutil

        cpu_percent = psutil.cpu_percent(interval=1)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        health["os"] = {
            "cpu_percent": cpu_percent,
            "cpu_count": psutil.cpu_count(),
            "mem_total_gb": round(mem.total / 1024**3, 1),
            "mem_used_gb": round(mem.used / 1024**3, 1),
            "mem_percent": mem.percent,
            "disk_total_gb": round(disk.total / 1024**3, 1),
            "disk_used_gb": round(disk.used / 1024**3, 1),
            "disk_percent": disk.percent,
            "platform": platform.system(),
        }
    except ImportError:
        health["os"] = {"note": "psutil 未安装，仅返回平台信息", "platform": platform.system()}
    except Exception as e:
        health["os"] = {"error": str(e)[:200]}

    # 2. SQLite 数据库健康
    try:
        data_dir = Path(__file__).parent.parent.parent / "data"
        db_files = {}
        for db_name in ("documents.db", "versions.db", "events.db", "search_index.db"):
            db_path = data_dir / db_name
            if db_path.exists():
                stat = db_path.stat()
                db_files[db_name] = {
                    "size_mb": round(stat.st_size / 1024**2, 2),
                    "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                }
        health["databases"] = db_files
    except Exception as e:
        health["databases"] = {"error": str(e)[:200]}

    # 3. Neo4j 连通性
    try:
        from app.knowledge import get_graph_store

        store = get_graph_store()
        stats = store.get_stats()
        health["neo4j"] = {
            "available": True,
            "entities": stats.get("total_entities", 0),
            "relations": stats.get("total_relations", 0),
        }
    except Exception as e:
        health["neo4j"] = {"available": False, "error": str(e)[:200]}

    # 4. LLM 后端连通性
    try:
        from app.config import get_settings
        from app.core.llm import ChatMessage, get_llm_client

        settings = get_settings()
        client = get_llm_client()
        t0 = time.monotonic()
        resp = await client.chat(
            messages=[ChatMessage(role="user", content="ping")],
            max_tokens=5,
        )
        health["llm"] = {
            "available": bool(resp.text),
            "backend": settings.llm_backend,
            "model": settings.ollama_model if settings.llm_backend == "ollama" else settings.llm_model,
            "response_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as e:
        health["llm"] = {"available": False, "error": str(e)[:200]}

    # 5. 文件系统
    try:
        data_dir = Path(__file__).parent.parent.parent / "data"
        uploads_dir = data_dir / "uploads"
        output_dir = data_dir / "output"
        media_dir = data_dir / "uploads" / "media"
        health["filesystem"] = {
            "data_dir": str(data_dir),
            "uploads_exists": uploads_dir.exists(),
            "media_count": len(list(media_dir.glob("*/*"))) if media_dir.exists() else 0,
            "output_exists": output_dir.exists(),
        }
    except Exception as e:
        health["filesystem"] = {"error": str(e)[:200]}

    return health


# ── 模型注册表与切换 ──

@router.get("/aiops/models", dependencies=[Depends(verify_token)])
async def aiops_models() -> dict:
    """模型注册表——各后端可用模型列表

    维护人员查看当前配置的模型、各后端可用模型、
    embedding 模型、多模型分工配置。
    """
    from app.config import get_settings

    settings = get_settings()
    backend = settings.llm_backend

    # 各后端配置的模型
    models_by_backend = {
        "ollama": {
            "base_url": settings.ollama_base_url,
            "model": settings.ollama_model,
            "available_models": _probe_ollama_models(settings.ollama_base_url),
        },
        "vllm": {
            "base_url": settings.vllm_base_url,
            "model": settings.vllm_model,
            "available_models": [],
        },
        "openai_compat": {
            "base_url": settings.openai_compat_base_url,
            "model": settings.openai_compat_model,
            "api_key_set": bool(settings.openai_compat_api_key),
            "available_models": [],
        },
    }

    return {
        "active_backend": backend,
        "active_model": settings.ollama_model if backend == "ollama" else (
            settings.vllm_model if backend == "vllm" else settings.openai_compat_model
        ),
        "backends": models_by_backend,
        "embedding_model": settings.embedding_model or "未配置",
        "fallback_backends": [b.strip() for b in settings.llm_fallback_backends.split(",") if b.strip()],
        "stage_config": _load_stage_config(),
    }


def _probe_ollama_models(base_url: str) -> list[str]:
    """探测 Ollama 可用模型列表"""
    try:
        import urllib.request

        url = f"{base_url.rstrip('/')}/api/tags"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
        return [m.get("name", "") for m in data.get("models", [])]
    except Exception:
        return []


def _stage_config_path() -> Path:
    return Path(__file__).parent.parent.parent / "data" / "aiops_stage_config.json"


def _load_stage_config() -> dict:
    """读取按阶段分工配置"""
    defaults = {
        "summary": {"backend": "", "model": "", "temperature": -1, "max_tokens": 4096, "think": -1},       # 摘要模型
        "compile": {"backend": "", "model": "", "temperature": -1, "max_tokens": 4096, "think": -1},       # 编写/编译模型
        "review": {"backend": "", "model": "", "temperature": -1, "max_tokens": 4096, "think": -1},        # 审核校验模型
        "classify": {"backend": "", "model": "", "temperature": -1, "max_tokens": 4096, "think": -1},      # 段落分类模型
        "qa": {"backend": "", "model": "", "temperature": -1, "max_tokens": 4096, "think": -1},           # 问答模型
        "doc_gen": {"backend": "", "model": "", "temperature": -1, "max_tokens": 8192, "think": -1},     # 文档生成模型（长文本）
    }
    try:
        p = _stage_config_path()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            # P0-fix: 逐阶段逐键合并——旧配置文件缺 temperature/max_tokens/think
            # 键时保留 defaults（4096/默认），而非整体覆盖丢失默认值
            for stage, entry in data.items():
                if stage in defaults and isinstance(entry, dict):
                    defaults[stage].update(entry)
    except Exception:
        pass
    return defaults


class ModelSwitchRequest(BaseModel):
    backend: str = Field(..., description="目标后端: ollama | vllm | openai_compat")
    model: str = Field("", description="目标模型名（空=用默认）")


@router.post("/aiops/models/switch", dependencies=[Depends(verify_token)])
async def aiops_model_switch(body: ModelSwitchRequest) -> dict:
    """切换活跃模型——修改 .env 并重启后端生效

    维护人员切换 LLM 后端/模型（ollama/vllm/openai_compat）。
    写入 .env 文件，需重启后端生效。
    """
    valid_backends = {"ollama", "vllm", "openai_compat"}
    if body.backend not in valid_backends:
        return {"error": f"无效后端: {body.backend}，可选: {valid_backends}"}

    env_path = Path(__file__).parent.parent.parent.parent / ".env"
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
        new_lines = []
        model_keys = {
            "ollama": "OLLAMA_MODEL",
            "vllm": "VLLM_MODEL",
            "openai_compat": "OPENAI_COMPAT_MODEL",
        }
        found_backend = False
        for line in lines:
            if line.startswith("LLM_BACKEND="):
                new_lines.append(f"LLM_BACKEND={body.backend}")
                found_backend = True
            elif line.startswith(model_keys.get(body.backend, "")) and body.model:
                new_lines.append(f"{model_keys[body.backend]}={body.model}")
            else:
                new_lines.append(line)
        if not found_backend:
            new_lines.append(f"LLM_BACKEND={body.backend}")
        if body.model:
            mk = model_keys.get(body.backend)
            if mk:
                new_lines.append(f"{mk}={body.model}")
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        return {
            "switched": True,
            "backend": body.backend,
            "model": body.model or "(默认)",
            "note": "已写入 .env，需重启后端生效",
        }
    except Exception as e:
        return {"error": str(e)[:200]}


@router.get("/aiops/models/stage-config", dependencies=[Depends(verify_token)])
async def aiops_stage_config_get() -> dict:
    """读取按阶段分工配置（摘要/编写/审核/分类/问答/文档生成）"""
    return {"stage_config": _load_stage_config()}


class StageConfigUpdate(BaseModel):
    stage: str = Field(..., description="阶段: summary|compile|review|classify|qa|doc_gen")
    backend: str = Field("", description="后端（空=用全局默认）")
    model: str = Field("", description="模型名（空=用后端默认）")
    temperature: float = Field(-1, description="采样温度（-1=用默认）")
    max_tokens: int = Field(-1, description="生成 token 上限（-1=用默认）")
    think: int = Field(-1, description="思考模式（-1=用全局默认，0=关闭，1=开启）")


@router.post("/aiops/models/stage-config", dependencies=[Depends(verify_token)])
async def aiops_stage_config_update(body: StageConfigUpdate) -> dict:
    """按阶段分工配置——摘要/编写/审核/分类/问答/文档生成各用不同模型

    维护人员为流程各阶段配置不同模型（摘要用快模型、编写用强模型、
    审核用精确模型），实现多模型分工/MoA。
    温度/max_tokens/思考模式等参数也可按阶段调整。
    """
    config = _load_stage_config()
    if body.stage not in config:
        return {"error": f"无效阶段: {body.stage}，可选: {list(config.keys())}"}
    entry = config[body.stage]
    entry["backend"] = body.backend
    entry["model"] = body.model
    # P0-fix: 阶段级参数（温度/token 上限/思考模式），-1 表示用默认
    if body.temperature >= 0:
        entry["temperature"] = body.temperature
    if body.max_tokens > 0:
        entry["max_tokens"] = body.max_tokens
    if body.think >= 0:
        entry["think"] = body.think
    try:
        _stage_config_path().write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        return {"error": str(e)[:200]}
    return {"updated": True, "stage": body.stage, "config": config[body.stage]}


# ── 模型性能基准测试 ──

class BenchmarkRequest(BaseModel):
    models: list[str] = Field(..., description="待测模型名列表")
    backend: str = Field("ollama", description="后端: ollama | vllm | openai_compat")
    prompt: str = Field("请用一句话总结运维知识管理的核心价值。", description="测试 prompt")
    max_tokens: int = Field(100, description="生成 token 上限")
    temperature: float = Field(0.3, description="采样温度")


def _build_benchmark_client(backend: str, model_name: str):
    """按后端构建测试客户端（P0-fix: 支持 ollama/vllm/openai_compat 全后端）"""
    from app.config import get_settings
    from app.core.llm.router import _build_raw_client

    settings = get_settings()
    client = _build_raw_client(backend, settings)
    # 覆盖模型名（_build_raw_client 用全局默认模型）
    if backend == "ollama":
        client._model = model_name
    elif backend == "vllm":
        client._model = model_name
    else:  # openai_compat
        client._model = model_name
    return client


@router.post("/aiops/models/benchmark", dependencies=[Depends(verify_token)])
async def aiops_model_benchmark(body: BenchmarkRequest) -> dict:
    """模型性能基准测试——多模型对比延迟/响应质量（P0-fix: 支持全后端）

    维护人员测试候选模型（ollama/vllm/openai_compat）：响应时间、
    输出长度、是否可用、参数可调（temperature/max_tokens），
    为模型选择提供数据支撑。
    """
    from app.core.llm import ChatMessage

    valid_backends = {"ollama", "vllm", "openai_compat"}
    if body.backend not in valid_backends:
        return {"error": f"无效后端: {body.backend}，可选: {valid_backends}"}

    results = []
    for model_name in body.models[:5]:  # 最多 5 个
        entry = {"model": model_name, "backend": body.backend, "available": False}
        try:
            client = _build_benchmark_client(body.backend, model_name)
            t0 = time.monotonic()
            resp = await client.chat(
                messages=[ChatMessage(role="user", content=body.prompt)],
                max_tokens=body.max_tokens,
                temperature=body.temperature,
            )
            elapsed = round(time.monotonic() - t0, 2)
            entry.update({
                "available": bool(resp.text),
                "response_s": elapsed,
                "response_ms": int(elapsed * 1000),
                "content_len": len(resp.text or ""),
                "preview": (resp.text or "")[:120],
                "temperature": body.temperature,
                "max_tokens": body.max_tokens,
            })
        except Exception as e:
            entry["error"] = str(e)[:150]
        results.append(entry)
    return {"results": results, "tested": len(results), "backend": body.backend}


# ── 场景化模型推荐 ──

@router.get("/aiops/models/recommend", dependencies=[Depends(verify_token)])
async def aiops_model_recommend() -> dict:
    """场景化模型推荐——不同场景建议使用哪些模型

    维护人员根据场景选择模型：摘要/分类用快模型、编写/编译用强模型、
    审核用精确模型、问答用平衡模型。
    """
    from app.config import get_settings

    settings = get_settings()
    ollama_models = _probe_ollama_models(settings.ollama_base_url)

    recommendations = [
        {
            "scenario": "摘要/段落分类（高频低延迟）",
            "suggested_backend": "ollama",
            "suggested_model": "qwen2.5:3b 或 qwen3.5:9b",
            "reason": "小模型响应快，适合高频摘要与分类任务",
            "available": any("3b" in m or "7b" in m for m in ollama_models),
        },
        {
            "scenario": "知识编译/编写（高质量）",
            "suggested_backend": "ollama",
            "suggested_model": "qwen3.5:9b 或 deepseek-chat",
            "reason": "强模型保证编译质量，适合核心知识编译",
            "available": any("9b" in m or "14b" in m for m in ollama_models),
        },
        {
            "scenario": "审核校验（精确）",
            "suggested_backend": "openai_compat",
            "suggested_model": "deepseek-chat",
            "reason": "云端大模型精确度高，适合事实校验与矛盾检测",
            "available": bool(settings.openai_compat_api_key),
        },
        {
            "scenario": "问答（平衡）",
            "suggested_backend": "ollama",
            "suggested_model": "qwen3.5:9b",
            "reason": "平衡速度与质量，适合交互式问答",
            "available": any("9b" in m for m in ollama_models),
        },
        {
            "scenario": "文档生成（长文本）",
            "suggested_backend": "openai_compat",
            "suggested_model": "deepseek-chat",
            "reason": "长文本生成能力强的云端模型",
            "available": bool(settings.openai_compat_api_key),
        },
        {
            "scenario": "MoA 多模型协作（摘要+编写+审核）",
            "suggested_backend": "ollama + openai_compat",
            "suggested_model": "ollama 摘要 + openai 编写 + ollama 审核",
            "reason": "摘要用本地快模型、编写用云端强模型、审核用本地精确模型",
            "available": bool(settings.openai_compat_api_key),
        },
    ]
    return {"recommendations": recommendations, "ollama_models": ollama_models}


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

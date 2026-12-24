"""批量编译路由：一次提交多份文档，并发（限流）后台编译 + 进度查询。

设计要点：
- POST /llm-wiki/batch-compile 提交 {doc_ids: [...]}，立即返回 job_id
- 后台 asyncio 任务并发编译（semaphore 限流，避免 Ollama 过载）
- 编译在独立线程中执行（offload 阻塞段，保持事件循环响应 health 等轻量请求）
- GET /llm-wiki/batch-compile/{job_id} 查询进度
- 编译复用 WikiCompiler.compile_raw_to_wiki，与单文档编译同一流水线
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
import uuid
from typing import Any

import structlog
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import verify_token
from app.knowledge import get_wiki_compiler

logger = structlog.get_logger(__name__)
router = APIRouter()

# ── 批量编译并发度：Ollama 本地模型串行处理更稳，2 并发是上限 ──
_BATCH_CONCURRENCY = 2

# ── 线程池：编译在独立线程执行，避免阻塞事件循环 ──
_compile_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="batch-compile")

# ── 内存任务表（进程重启即清；持久化需求可后续迁移到 DB）──
_jobs: dict[str, dict[str, Any]] = {}


class BatchCompileRequest(BaseModel):
    doc_ids: list[str] = Field(..., description="待编译文档 ID 列表")
    force: bool = Field(True, description="强制重编译")


class BatchCompileItem(BaseModel):
    doc_id: str
    ok: bool = False
    pages_created: int = 0
    pages_updated: int = 0
    error: str = ""


@router.post("/llm-wiki/batch-compile", dependencies=[Depends(verify_token)])
async def batch_compile(body: BatchCompileRequest) -> dict:
    """提交批量编译任务（立即返回 job_id，后台并发处理）"""
    if not body.doc_ids:
        return {"error": "doc_ids 不能为空"}

    job_id = f"batch-{uuid.uuid4().hex[:12]}"
    _jobs[job_id] = {
        "job_id": job_id,
        "status": "queued",  # queued → running → done / partial / error
        "total": len(body.doc_ids),
        "completed": 0,
        "results": [],
        "created_at": time.time(),
    }
    # 后台任务（不阻塞响应）
    asyncio.create_task(_run_batch(job_id, body.doc_ids, body.force))
    logger.info("batch_compile_submitted", job_id=job_id, total=len(body.doc_ids))
    return {"job_id": job_id, "total": len(body.doc_ids), "status": "queued"}


@router.get("/llm-wiki/batch-compile/{job_id}", dependencies=[Depends(verify_token)])
async def batch_compile_status(job_id: str) -> dict:
    """查询批量编译任务进度"""
    job = _jobs.get(job_id)
    if not job:
        return {"error": f"任务不存在: {job_id}"}
    return job


async def _run_batch(job_id: str, doc_ids: list[str], force: bool) -> None:
    """后台并发编译（semaphore 限流，编译 offload 到线程池）"""
    job = _jobs[job_id]
    job["status"] = "running"
    semaphore = asyncio.Semaphore(_BATCH_CONCURRENCY)

    async def _compile_one(doc_id: str) -> dict:
        async with semaphore:
            t0 = time.monotonic()
            try:
                # offload 到线程池：编译内部有同步阻塞段（SQLite/大内容正则），
                # 在线程中运行独立事件循环，保持主事件循环响应 health 等轻量请求
                result = await asyncio.to_thread(_run_compile_sync, doc_id, force)
                elapsed = time.monotonic() - t0
                item = {
                    "doc_id": doc_id,
                    "ok": not result.errors,
                    "pages_created": result.pages_created,
                    "pages_updated": result.pages_updated,
                    "error": "; ".join(result.errors[:2]) if result.errors else "",
                    "elapsed_s": round(elapsed, 1),
                }
            except Exception as e:  # noqa: BLE001
                item = {
                    "doc_id": doc_id,
                    "ok": False,
                    "pages_created": 0,
                    "pages_updated": 0,
                    "error": str(e)[:200],
                    "elapsed_s": round(time.monotonic() - t0, 1),
                }
            job["results"].append(item)
            job["completed"] += 1
            logger.info(
                "batch_compile_item_done",
                job_id=job_id, doc_id=doc_id, ok=item["ok"],
                pages=item["pages_created"], elapsed=item["elapsed_s"],
            )
            return item

    await asyncio.gather(*[_compile_one(d) for d in doc_ids])

    ok_count = sum(1 for r in job["results"] if r["ok"])
    job["status"] = "done" if ok_count == len(doc_ids) else "partial"
    logger.info(
        "batch_compile_finished",
        job_id=job_id, total=job["total"], ok=ok_count,
        errors=job["total"] - ok_count,
    )


def _run_compile_sync(doc_id: str, force: bool):
    """在独立线程中运行异步编译（创建新事件循环）"""
    import asyncio as _asyncio

    async def _run():
        compiler = get_wiki_compiler()
        return await compiler.compile_raw_to_wiki(doc_id, force=force)

    return _asyncio.run(_run())

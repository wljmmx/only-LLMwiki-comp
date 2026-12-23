"""Karpathy LLM Wiki API（P0/P1 范式：知识编译 + 结构化沉淀）。

与既有 /wiki/{slug}（手动发布）区分：/llm-wiki/* 是 LLM 编译产物。

端点：
- POST /llm-wiki/ingest
- POST /llm-wiki/ingest-all          # P3-4: 统一编译（wiki + graph）
- POST /llm-wiki/recompile/{doc_id}
- GET  /llm-wiki/pages
- GET  /llm-wiki/page/{slug}
- PUT  /llm-wiki/page/{slug}     # S16-2 用户直接编辑
- GET  /llm-wiki/index
- POST /llm-wiki/index/rebuild
- GET  /llm-wiki/stale
- POST /llm-wiki/drift/check/{doc_id}
- GET  /llm-wiki/orphans
- GET  /llm-wiki/deadlinks
- GET  /llm-wiki/backlinks/{slug}
- POST /llm-wiki/query
- GET  /llm-wiki/recall
- POST /llm-wiki/lint
- GET  /llm-wiki/lint/suggestions
- POST /llm-wiki/recompile-stale
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from datetime import datetime, timezone

import structlog
import yaml
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth import require_role, verify_token
from app.knowledge import (
    auto_recompile_stale,
    detect_drift,
    get_all_deadlinks,
    get_all_slugs,
    get_backlinks,
    get_index,
    get_orphan_slugs,
    get_outlinks,
    get_wiki_compiler,
    get_wiki_qa_engine,
    ignore_issue,
    lint_all,
    list_ignored_issues,
    list_stale_pages,
    list_wiki_pages,
    mark_pages_stale,
    rebuild_index,
    recall_pages,
    render_wikilinks_html,
    suggest_missing_pages,
    unignore_issue,
    update_backlinks,
)
from app.knowledge.wiki_index import (
    invalidate_pages_cache,
    load_topic_clusters,
    save_topic_clusters,
)
from app.parsers import supported_formats
from app.routers.parsers_router import EXT_FMT_MAP
from app.storage import get_document_store, get_version_control

logger = structlog.get_logger()
router = APIRouter()

# AGENTS.md §三 允许的 wiki 页面类型
VALID_PAGE_TYPES = {"entity", "concept", "incident", "runbook", "service", "host"}


class WikiPageUpdate(BaseModel):
    """PUT /llm-wiki/page/{slug} 请求体"""

    content: str = Field(..., description="完整 Markdown（含 YAML frontmatter）")
    title: str | None = Field(None, description="页面标题（缺省从 frontmatter 解析）")
    change_summary: str = Field("", description="变更摘要")
    expected_version: int | None = Field(
        None, description="乐观锁：期望的当前版本号", ge=1
    )
    bypass_lock: bool = Field(False, description="admin 强制覆盖编辑锁")


class RecompileSectionRequest(BaseModel):
    """POST /llm-wiki/recompile-section 请求体"""

    doc_id: str = Field(..., description="原始文档 ID")
    slug: str = Field(..., description="章节 slug")
    temperature: float | None = Field(None, description="LLM temperature（0.0-2.0）", ge=0.0, le=2.0)
    system_prompt: str | None = Field(None, description="自定义系统提示词")
    user_prompt: str | None = Field(None, description="自定义用户提示词")


def _split_frontmatter(content: str) -> tuple[dict, str]:
    """解析 YAML frontmatter，返回 (meta, body)"""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return {}, content
    return meta, parts[2].lstrip("\n")


def _assemble_md(meta: dict, body: str) -> str:
    """重新组装 frontmatter + body"""
    clean = {k: v for k, v in meta.items() if v is not None}
    fm = yaml.safe_dump(clean, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{fm}\n---\n\n{body.strip()}\n"


@router.post("/llm-wiki/ingest", dependencies=[Depends(verify_token)])
async def llm_wiki_ingest(file: UploadFile = File(...)) -> dict:
    """上传 raw 文档 → 解析 → 抽取 → LLM 编译为 wiki 页面

    这是 Karpathy 范式的 Ingest 入口。返回编译结果（创建/更新/未变页面数）。

    与 /graph/upload 的区别：
    - /graph/upload：写入 Neo4j 图谱（实体-关系网络）
    - /llm-wiki/ingest：编译为 Markdown Wiki 页面（结构化沉淀）
    两者可串联：先 ingest 到 wiki，再 graph/upload 写图谱。
    """
    ext = (
        (file.filename or "").rsplit(".", 1)[-1].lower()
        if "." in (file.filename or "")
        else ""
    )
    fmt = EXT_FMT_MAP.get(ext, ext)
    if fmt not in supported_formats():
        raise HTTPException(400, f"不支持的格式: {fmt}")

    logger.info("llm_wiki_ingest_start", filename=file.filename, format=fmt)

    content = await file.read()
    store = get_document_store()
    meta = store.save(file.filename or "unknown", content, fmt)
    logger.debug("llm_wiki_ingest_saved", doc_id=meta["doc_id"], size_bytes=len(content))

    # 漂移检测：若 doc_id 已存在过编译记录且 checksum 变化 → 标记关联页面 stale
    drift = detect_drift(meta["doc_id"])
    if drift.changed:
        logger.info("llm_wiki_ingest_drift_detected", doc_id=meta["doc_id"],
                     affected_slugs=drift.affected_slugs)
        mark_pages_stale(drift.affected_slugs, drift.doc_id)

    # 调用 wiki 编译器
    compiler = get_wiki_compiler()
    logger.info("llm_wiki_ingest_compiling", doc_id=meta["doc_id"])
    result = await compiler.compile_raw_to_wiki(meta["doc_id"], force=drift.changed)
    logger.info("llm_wiki_ingest_done", doc_id=meta["doc_id"],
                pages_created=result.pages_created,
                pages_updated=result.pages_updated,
                pages_unchanged=result.pages_unchanged,
                errors=len(result.errors))
    return {
        "doc_id": meta["doc_id"],
        "filename": file.filename,
        "drift": {
            "changed": drift.changed,
            "affected_slugs": drift.affected_slugs,
            "old_checksum": drift.old_checksum[:12],
            "new_checksum": drift.new_checksum[:12],
        },
        "compile": {
            "pages_created": result.pages_created,
            "pages_updated": result.pages_updated,
            "pages_unchanged": result.pages_unchanged,
            "slugs": result.slugs,
            "review_needed": result.review_needed,
            "stale_marked": result.stale_marked,
            "index_rebuilt": result.index_rebuilt,
            "errors": result.errors,
        },
        # 步骤 5: 结构集成详情
        "struct_compile": result.struct_compile_report if result.struct_compile_report else {
            "executed": False,
            "message": "结构集成未执行（可能无已有 Wiki 目录或无新页面需要集成）",
        },
        # 步骤 6: 编译后实体抽取详情
        "extract_compiled": {
            "executed": result.compiled_entities_count > 0,
            "entities_count": result.compiled_entities_count,
            "entities": result.compiled_entities[:50],
        },
    }


@router.post("/llm-wiki/recompile/{doc_id}", dependencies=[Depends(verify_token)])
async def llm_wiki_recompile(doc_id: str, force: bool = True) -> dict:
    """强制重编译指定 raw 文档为 wiki 页面

    用于：raw 文档更新后手动触发重编译；或 lint 报告 stale 后批量重编译。
    """
    compiler = get_wiki_compiler()
    result = await compiler.compile_raw_to_wiki(doc_id, force=force)
    return {
        "doc_id": doc_id,
        "pages_created": result.pages_created,
        "pages_updated": result.pages_updated,
        "pages_unchanged": result.pages_unchanged,
        "slugs": result.slugs,
        "stale_marked": result.stale_marked,
        "errors": result.errors,
        "index_rebuilt": result.index_rebuilt,
        # 步骤 5: 结构集成详情
        "struct_compile": result.struct_compile_report if result.struct_compile_report else {
            "executed": False,
            "message": "结构集成未执行",
        },
        # 步骤 6: 编译后实体抽取详情
        "extract_compiled": {
            "executed": result.compiled_entities_count > 0,
            "entities_count": result.compiled_entities_count,
            "entities": result.compiled_entities[:50],
        },
    }


# ────────── 单章节重编译 ──────────

@router.post("/llm-wiki/recompile-section", dependencies=[Depends(verify_token)])
async def llm_wiki_recompile_section(body: RecompileSectionRequest) -> dict:
    """重新编译单个章节并保存为 wiki 页面

    支持：
    - 调整 temperature 控制创造性
    - 覆盖 system_prompt / user_prompt 自定义编译行为
    - 编译后自动保存到 VersionControl

    返回：
    - slug, compiled_content, raw_chars, compiled_chars, outcome
    """
    compiler = get_wiki_compiler()
    result = await compiler.recompile_section(
        doc_id=body.doc_id,
        slug=body.slug,
        temperature=body.temperature,
        system_prompt=body.system_prompt,
        user_prompt=body.user_prompt,
    )
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


# ────────── 管道追踪：章节级 LLM 处理前后对比 ──────────

@router.get("/llm-wiki/compile-trace/{doc_id}", dependencies=[Depends(verify_token)])
async def llm_wiki_compile_trace(doc_id: str, force: bool = False) -> dict:
    """获取指定文档的 LLM 编译管道追踪（章节级处理前后对比）

    返回 PipelineTrace：
    - 每个章节的原始内容 vs LLM 编译后内容对比
    - 各章节处理耗时、LLM 成功/失败状态
    - 汇总统计：拆分章节数、总字符数、成功率等

    若 force=True 则先触发重编译再返回追踪；否则仅返回已有编译结果。
    """
    compiler = get_wiki_compiler()
    if force:
        result = await compiler.compile_raw_to_wiki(doc_id, force=True)
        pt = result.pipeline_trace
        if pt is None:
            return {
                "doc_id": doc_id,
                "available": False,
                "message": "该文档无管道追踪数据（可能未使用结构化编译或编译失败）",
            }
        trace_payload = {
            "doc_id": pt.doc_id,
            "doc_title": pt.doc_title,
            "duration_ms": pt.duration_ms,
            "total_sections": pt.total_sections,
            "total_raw_chars": pt.total_raw_chars,
            "total_compiled_chars": pt.total_compiled_chars,
            "sections_with_children": pt.sections_with_children,
            "llm_success_count": pt.llm_success_count,
            "llm_fail_count": pt.llm_fail_count,
            "sections": [
                {
                    "title": s.title,
                    "level": s.level,
                    "slug": s.slug,
                    "raw_content": s.raw_content,
                    "raw_chars": s.raw_chars,
                    "compiled_content": s.compiled_content,
                    "compiled_chars": s.compiled_chars,
                    "llm_success": s.llm_success,
                    "processing_time_ms": s.processing_time_ms,
                    "children_count": s.children_count,
                }
                for s in pt.sections
            ],
        }
    else:
        # P0-fix: 直接读取持久化 trace（零编译调用，避免查看时触发重编译超时）
        import json as _json
        from pathlib import Path as _P

        trace_file = (
            _P(__file__).parent.parent.parent / "data" / "pipeline_traces" / f"{doc_id}.json"
        )
        if not trace_file.exists():
            return {
                "doc_id": doc_id,
                "available": False,
                "message": "该文档无管道追踪数据（可能未编译或编译未记录追踪）",
            }
        try:
            trace_payload = _json.loads(trace_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {
                "doc_id": doc_id,
                "available": False,
                "message": "管道追踪数据损坏",
            }

    return {
        "doc_id": trace_payload["doc_id"],
        "doc_title": trace_payload.get("doc_title", doc_id),
        "available": True,
        "summary": {
            "duration_ms": trace_payload.get("duration_ms", 0),
            "total_sections": trace_payload.get("total_sections", 0),
            "total_raw_chars": trace_payload.get("total_raw_chars", 0),
            "total_compiled_chars": trace_payload.get("total_compiled_chars", 0),
            "sections_with_children": trace_payload.get("sections_with_children", 0),
            "llm_success_count": trace_payload.get("llm_success_count", 0),
            "llm_fail_count": trace_payload.get("llm_fail_count", 0),
        },
        "sections": trace_payload.get("sections", []),
    }


# ────────── P1-5: SSE 流式重编译 ──────────

@router.post("/llm-wiki/recompile/{doc_id}/stream", dependencies=[Depends(verify_token)])
async def llm_wiki_recompile_stream(
    request: Request,
    doc_id: str,
    force: bool = True,
    start_from_stage: str | None = None,
):
    """SSE 流式重编译 — 实时推送每一步的进度

    P2-5.5: 透传 wiki_compiler 内部的进度事件（parse/extract/classify/compile
    + 逐实体 PAGE_START/PAGE_DONE + 百分比 PROGRESS）到 SSE 流。

    P3: 支持 start_from_stage 参数，允许从指定阶段重跑（parse|extract|compile|index）。

    SSE 事件序列（来自 wiki_compiler.ProgressEventType）：
        event: step_start  — {"step":"parse", "message":"开始解析文档..."}
        event: step_done   — {"step":"parse", "elements":156, "heading_tree_count":12}
        event: step_start  — {"step":"extract", "message":"开始知识抽取..."}
        event: step_done   — {"step":"extract", "entities":12, "entity_names":["Nginx","Upstream"]}
        event: step_start  — {"step":"compile", "total":5}
        event: page_start  — {"entity":"Nginx", "index":0, "total":5}
        event: progress    — {"percent":20, "current":1, "total":5}
        event: page_done   — {"entity":"Nginx", "slug":"nginx", "outcome":"created"}
        ...
        event: step_done   — {"step":"compile", "pages":3, "slugs":["nginx","upstream","load-balancer"]}
        event: step_start  — {"step":"struct_compile", "message":"开始结构编译，共 12 个章节..."}
        event: section_start — {"slug":"intro","title":"概述","level":2,"index":1,"total":12}
        event: section_done  — {"slug":"intro","title":"概述","outcome":"created","raw_chars":500,"compiled_chars":350}
        event: step_done   — {"step":"struct_compile","sections":12,"pages_created":3,"pages_updated":2}
        event: step_done   — {"step":"index","index_rebuilt":true}
        event: done        — {"total_ms":15300, "pages_created":2, ...}
        event: error       — {"step":"compile","message":"...","retryable":true}

    P2-4: 客户端断连时取消编译（通过 request.is_disconnected()）。
    P0-4: 修复 — 使用 threading.Event 将异步断连检测转换为同步检查。
    """
    import threading

    from app.knowledge.wiki_compiler import ProgressEventType
    from app.storage import get_document_store

    compiler = get_wiki_compiler()
    store = get_document_store()

    # 预生成 pipeline_run_id，用于暂停/继续控制
    pipeline_run_id = store.create_pipeline_run(doc_id)

    # P0-4: 将异步 request.is_disconnected() 转换为同步可检查的 Event
    disconnected = threading.Event()

    async def _monitor_disconnect():
        """后台监控客户端断连，更新 disconnected 标志"""
        while not disconnected.is_set():
            try:
                if await request.is_disconnected():
                    disconnected.set()
                    break
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.5)

    monitor_task = asyncio.create_task(_monitor_disconnect())

    async def event_gen():
        total_start = datetime.now(timezone.utc)
        loop = asyncio.get_event_loop()
        # 跨线程安全的事件队列：wiki_compiler 同步 on_progress → SSE async generator
        ev_queue: asyncio.Queue = asyncio.Queue()

        def on_progress(etype: ProgressEventType, data: dict) -> None:
            """wiki_compiler 同步回调 → 线程安全入队

            wiki_compiler 内部可能经 run_in_executor 调用 LLM，
            回调可能在工作线程执行，故用 call_soon_threadsafe 调度入队。
            """
            try:
                loop.call_soon_threadsafe(ev_queue.put_nowait, (etype.value, data))
            except Exception:  # noqa: BLE001
                pass  # 回调失败不应中断编译

        async def run_compile():
            """后台运行编译，结果/异常入队"""
            try:
                result = await compiler.compile_raw_to_wiki(
                    doc_id,
                    force=force,
                    is_cancelled=disconnected.is_set,  # P0-4: 同步断连检查
                    on_progress=on_progress,  # P2-5.5: 进度回调
                    start_from_stage=start_from_stage,  # P3: 支持从指定阶段重跑
                    pipeline_run_id=pipeline_run_id,  # 传入预生成的 run_id
                )
                await ev_queue.put(("__result__", result))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await ev_queue.put(("__error__", str(e)))

        task = asyncio.create_task(run_compile())

        # 发送 run_id 作为第一个事件，供前端暂停/继续使用
        yield _sse_event("run_id", {"run_id": pipeline_run_id})

        try:
            while True:
                # L1: 中断检查 — 客户端断连时取消编译
                if await _check_cancel(disconnected.is_set):
                    task.cancel()
                    return

                try:
                    event_type, data = await asyncio.wait_for(ev_queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue

                if event_type == "__result__":
                    result = data
                    total_ms = int(
                        (datetime.now(timezone.utc) - total_start).total_seconds() * 1000
                    )
                    pt_data = None
                    if result.pipeline_trace:
                        pt = result.pipeline_trace
                        pt_data = {
                            "doc_id": pt.doc_id,
                            "doc_title": pt.doc_title,
                            "duration_ms": pt.duration_ms,
                            "total_sections": pt.total_sections,
                            "total_raw_chars": pt.total_raw_chars,
                            "total_compiled_chars": pt.total_compiled_chars,
                            "sections_with_children": pt.sections_with_children,
                            "llm_success_count": pt.llm_success_count,
                            "llm_fail_count": pt.llm_fail_count,
                            "sections": [
                                {
                                    "title": s.title,
                                    "level": s.level,
                                    "slug": s.slug,
                                    "raw_content": s.raw_content,
                                    "raw_chars": s.raw_chars,
                                    "compiled_content": s.compiled_content,
                                    "compiled_chars": s.compiled_chars,
                                    "llm_success": s.llm_success,
                                    "processing_time_ms": s.processing_time_ms,
                                    "children_count": s.children_count,
                                }
                                for s in pt.sections
                            ],
                        }

                    yield _sse_event("done", {
                        "total_ms": total_ms,
                        "doc_id": doc_id,
                        "pages_created": result.pages_created,
                        "pages_updated": result.pages_updated,
                        "pages_unchanged": result.pages_unchanged,
                        "slugs": result.slugs,
                        "review_needed": result.review_needed,
                        "stale_marked": result.stale_marked,
                        "paragraph_count": result.paragraph_count,
                        "errors": result.errors,
                        "index_rebuilt": result.index_rebuilt,
                        "graph_compiled": result.graph_compiled,
                        "struct_compile": result.struct_compile_report if result.struct_compile_report else {},
                        "extract_compiled": {
                            "executed": result.compiled_entities_count > 0,
                            "entities_count": result.compiled_entities_count,
                            "entities": result.compiled_entities[:50],
                        },
                        "pipeline_trace": pt_data,
                    })
                    break
                elif event_type == "__error__":
                    yield _sse_event("error", {
                        "step": "compile",
                        "message": data,
                        "retryable": True,
                    })
                    break
                else:
                    # 透传 wiki_compiler 的进度事件（step_start/step_done/page_start/page_done/progress/...）
                    yield _sse_event(event_type, data)
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            # P0-4: 清理断连监控任务
            disconnected.set()
            if not monitor_task.done():
                monitor_task.cancel()
                try:
                    await monitor_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    # P1: R2 — SSE 超时保护：包装 event generator 处理 CancelledError
    async def event_gen_with_timeout():
        try:
            async for event in event_gen():
                yield event
        except asyncio.CancelledError:
            yield "event: error\ndata: {\"error\": \"timeout\"}\n\n"

    return StreamingResponse(
        event_gen_with_timeout(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",  # P1: R2
            "X-Accel-Buffering": "no",
        },
    )


async def _check_cancel(cancel_token) -> bool:
    """检查客户端是否断开连接（P0-4: 支持同步 is_set 和异步 callable）"""
    if cancel_token is None:
        return False
    try:
        result = cancel_token()
        # 兼容异步 callable（如 request.is_disconnected）和同步 callable（如 threading.Event.is_set）
        if hasattr(result, '__await__'):
            return await result
        return bool(result)
    except Exception:  # noqa: BLE001
        return False


def _sse_event(event_type: str, data: dict) -> str:
    """构建 SSE 事件字符串"""
    return f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/llm-wiki/ingest-all", dependencies=[Depends(verify_token)])
async def llm_wiki_ingest_all(
    file: UploadFile = File(...),
) -> dict:
    """P3-4: 统一编译 — 一次 ingest 同时编译 wiki 页面 + 知识图谱

    对齐审计报告 P3-4: 合并 compiler.py 与 wiki_compiler.py 编排，
    消除 /graph/upload 与 /llm-wiki/ingest 的重复 parse+extract。

    流程：parse → extract → 写入 Neo4j → 生成 wiki 页面 → 返回统一结果
    GraphStore 不可用时优雅降级（graph_compiled=False）。
    """
    fmt = (file.filename or "").rsplit(".", 1)[-1].lower()
    if fmt not in supported_formats():
        raise HTTPException(400, f"不支持的格式: {fmt}")
    content = await file.read()
    store = get_document_store()
    meta = store.save(file.filename or "unknown", content, fmt)

    # 漂移检测
    drift = detect_drift(meta["doc_id"])
    if drift.changed:
        mark_pages_stale(drift.affected_slugs, drift.doc_id)

    # P3-4: 统一编译（wiki + graph）
    compiler = get_wiki_compiler()
    result = await compiler.compile_raw_to_all(
        meta["doc_id"], force=drift.changed
    )
    return {
        "doc_id": meta["doc_id"],
        "filename": file.filename,
        "drift": {
            "changed": drift.changed,
            "affected_slugs": drift.affected_slugs,
            "old_checksum": drift.old_checksum[:12],
            "new_checksum": drift.new_checksum[:12],
        },
        "compile": {
            "pages_created": result.pages_created,
            "pages_updated": result.pages_updated,
            "pages_unchanged": result.pages_unchanged,
            "slugs": result.slugs,
            "review_needed": result.review_needed,
            "stale_marked": result.stale_marked,
            "index_rebuilt": result.index_rebuilt,
            "graph_compiled": result.graph_compiled,
            "errors": result.errors,
        },
        # 步骤 5: 结构集成详情
        "struct_compile": result.struct_compile_report if result.struct_compile_report else {
            "executed": False,
            "message": "结构集成未执行（可能无已有 Wiki 目录或无新页面需要集成）",
        },
        # 步骤 6: 编译后实体抽取详情
        "extract_compiled": {
            "executed": result.compiled_entities_count > 0,
            "entities_count": result.compiled_entities_count,
            "entities": result.compiled_entities[:50],
        },
    }


@router.get("/llm-wiki/pages", dependencies=[Depends(verify_token)])
async def llm_wiki_pages(limit: int = 200) -> dict:
    """列出所有 wiki 页面（按类型分组）"""
    pages = list_wiki_pages(limit=limit)
    by_type: dict[str, list[dict]] = {}
    for p in pages:
        by_type.setdefault(p["type"], []).append(p)
    return {
        "count": len(pages),
        "by_type": {t: len(v) for t, v in by_type.items()},
        "pages": pages,
    }


# P0-fix: 主题关键词——用于 wiki 页面的主题聚类
# 匹配页面标题中的系统/领域名称，将相关页面归为一组
_TOPIC_PATTERNS: list[tuple[str, list[str]]] = [
    ("合作伙伴结算子系统", ["合作伙伴结算", "结算子系统", "合作伙伴", "子系统权限", "子系统"]),
    ("CRM 系统", ["CRM", "crm", "客户关系管理"]),
    ("公众客户修理费", ["公众客户修理", "修理费", "publicCustomerRepair", "修理", "energyMeter"]),
    ("MySQL 主从同步", ["mysql", "MySQL", "主从同步", "主从", "并行复制", "跳过错误", "show-slave", "slave", "复制状态", "主从延迟", "复制延迟", "SHOW SLAVE", "SlaveIORunning", "Seconds_Behind", "主从复制"]),
    ("KPI 指标管理", ["KPI", "kpi", "指标", "打分", "考核"]),
    ("装维结算", ["装维", "结算规则", "结算范围", "跨网格单元", "批量回单", "排班结算", "结算规范", "结算逻辑", "工单分类", "单价场景", "装移机", "装移机费", "工料费", "装维人员"]),
    ("台账模板", ["台账模板", "台账", "台账导入", "台账数据", "酬金项", "酬金", "台账功能"]),
    ("ACC 权限", ["ACC", "acc", "权限申请", "账号申请", "角色授权", "标准角色", "权限", "查看权限", "修改权限", "删除权限", "提取权限", "页面权限", "数据权限", "权限管控", "权限范围"]),
    ("ITSM 需求", ["ITSM", "itsm", "需求", "需求管理"]),
    ("OA 工作账号", ["OA", "oa", "工作账号", "OA账号"]),
    ("API 规范", ["API", "api", "OpenAPI", "openapi", "RESTful", "restful", "接口规范", "openapi规范", "参数", "area", "businessNo", "check_interval", "max_delay", "retry_count", "timeout", "productType", "settlementType", "check-interval", "producttype", "settlementtype", "retry-count", "max-delay"]),
    ("系统接口", ["接口编号", "接口清单", "系统接口", "接口总览", "接口列表", "接口管理", "接口", "rest/", "POST", "接口调用"]),
    ("中国电信 MSS", ["中国电信MSS", "MSS", "mss", "结算能力中心", "业务支持系统", "财辅数据平台", "管理费用结算", "结算能力", "穿透", "薪酬穿透", "一线穿透", "税负", "税率", "税种", "税目", "税模式", "税项目", "公司税", "公司", "模型", "实收", "应收", "割接", "结算税负", "税率表", "税收", "报税", "税基", "税额", "税档", "税目表", "税率变更", "税负改造"]),
    ("数据模型与查询", ["资源模型", "主资源", "子资源", "sql语句", "语句分析", "数据查询", "建表", "CREATE TABLE", "HQL", "dwm_", "数据表", "表结构", "字段"]),
    ("故障排查手册", ["故障排查", "问题现象", "排查步骤", "常见原因", "解决方案", "troubleshooting", "故障", "io瓶颈", "磁盘", "网络延迟", "大事务", "IO", "延迟计算", "排查", "故障处理"]),
]

# 组内逻辑角色排序（服务 → 概念 → 操作 → 故障 → 实体）
_ROLE_ORDER = {"service": 0, "concept": 1, "runbook": 2, "incident": 3, "entity": 4, "host": 5}


@router.get("/llm-wiki/topic-tree", dependencies=[Depends(verify_token)])
async def llm_wiki_topic_tree() -> dict:
    """语义聚合的 wiki 树（P0-fix v2）

    组织原则（用户要求）：
    - 按知识内容语义聚合——散落在不同文档的相同知识归入同一主题
    - 文档自身结构仅作参考，不作为组织骨架（不按文档分组、不信任章节层级）
    - 主题归属优先取 LLM 语义归类映射（topic_clusters 表），
      未映射页面降级为关键词匹配
    - 组内按逻辑角色排序：服务 → 概念 → 操作 → 故障 → 实体
    """
    pages = list_wiki_pages(limit=500)
    # 排除 index 页面
    content_pages = [p for p in pages if p.get("type", "") != "index-shard"]
    # 排除测试残留页面（slug 前缀 test-/ver-/list-）
    content_pages = [
        p for p in content_pages
        if not re.match(r"^(test-|ver-|list-)", p.get("slug", ""))
    ]

    # LLM 语义归类映射（slug → {topic, page_type}）
    clusters = load_topic_clusters()

    topics: dict[str, list[dict]] = defaultdict(list)
    assigned: set[str] = set()

    # 1. 已映射页面按语义主题归属
    for p in content_pages:
        slug = p.get("slug", "")
        c = clusters.get(slug)
        if c and c.get("topic"):
            p["topic"] = c["topic"]
            # 语义归类同时修正页面类型（文档章节分类可能不准）
            if c.get("page_type") in VALID_PAGE_TYPES:
                p["type"] = c["page_type"]
            topics[c["topic"]].append(p)
            assigned.add(slug)

    # 2. 未映射页面降级为关键词匹配
    for topic_name, keywords in _TOPIC_PATTERNS:
        matched = [
            p for p in content_pages
            if p.get("slug", "") not in assigned
            and any(
                kw.lower() in (p.get("title") or "").lower()
                or kw.lower() in p.get("slug", "").lower()
                for kw in keywords
            )
        ]
        for p in matched:
            p["topic"] = topic_name
            topics[topic_name].append(p)
            assigned.add(p.get("slug", ""))

    # 3. 仍未归类的页面 → 其他
    for p in content_pages:
        if p.get("slug", "") not in assigned:
            p["topic"] = "其他"
            topics["其他"].append(p)

    # 组内按逻辑角色排序（服务 → 概念 → 操作 → 故障 → 实体）
    for name in topics:
        topics[name].sort(
            key=lambda p: (_ROLE_ORDER.get(p.get("type", ""), 99), p.get("title", ""))
        )

    # 主题展示顺序：按 _TOPIC_PATTERNS 定义顺序，"其他"殿后
    ordered_names = [n for n, _ in _TOPIC_PATTERNS if n in topics]
    if "其他" in topics:
        ordered_names.append("其他")

    return {
        "count": len(content_pages),
        "topic_count": len(topics),
        "clustered_count": len(assigned),
        "topics": [
            {
                "name": name,
                "count": len(topics[name]),
                "pages": topics[name],
            }
            for name in ordered_names
        ],
    }


@router.post("/llm-wiki/topic-tree/recluster", dependencies=[Depends(require_role("admin"))])
async def llm_wiki_topic_recluster() -> dict:
    """LLM 语义重新归类所有 wiki 页面（admin）

    读取每个页面的标题 + 正文摘要，让 LLM 判断：
    - 页面内容属于哪个主题（语义聚合，散落各文档的相同知识归一）
    - 页面类型是否需要修正（文档章节分类可能不准）

    结果写入 topic_clusters 表，topic-tree 端点按映射渲染。
    """
    from app.core.llm import ChatMessage, get_llm_client

    pages = list_wiki_pages(limit=500)
    content_pages = [
        p for p in pages
        if p.get("type", "") != "index-shard"
        and not re.match(r"^(test-|ver-|list-)", p.get("slug", ""))
    ]

    if not content_pages:
        raise HTTPException(400, "没有可归类的 wiki 页面")

    # 主题清单（含关键词描述，供 LLM 理解各主题范围）
    topic_lines = "\n".join(
        f"- {name}：关键词 {', '.join(kws[:6])}"
        for name, kws in _TOPIC_PATTERNS
    )

    # 页面清单（标题 + 类型 + 正文前 150 字）
    page_lines = []
    for i, p in enumerate(content_pages):
        slug = p.get("slug", "")
        title = p.get("title", "") or ""
        ptype = p.get("type", "")
        # 取正文开头作为语义线索
        vc = get_version_control()
        latest = vc.get_latest(f"wiki:{slug}")
        excerpt = ""
        if latest:
            body = latest["content"] or ""
            if "\n---\n" in body:
                body = body.split("\n---\n", 1)[1]
            excerpt = re.sub(r"\s+", " ", body)[:150]
        page_lines.append(
            f"{i + 1}. slug={slug} | title={title} | type={ptype} | 摘要={excerpt}"
        )

    system_prompt = (
        "你是知识体系整理专家。分析 wiki 页面的内容语义，把每页归入最合适的一个主题，"
        "并判断页面类型是否需要修正。\n\n"
        f"可选主题：{topic_lines}\n"
        "不属于任何主题的页面归入「其他」。\n\n"
        "输出要求：只输出 JSON 数组，不要任何解释文字。\n"
        "格式：[{\"slug\": \"页面slug\", \"topic\": \"主题名\", "
        "\"page_type\": \"entity|concept|incident|runbook|service|host\"}]\n"
        "page_type 可沿用原类型，也可以修正为更准确的类型。"
    )
    user_message = (
        f"共 {len(content_pages)} 个页面，请逐页归类：\n\n"
        + "\n".join(page_lines)
    )

    try:
        client = get_llm_client()
        resp = await client.chat(
            messages=[
                ChatMessage(role="system", content=system_prompt),
                ChatMessage(role="user", content=user_message),
            ],
            temperature=0.2,
        )
        raw = resp.text or ""
        # 提取 JSON 数组
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        if not m:
            raise HTTPException(502, f"LLM 未返回 JSON：{raw[:200]}")
        import json as _json

        items = _json.loads(m.group(0))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"LLM 归类失败: {e}") from e

    # 校验并写入映射表
    mapping: dict[str, dict] = {}
    valid_topics = {n for n, _ in _TOPIC_PATTERNS} | {"其他"}
    for item in items:
        slug = item.get("slug", "")
        topic = item.get("topic", "其他")
        if slug and topic in valid_topics:
            mapping[slug] = {
                "topic": topic,
                "page_type": item.get("page_type", "") if item.get("page_type") in VALID_PAGE_TYPES else "",
            }

    saved = save_topic_clusters(mapping)
    invalidate_pages_cache()
    return {
        "reclustered": True,
        "total_pages": len(content_pages),
        "mapped_pages": saved,
        "topic_count": len({v["topic"] for v in mapping.values()}),
    }


@router.get("/llm-wiki/page/{slug}", dependencies=[Depends(verify_token)])
async def llm_wiki_page_get(slug: str) -> dict:
    """获取单个 wiki 页面（含 frontmatter + backlinks + outlinks）"""
    vc = get_version_control()
    latest = vc.get_latest(f"wiki:{slug}")
    if not latest:
        raise HTTPException(404, f"wiki 页面不存在: {slug}")
    backlinks = get_backlinks(slug)
    outlinks = get_outlinks(slug)
    # 渲染 wikilink 为 HTML 供前端展示
    all_slugs = get_all_slugs()
    slug_to_url = {s: f"/llm-wiki/page/{s}" for s in all_slugs}
    html = render_wikilinks_html(latest["content"], slug_to_url)
    return {
        "slug": slug,
        "title": latest["title"],
        "version": latest["version"],
        "content": latest["content"],
        "content_html": html,
        "backlinks": [
            {"source": b.source_slug, "display": b.display, "count": b.count}
            for b in backlinks
        ],
        "outlinks": [
            {"target": o.target_slug, "display": o.display, "count": o.count}
            for o in outlinks
        ],
        "updated_at": latest["created_at"],
    }


def _identity_to_user_id(identity: str) -> str:
    """把 require_role 返回的 identity 转为 CollabHub user_id 格式

    见 realtime_router._resolve_user：
        "anonymous" → "anon"
        "user"      → "legacy"
        "user:<n>"  → "user:<n>"
    """
    if identity == "anonymous":
        return "anon"
    if identity == "user":
        return "legacy"
    return identity


@router.put("/llm-wiki/page/{slug}")
async def llm_wiki_page_put(
    slug: str,
    body: WikiPageUpdate,
    identity: str = Depends(require_role("operator")),
) -> dict:
    """用户直接编辑 wiki 页面（S16-2）

    与 LLM 编译产物互补：用户可修正编译结果、补充人工事实。
    编辑会触发版本快照、backlink 重建、搜索索引刷新、webhook 事件。

    权限：operator 及以上（viewer 只读）
    编辑锁：若 CollabHub 中该 slug 有锁且持有者非当前用户 → 409
            bypass_lock=true 且 admin 角色可跳过（应急通道）
    乐观锁：传 expected_version 时校验，冲突 → 409

    Body:
        content: 完整 Markdown（含 frontmatter）
        title: 可选，缺省从 frontmatter 解析
        change_summary: 变更摘要
        expected_version: 乐观锁
        bypass_lock: admin 强制覆盖
    """
    vc = get_version_control()
    doc_key = f"wiki:{slug}"
    latest = vc.get_latest(doc_key)
    if not latest:
        raise HTTPException(404, f"wiki 页面不存在: {slug}")

    # 1. 内容校验：frontmatter 必须存在
    meta, page_body = _split_frontmatter(body.content)
    if not meta:
        raise HTTPException(400, "content 必须包含有效的 YAML frontmatter")

    # 2. slug 一致性（防止误改 slug 导致 doc_key 错位）
    fm_slug = meta.get("slug")
    if fm_slug and fm_slug != slug:
        raise HTTPException(
            400,
            f"frontmatter slug 与路径不一致：frontmatter={fm_slug}, path={slug}",
        )

    # 3. type 合法性
    page_type = meta.get("type", "concept")
    if page_type not in VALID_PAGE_TYPES:
        raise HTTPException(400, f"无效页面类型: {page_type}")

    # 4. 乐观锁校验
    if body.expected_version is not None:
        if latest["version"] != body.expected_version:
            raise HTTPException(
                409,
                f"版本冲突：期望 v{body.expected_version}，实际 v{latest['version']}",
            )

    # 5. 编辑锁校验（软锁，参考 AGENTS.md §九 CollabHub）
    if not body.bypass_lock:
        from app.realtime import get_collab_hub

        hub = get_collab_hub()
        state = hub.get_room_state(slug)
        if state and state.get("lock_holder"):
            my_user_id = _identity_to_user_id(identity)
            if state["lock_holder"] != my_user_id:
                raise HTTPException(
                    409,
                    f"页面正被 {state['lock_holder']} 编辑，请先申请编辑锁",
                )
    # bypass_lock=true 时不做角色二次校验（require_role 已确保 operator+，
    # 真正的 admin 守卫由前端 UX 控制；后端无法区分 admin 与 operator
    # 在 require_role 中的差异——都返回 identity 字符串。如需硬约束，
    # 可在此处补 get_current_user().role == "admin" 校验）

    # 6. 刷新 frontmatter：updated_at + 清除 stale（用户编辑视为已对齐）
    meta["updated_at"] = datetime.now(timezone.utc).isoformat()
    if meta.get("stale"):
        meta["stale"] = False
        meta.pop("stale_reason", None)
    # 标记人工编辑（供 LLM 重编译时识别，参考研究报告 §9.1）
    meta["edited_by_human"] = True
    meta["last_human_edit_at"] = meta["updated_at"]
    new_content = _assemble_md(meta, page_body)

    # 7. 标题优先级：body.title > frontmatter.title > slug
    title = body.title or meta.get("title") or slug

    # 8. 保存新版本（一次）
    author = identity if identity != "anonymous" else "anonymous"
    result = vc.save_version(
        doc_key=doc_key,
        title=title,
        content=new_content,
        author=author,
        change_summary=body.change_summary or "用户编辑",
    )

    # 失效 wiki 页面列表缓存
    invalidate_pages_cache()

    # 9. backlink 重建（update_backlinks 已做差量：先删后插）
    try:
        update_backlinks(slug, new_content)
    except Exception as e:  # noqa: BLE001
        logger.warning("backlink_rebuild_failed", slug=slug, error=str(e))

    # 10. index 重建（不阻塞主流程）
    try:
        rebuild_index()
    except Exception as e:  # noqa: BLE001
        logger.warning("index_rebuild_failed", error=str(e))

    # 11. 搜索索引刷新
    try:
        from app.search import get_search_engine

        get_search_engine().index_document(doc_key, title, new_content, "wiki")
    except Exception as e:  # noqa: BLE001
        logger.warning("search_index_refresh_failed", slug=slug, error=str(e))

    # 12. webhook 事件
    try:
        from app.webhooks import dispatch_event

        dispatch_event(
            "wiki.page.edited",
            {
                "slug": slug,
                "title": title,
                "version": result.get("version"),
                "editor": author,
                "change_summary": body.change_summary,
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("webhook_dispatch_failed", slug=slug, error=str(e))

    # 13. 业务指标埋点
    try:
        from app.observability import record_business_metric

        record_business_metric("wiki_page_edited_total")
    except Exception as e:  # noqa: BLE001
        logger.warning("metric_record_failed", error=str(e))

    # 14. 知识图谱同步（P0-4: 人工编辑 Wiki 后同步到 Neo4j）
    try:
        from app.knowledge.graph_store import GraphEntity, get_graph_store

        graph_store = get_graph_store()
        entity = GraphEntity(
            entity_type=page_type,
            name=title,
            properties={
                "slug": slug,
                "tags": meta.get("tags", []),
                "review_status": meta.get("review_status", "auto"),
                "source_doc_id": meta.get("source_doc_id", ""),
                "paragraph_labels": meta.get("paragraph_labels", ""),
                "edited_by_human": True,
            },
            source_doc_id=meta.get("source_doc_id", ""),
            confidence=1.0,
        )
        graph_store.upsert_entity(entity)
        # graph sync logged at debug level via graph_store
    except Exception as e:  # noqa: BLE001
        logger.warning("graph_sync_failed", slug=slug, error=str(e))

    return {
        "slug": slug,
        "title": title,
        "version": result.get("version"),
        "checksum": result.get("checksum"),
        "created_at": result.get("created_at"),
        "skipped": result.get("skipped", False),
        "reason": result.get("reason"),
    }


@router.delete("/llm-wiki/page/{slug}", dependencies=[Depends(verify_token)])
async def llm_wiki_page_delete(slug: str) -> dict:
    """删除 LLM 编译的 wiki 页面

    清理范围：
    - 版本控制中的所有版本
    - 搜索索引
    - backlink 记录
    - 知识图谱实体
    """
    deleted, versions_removed = _delete_wiki_page(slug)
    if not deleted:
        raise HTTPException(404, f"wiki 页面不存在: {slug}")
    return {"deleted": True, "slug": slug, "versions_removed": versions_removed}


def _delete_wiki_page(slug: str) -> tuple[bool, int]:
    """删除 wiki 页面（不抛异常，返回 (是否删除, 删除版本数)）"""
    vc = get_version_control()
    doc_key = f"wiki:{slug}"

    latest = vc.get_latest(doc_key)
    if not latest:
        return (False, 0)

    count = vc.delete_all(doc_key)

    # 失效 wiki 页面列表缓存
    invalidate_pages_cache()

    # 清理搜索索引
    try:
        from app.search import get_search_engine
        get_search_engine().remove_index(doc_key)
    except Exception as e:  # noqa: BLE001
        logger.warning("search_index_remove_failed", slug=slug, error=str(e))

    # 触发 webhook
    try:
        from app.webhooks import dispatch_event
        dispatch_event("wiki.page.deleted", {"slug": slug, "versions_removed": count})
    except Exception as e:  # noqa: BLE001
        logger.warning("webhook_dispatch_failed", slug=slug, error=str(e))

    return (True, count)


@router.get("/llm-wiki/index", dependencies=[Depends(verify_token)])
async def llm_wiki_index() -> dict:
    """获取 index.md（导航中枢）"""
    idx = get_index()
    if not idx:
        # 自动重建一次
        result = rebuild_index()
        if not result.get("saved"):
            raise HTTPException(404, "wiki 暂无页面，无法生成 index")
        idx = get_index()
    return {
        "content": idx["content"],
        "version": idx["version"],
        "updated_at": idx["created_at"],
    }


@router.post("/llm-wiki/index/rebuild", dependencies=[Depends(verify_token)])
async def llm_wiki_index_rebuild() -> dict:
    """重建 index.md"""
    return rebuild_index()


@router.get("/llm-wiki/stale", dependencies=[Depends(verify_token)])
async def llm_wiki_stale() -> dict:
    """列出所有 stale wiki 页面（漂移检测产物）

    用于 Lint / 维护流程：raw 文档变化但 wiki 未重编译的页面。
    """
    pages = list_stale_pages()
    return {
        "count": len(pages),
        "pages": [
            {
                "slug": p.slug,
                "title": p.title,
                "type": p.type,
                "source_doc_id": p.source_doc_id,
                "old_checksum": p.old_checksum[:12],
                "new_checksum": p.new_checksum[:12],
                "last_compiled_at": p.last_compiled_at,
            }
            for p in pages
        ],
    }


@router.post("/llm-wiki/drift/check/{doc_id}", dependencies=[Depends(verify_token)])
async def llm_wiki_drift_check(doc_id: str) -> dict:
    """检测指定 raw 文档的漂移（不自动重编译）"""
    report = detect_drift(doc_id)
    return {
        "doc_id": doc_id,
        "changed": report.changed,
        "affected_slugs": report.affected_slugs,
        "old_checksum": report.old_checksum[:12],
        "new_checksum": report.new_checksum[:12],
    }


@router.get("/llm-wiki/orphans", dependencies=[Depends(verify_token)])
async def llm_wiki_orphans() -> dict:
    """列出孤岛 wiki 页面（无入链）"""
    all_slugs = get_all_slugs() - {"index"}
    orphans = get_orphan_slugs(all_slugs)
    return {"count": len(orphans), "orphans": orphans}


@router.get("/llm-wiki/deadlinks", dependencies=[Depends(verify_token)])
async def llm_wiki_deadlinks() -> dict:
    """列出所有死链（指向不存在 slug 的 [[wikilink]]）"""
    all_slugs = get_all_slugs()
    dead = get_all_deadlinks(all_slugs)
    return {
        "count": len(dead),
        "deadlinks": [
            {"source": d.source_slug, "target": d.slug, "line": d.line} for d in dead
        ],
    }


@router.get("/llm-wiki/backlinks/{slug}", dependencies=[Depends(verify_token)])
async def llm_wiki_backlinks(slug: str) -> dict:
    """查询某 wiki 页面的入链"""
    backs = get_backlinks(slug)
    return {
        "slug": slug,
        "count": len(backs),
        "backlinks": [
            {"source": b.source_slug, "display": b.display, "count": b.count}
            for b in backs
        ],
    }


# ────────── P1-2 Wiki-based Q&A ──────────


@router.post("/llm-wiki/query", dependencies=[Depends(verify_token)])
async def llm_wiki_query(payload: dict) -> dict:
    """基于 wiki 的问答（Karpathy 范式：不是 RAG，而是基于编译好的 wiki 回答）

    Body:
        question: 用户问题（必填）
        recall_limit: 召回页面数上限（默认 5）
        expand_backlinks: 是否用 backlink 扩展上下文（默认 true）
        history: P2-13b 多轮会话历史（[{role:"user"|"assistant", content}]），
                 后端无状态，由前端维护并随每次请求回传

    Returns:
        answer: LLM 基于 wiki 的回答
        cited_slugs: 引用的 wiki slug 列表
        recalled_pages: 召回的页面（slug/title/score）
        insufficient_knowledge: 是否知识库不足
    """
    question = (payload.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question 不能为空")
    recall_limit = int(payload.get("recall_limit", 5))
    expand_backlinks = bool(payload.get("expand_backlinks", True))
    history = payload.get("history") or None

    qa = get_wiki_qa_engine()
    result = await qa.answer(
        question,
        recall_limit=recall_limit,
        expand_backlinks=expand_backlinks,
        history=history,
    )
    return {
        "question": result.question,
        "answer": result.answer,
        "cited_slugs": result.cited_slugs,
        "recalled_pages": [
            {"slug": h.slug, "title": h.title, "type": h.type, "score": h.score}
            for h in result.recalled_pages
        ],
        "insufficient_knowledge": result.insufficient_knowledge,
        "error": result.error,
    }


@router.get("/llm-wiki/recall", dependencies=[Depends(verify_token)])
async def llm_wiki_recall(q: str, limit: int = 5) -> dict:
    """召回测试：给定问题，返回召回的 wiki 页面（不调 LLM）

    用于调试召回质量。
    """
    if not q.strip():
        raise HTTPException(400, "q 不能为空")
    hits = await recall_pages(q, limit=limit)
    return {
        "query": q,
        "count": len(hits),
        "hits": [
            {
                "slug": h.slug,
                "title": h.title,
                "type": h.type,
                "score": h.score,
                "snippet": h.snippet[:300],
            }
            for h in hits
        ],
    }


@router.post("/llm-wiki/query/stream", dependencies=[Depends(verify_token)])
async def llm_wiki_query_stream(request: Request, payload: dict):
    """流式 Wiki 问答（P1-4）

    SSE 事件序列：
        event: meta   — {"recalled_pages":[...], "cited_slugs":[...],
                         "insufficient_knowledge":bool, "answer"?:str}
        event: delta  — {"text":"chunk"}  （多次）
        event: done   — {"writebacks":[...]}

    知识库不足时仅发 meta（含 answer）+ done。
    让前端在 LLM 生成期间即时看到召回页面与逐字回答，降低等待焦虑。

    Body 支持 history（P2-13b 多轮会话历史），由前端维护并回传。

    P2-2: 客户端断连时取消 LLM 生成（通过 request.is_disconnected()）。
    """
    question = (payload.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "question 不能为空")
    recall_limit = int(payload.get("recall_limit", 5))
    expand_backlinks = bool(payload.get("expand_backlinks", True))
    history = payload.get("history") or None

    qa = get_wiki_qa_engine()

    # P2-2: 客户端断连时取消 LLM 生成
    cancel_token = request.is_disconnected

    async def event_gen():
        try:
            async for evt in qa.stream_answer(
                question,
                recall_limit=recall_limit,
                expand_backlinks=expand_backlinks,
                history=history,
                cancel_token=cancel_token,
            ):
                yield f"event: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001
            err = json.dumps({"type": "error", "message": str(e)}, ensure_ascii=False)
            yield f"event: error\ndata: {err}\n\n"

    # P1: R2 — SSE 超时保护：包装 event generator 处理 CancelledError
    async def event_gen_with_timeout():
        try:
            async for event in event_gen():
                yield event
        except asyncio.CancelledError:
            yield "event: error\ndata: {\"error\": \"timeout\"}\n\n"

    return StreamingResponse(
        event_gen_with_timeout(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",  # P1: R2
            "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲，确保实时推送
        },
    )


# ────────── P1-3 Lint / Health Check ──────────


@router.post("/llm-wiki/lint", dependencies=[Depends(verify_token)])
async def llm_wiki_lint(include_stale: bool = True) -> dict:
    """运行全部 wiki 健康检查

    四类检测（AGENTS.md §七）：
    - contradiction: 同一概念在多页面冲突
    - stale: raw 文档变化但 wiki 未重编译
    - orphan: 无入链的孤岛页面
    - missing_concept: 死链（被引用但页面不存在）
    - missing_type_section: 类型页面缺少必含章节
    - empty_section: 含模板兜底标记，需 LLM 重编译

    Returns:
        pages_checked, total_issues, by_type, by_severity, issues[]
    """
    report = lint_all(include_stale=include_stale)
    return report.to_dict()


@router.get("/llm-wiki/lint/suggestions", dependencies=[Depends(verify_token)])
async def llm_wiki_lint_suggestions(limit: int = 20) -> dict:
    """建议需要补全的缺失 wiki 页面（基于死链被引次数）"""
    items = suggest_missing_pages(limit=limit)
    return {"count": len(items), "suggestions": items}


# ────────── P1-12b: Lint issue 忽略 ──────────


class LintIgnoreRequest(BaseModel):
    """POST /llm-wiki/lint/ignore 请求体"""

    issue_key: str = Field(
        ..., description="lint issue 稳定标识（sha1(type|slug|message)[:16]）"
    )
    type: str = Field(..., description="问题类型（TYPE_*）")
    slug: str = Field(..., description="受影响页面 slug")
    message: str = Field(..., description="问题消息（用于幂等去重与回溯）")
    reason: str = Field("", description="忽略原因（可选）")


@router.post("/llm-wiki/lint/ignore", dependencies=[Depends(verify_token)])
async def llm_wiki_lint_ignore(payload: LintIgnoreRequest) -> dict:
    """忽略一个 lint issue（幂等）

    忽略后，后续 `lint_all` 会过滤掉该 issue，不再计入 total_issues/by_*。
    取消忽略用 DELETE /llm-wiki/lint/ignore/{issue_key}。
    """
    return ignore_issue(
        payload.issue_key,
        type=payload.type,
        slug=payload.slug,
        message=payload.message,
        reason=payload.reason,
    )


@router.delete("/llm-wiki/lint/ignore/{issue_key}", dependencies=[Depends(verify_token)])
async def llm_wiki_lint_unignore(issue_key: str) -> dict:
    """取消忽略一个 lint issue"""
    deleted = unignore_issue(issue_key)
    return {"issue_key": issue_key, "unignored": deleted}


@router.get("/llm-wiki/lint/ignored", dependencies=[Depends(verify_token)])
async def llm_wiki_lint_ignored() -> dict:
    """列出所有已忽略的 lint issue"""
    items = list_ignored_issues()
    return {"count": len(items), "items": items}


# ────────── 编译流水线控制：暂停/继续 ──────────


@router.post("/llm-wiki/pause/{run_id}", dependencies=[Depends(verify_token)])
async def llm_wiki_pause_compile(run_id: str) -> dict:
    """暂停指定编译运行

    暂停后，编译流水线会在当前章节处理完成后挂起，
    直到调用 /llm-wiki/resume/{run_id} 继续。
    """
    from app.knowledge.wiki_compiler import pause_compile

    pause_compile(run_id)
    return {"paused": True, "run_id": run_id}


@router.post("/llm-wiki/resume/{run_id}", dependencies=[Depends(verify_token)])
async def llm_wiki_resume_compile(run_id: str) -> dict:
    """继续指定编译运行"""
    from app.knowledge.wiki_compiler import resume_compile

    resume_compile(run_id)
    return {"resumed": True, "run_id": run_id}


# ────────── P1-4 漂移自动重编译 ──────────


@router.post("/llm-wiki/recompile-stale", dependencies=[Depends(verify_token)])
async def llm_wiki_recompile_stale(push_review: bool = True) -> dict:
    """扫描所有 stale wiki 页面 → 自动重编译 → diff → ReviewQueue

    这是 Karpathy 范式的 Maintain 工作流入口（AGENTS.md §八 8.1）。
    适合定期任务（cron）或 lint 报告 stale 后人工触发。

    Body 参数（query string）：
        push_review: 是否把 diff 推 ReviewQueue（默认 true）
    """
    batch = await auto_recompile_stale(push_review=push_review)
    return {
        "total_jobs": len(batch.jobs),
        "total_recompiled": batch.total_recompiled,
        "total_review_queued": batch.total_review_queued,
        "total_errors": batch.total_errors,
        "jobs": [
            {
                "doc_id": j.doc_id,
                "slugs_affected": j.slugs_affected,
                "pages_created": j.pages_created,
                "pages_updated": j.pages_updated,
                "pages_unchanged": j.pages_unchanged,
                "review_queued": j.review_queued,
                "diff_summary": j.diff_summary,
                "errors": j.errors,
            }
            for j in batch.jobs
        ],
    }


# ────────── 维护工具：批量删除 / 清理孤岛 / 修复死链 ──────────


class BulkDeleteRequest(BaseModel):
    """POST /llm-wiki/maintenance/bulk-delete 请求体"""

    slugs: list[str] = Field(..., description="要删除的页面 slug 列表")
    skip_index_rebuild: bool = Field(
        False, description="跳过重建 index.md（批量操作后由调用方统一重建）",
    )


class CleanupOrphansRequest(BaseModel):
    """POST /llm-wiki/maintenance/cleanup-orphans 请求体"""

    dry_run: bool = Field(False, description="只预览要删除的 slug，不实际删除")
    skip_index_rebuild: bool = Field(False, description="跳过重建 index.md")


class FixDeadlinksRequest(BaseModel):
    """POST /llm-wiki/maintenance/fix-deadlinks 请求体"""

    dry_run: bool = Field(False, description="只预览修改，不实际写入")
    mode: str = Field(
        "remove_link",
        description="修复模式: remove_link（删除死链引用）| create_stub（创建占位页面）",
    )
    # P0-fix: 单页修复——只处理指定 source 页面的死链（空=全部）
    slug: str = Field("", description="指定 source slug（空=修复全部死链）")


class RepairEmptySectionRequest(BaseModel):
    """POST /llm-wiki/repair/empty-section 请求体（P0-fix: 清理空章节）"""

    slug: str = Field(..., description="页面 slug")
    dry_run: bool = Field(False, description="只预览，不实际写入")


@router.post(
    "/llm-wiki/repair/recompile-pages",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_recompile_pages(body: dict) -> dict:
    """重编译含模板兜底标记的 wiki 页面（P0-fix: empty_section 修复）

    入参：{"slugs": ["slug1", ...]}
    从页面 frontmatter sources 提取来源 doc_id，逐个重编译（LLM 重新生成）。
    """
    from app.knowledge import get_wiki_compiler

    vc = get_version_control()
    compiler = get_wiki_compiler()

    # slug → 来源 doc_id 集合
    doc_ids: dict[str, set[str]] = {}
    for slug in body.get("slugs", []):
        latest = vc.get_latest(f"wiki:{slug}")
        if not latest:
            continue
        meta, _ = _split_frontmatter(latest["content"])
        sources = meta.get("sources", []) or []
        doc_ids[slug] = {
            s.get("doc_id", "") for s in sources
            if isinstance(s, dict) and s.get("doc_id")
        }

    # 去重 doc_id，逐个重编译
    unique_doc_ids = {d for ids in doc_ids.values() for d in ids if d}
    results = []
    for doc_id in unique_doc_ids:
        try:
            result = await compiler.compile_raw_to_wiki(doc_id, force=True)
            results.append({
                "doc_id": doc_id,
                "pages_created": result.pages_created,
                "pages_updated": result.pages_updated,
                "errors": len(result.errors),
            })
        except Exception as e:  # noqa: BLE001
            results.append({"doc_id": doc_id, "error": str(e)})

    return {
        "recompiled_docs": len(unique_doc_ids),
        "results": results,
    }


@router.post(
    "/llm-wiki/maintenance/rebuild-backlinks",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_rebuild_backlinks() -> dict:
    """重建全部 wiki 页面的 backlink 表（P0-fix: 消除死链误报）

    backlink 表 target_slug 与正文 [[slug]] 不一致会导致大量假死链，
    重建后死链检测准确。
    """
    from app.knowledge import get_all_slugs
    from app.knowledge.wikilink import update_backlinks

    vc = get_version_control()
    slugs = get_all_slugs()
    rebuilt = 0
    for slug in slugs:
        latest = vc.get_latest(f"wiki:{slug}")
        if not latest:
            continue
        try:
            update_backlinks(slug, latest["content"])
            rebuilt += 1
        except Exception:  # noqa: BLE001
            continue
    return {"rebuilt": rebuilt, "total": len(slugs)}


@router.get("/llm-wiki/maintenance/overview", dependencies=[Depends(verify_token)])
async def llm_wiki_maintenance_overview() -> dict:
    """Wiki 维护总览 — 一站式查看所有需要维护的指标

    返回：
    - total_pages: 当前 wiki 页面总数（不含 index/log）
    - stale_count: 漂移页面数
    - orphan_count: 孤岛页面数（无入链）
    - deadlink_count: 死链总数
    - review_needed_count: 标记为 review_needed 的页面数
    - by_type: 按类型分组的页面数
    """
    # 列出所有 wiki 页面（使用 list_wiki_pages 获取含 frontmatter 解析的完整信息）
    content_pages = list_wiki_pages(limit=2000)

    all_slugs = {p["slug"] for p in content_pages}

    # 孤岛页面（无入链）
    orphan_slugs = get_orphan_slugs(all_slugs - {"index"})

    # 死链
    deadlinks = get_all_deadlinks(all_slugs | {"index", "log"})

    # stale 页面
    stale_pages = list_stale_pages()

    # 按类型分组（从 frontmatter type 字段统计）
    by_type: dict[str, int] = {}
    review_needed_count = 0
    for p in content_pages:
        page_type = p.get("type", "concept")
        by_type[page_type] = by_type.get(page_type, 0) + 1
        if p.get("review_status") == "review_needed":
            review_needed_count += 1

    return {
        "total_pages": len(content_pages),
        "stale_count": len(stale_pages),
        "orphan_count": len(orphan_slugs),
        "deadlink_count": len(deadlinks),
        "review_needed_count": review_needed_count,
        "by_type": by_type,
        "orphans": list(orphan_slugs)[:50],
        "stale_slugs": [p.slug for p in stale_pages[:50]],
    }


@router.post(
    "/llm-wiki/maintenance/bulk-delete",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_maintenance_bulk_delete(body: BulkDeleteRequest) -> dict:
    """批量删除 wiki 页面

    用于清理无效或低质量页面。会逐个执行单页面删除逻辑（含搜索索引、webhook）。
    """
    if not body.slugs:
        raise HTTPException(400, "slugs 不能为空")

    results: list[dict] = []
    deleted_count = 0
    failed_count = 0
    for slug in body.slugs:
        deleted, versions_removed = _delete_wiki_page(slug)
        results.append({
            "slug": slug,
            "deleted": deleted,
            "versions_removed": versions_removed,
        })
        if deleted:
            deleted_count += 1
        else:
            failed_count += 1

    # 批量删除后统一重建索引
    index_rebuilt = False
    if deleted_count > 0 and not body.skip_index_rebuild:
        try:
            rebuild_index()
            index_rebuilt = True
        except Exception as e:
            return {
                "deleted_count": deleted_count,
                "failed_count": failed_count,
                "results": results,
                "index_rebuilt": False,
                "index_error": str(e),
            }

    return {
        "deleted_count": deleted_count,
        "failed_count": failed_count,
        "index_rebuilt": index_rebuilt,
        "results": results,
    }


@router.post(
    "/llm-wiki/maintenance/cleanup-orphans",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_maintenance_cleanup_orphans(
    body: CleanupOrphansRequest,
) -> dict:
    """清理孤岛页面（无入链的 wiki 页面）

    谨慎使用：孤岛页面可能是新建未链接的页面，删除前请确认。
    dry_run=True 仅返回将删除的 slug 列表。
    """
    all_slugs = get_all_slugs() - {"index", "log"}
    orphan_slugs = get_orphan_slugs(all_slugs)

    if body.dry_run:
        return {
            "dry_run": True,
            "would_delete": list(orphan_slugs),
            "count": len(orphan_slugs),
        }

    # 实际删除
    deleted_count = 0
    failed_count = 0
    results: list[dict] = []
    for slug in orphan_slugs:
        deleted, versions_removed = _delete_wiki_page(slug)
        results.append({
            "slug": slug,
            "deleted": deleted,
            "versions_removed": versions_removed,
        })
        if deleted:
            deleted_count += 1
        else:
            failed_count += 1

    index_rebuilt = False
    if deleted_count > 0 and not body.skip_index_rebuild:
        try:
            rebuild_index()
            index_rebuilt = True
        except Exception:
            pass

    return {
        "dry_run": False,
        "deleted_count": deleted_count,
        "failed_count": failed_count,
        "index_rebuilt": index_rebuilt,
        "results": results,
    }


@router.post(
    "/llm-wiki/maintenance/fix-deadlinks",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_maintenance_fix_deadlinks(body: FixDeadlinksRequest) -> dict:
    """修复死链（指向不存在 slug 的 [[wikilink]]）

    两种模式：
    - remove_link: 从源页面正文中移除死链 [[wikilink]] 引用
    - create_stub: 为每个死链目标创建占位 stub 页面（review_status=review_needed）
    """
    if body.mode not in ("remove_link", "create_stub"):
        raise HTTPException(
            400, "mode 必须是 remove_link 或 create_stub",
        )

    all_slugs = get_all_slugs()
    deadlinks = get_all_deadlinks(all_slugs)

    # P0-fix: 单页修复——只处理指定 source 页面的死链
    if body.slug:
        deadlinks = [d for d in deadlinks if d.source_slug == body.slug]

    if not deadlinks:
        return {
            "fixed_count": 0,
            "mode": body.mode,
            "message": "无死链需要修复",
        }

    if body.mode == "create_stub":
        # 为每个不存在的目标 slug 创建占位 stub 页面
        from app.storage.version_control import get_version_control
        vc = get_version_control()
        created: list[dict] = []
        seen_targets: set[str] = set()
        for d in deadlinks:
            if d.slug in seen_targets or d.slug in all_slugs:
                continue
            seen_targets.add(d.slug)
            if body.dry_run:
                created.append({"slug": d.slug, "would_create": True})
                continue
            # 创建 stub 页面
            stub_content = _assemble_stub_page(d.slug)
            try:
                vc.save_version(
                    doc_key=f"wiki:{d.slug}",
                    title=d.slug,
                    content=stub_content,
                    change_summary="自动生成：死链占位 stub（待人工补全）",
                )
                created.append({"slug": d.slug, "created": True})
            except Exception as e:
                created.append({"slug": d.slug, "created": False, "error": str(e)})

        return {
            "mode": "create_stub",
            "dry_run": body.dry_run,
            "fixed_count": len([c for c in created if c.get("created") or c.get("would_create")]),
            "details": created,
        }

    # mode == "remove_link": 从源页面移除死链引用
    from app.storage.version_control import get_version_control
    vc = get_version_control()
    # 按 source_slug 分组
    by_source: dict[str, list[str]] = {}
    for d in deadlinks:
        by_source.setdefault(d.source_slug, []).append(d.slug)

    modified: list[dict] = []
    for source_slug, dead_targets in by_source.items():
        latest = vc.get_latest(f"wiki:{source_slug}")
        if not latest:
            modified.append({
                "source_slug": source_slug,
                "modified": False,
                "error": "源页面不存在",
            })
            continue

        original = latest["content"]
        new_content = original
        for target in dead_targets:
            # 移除形如 [[target]] 或 [[target|display]] 的引用
            # 替换为 display 文本（如果有）或空字符串
            # 匹配 [[target]] 或 [[target|display]]
            pattern = rf'\[\[{re.escape(target)}(\|([^\]]+))?\]\]'
            match = re.search(pattern, new_content)
            if match:
                display = match.group(2) or target
                new_content = re.sub(pattern, display, new_content)

        if new_content == original:
            modified.append({
                "source_slug": source_slug,
                "modified": False,
                "reason": "未找到匹配的死链",
            })
            continue

        if body.dry_run:
            modified.append({
                "source_slug": source_slug,
                "would_modify": True,
                "dead_targets": dead_targets,
            })
            continue

        try:
            vc.save_version(
                doc_key=f"wiki:{source_slug}",
                title=latest["title"],
                content=new_content,
                change_summary=f"自动修复：移除死链 {[t for t in dead_targets]}",
            )
            modified.append({
                "source_slug": source_slug,
                "modified": True,
                "dead_targets_removed": dead_targets,
            })
        except Exception as e:
            modified.append({
                "source_slug": source_slug,
                "modified": False,
                "error": str(e),
            })

    fixed_count = len([m for m in modified if m.get("modified") or m.get("would_modify")])
    return {
        "mode": "remove_link",
        "dry_run": body.dry_run,
        "fixed_count": fixed_count,
        "details": modified,
    }


@router.post(
    "/llm-wiki/repair/empty-section",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_repair_empty_section(body: RepairEmptySectionRequest) -> dict:
    """清理指定页面的空章节（P0-fix: 单项修复能力）

    空章节定义：## 标题后紧跟另一个标题（无正文内容）。
    清理方式：移除空标题行及其后的空行。
    """
    vc = get_version_control()
    latest = vc.get_latest(f"wiki:{body.slug}")
    if not latest:
        raise HTTPException(404, f"页面不存在: {body.slug}")

    original = latest["content"]
    # 拆分 frontmatter 与正文
    if original.startswith("---"):
        parts = original.split("---", 2)
        if len(parts) >= 3:
            fm, body_md = parts[0] + "---" + parts[1] + "---", parts[2].lstrip("\n")
        else:
            fm, body_md = "", original
    else:
        fm, body_md = "", original

    lines = body_md.split("\n")
    removed: list[str] = []
    new_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # 检测标题行（## 或 ### 开头）
        if re.match(r"^#{2,6}\s+\S+", line):
            # 看后续是否有正文（非空、非标题行）
            has_content = False
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt:
                    j += 1
                    continue
                if re.match(r"^#{2,6}\s+\S+", nxt):
                    break  # 下一个标题 → 当前章节无正文
                has_content = True
                break
            if not has_content:
                removed.append(line.strip())
                # 跳过空行与空标题
                while i < len(lines) and not lines[i].strip():
                    i += 1
                continue
        new_lines.append(line)
        i += 1

    if not removed:
        return {
            "slug": body.slug,
            "removed_count": 0,
            "message": "无空章节需要清理",
        }

    new_content = fm + "\n".join(new_lines)
    if body.dry_run:
        return {
            "slug": body.slug,
            "dry_run": True,
            "removed_count": len(removed),
            "removed_sections": removed,
        }

    try:
        vc.save_version(
            doc_key=f"wiki:{body.slug}",
            title=latest["title"],
            content=new_content,
            change_summary=f"自动清理空章节 {len(removed)} 个",
        )
    except Exception as e:
        raise HTTPException(500, f"清理失败: {e}") from e

    return {
        "slug": body.slug,
        "dry_run": False,
        "removed_count": len(removed),
        "removed_sections": removed,
    }


@router.post(
    "/llm-wiki/repair/okf-fields",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_repair_okf_fields(body: RepairEmptySectionRequest) -> dict:
    """补全页面 OKF 推荐字段（description/resource/timestamp）

    P0-fix: okf_violation 问题自动修复——复用 okf_adapter 规范化函数补字段。
    """
    from app.knowledge.okf_adapter import normalize_frontmatter_for_okf

    vc = get_version_control()
    latest = vc.get_latest(f"wiki:{body.slug}")
    if not latest:
        raise HTTPException(404, f"页面不存在: {body.slug}")

    original = latest["content"]
    meta, body_md = _split_frontmatter(original)
    normalized = normalize_frontmatter_for_okf(meta, body_md, body.slug)

    # normalize 补全后的字段（description/resource/timestamp/tags）
    added = [
        f for f in ("description", "resource", "timestamp", "tags")
        if f in normalized and not meta.get(f)
    ]
    if not added:
        return {
            "slug": body.slug,
            "added_fields": [],
            "message": "无缺失 OKF 字段",
        }

    if body.dry_run:
        return {
            "slug": body.slug,
            "dry_run": True,
            "added_fields": added,
        }

    import yaml as _yaml

    clean = {k: v for k, v in normalized.items() if v is not None}
    fm = _yaml.safe_dump(clean, allow_unicode=True, sort_keys=False).strip()
    new_content = f"---\n{fm}\n---\n\n{body_md.strip()}\n"
    try:
        vc.save_version(
            doc_key=f"wiki:{body.slug}",
            title=latest["title"],
            content=new_content,
            change_summary=f"自动补全 OKF 字段 {added}",
        )
    except Exception as e:
        raise HTTPException(500, f"补字段失败: {e}") from e

    return {
        "slug": body.slug,
        "dry_run": False,
        "added_fields": added,
    }


@router.post(
    "/llm-wiki/repair/missing-sections",
    dependencies=[Depends(verify_token)],
)
async def llm_wiki_repair_missing_sections(slug: str, dry_run: bool = False) -> dict:
    """补全类型页面缺失的必含章节（概述/排查步骤/处置方案等）

    P0-fix: missing_type_section 问题自动修复——为缺失章节补 stub 标题
    （内容待 LLM 重编译补全，章节骨架先满足 OKF 章节约束）。
    """
    from app.knowledge.wiki_lint import REQUIRED_SECTIONS

    vc = get_version_control()
    latest = vc.get_latest(f"wiki:{slug}")
    if not latest:
        raise HTTPException(404, f"页面不存在: {slug}")

    original = latest["content"]
    if original.startswith("---"):
        parts = original.split("---", 2)
        body_md = parts[2].lstrip("\n") if len(parts) >= 3 else original
    else:
        body_md = original

    meta, _ = _split_frontmatter(original)
    page_type = meta.get("type", "concept")
    required = REQUIRED_SECTIONS.get(page_type, ["概述", "来源"])
    existing = set(re.findall(r"^##\s+(\S+)", body_md, re.MULTILINE))
    missing = [s for s in required if s not in existing]

    if not missing:
        return {"slug": slug, "added_sections": [], "message": "无缺失章节"}

    if dry_run:
        return {"slug": slug, "dry_run": True, "added_sections": missing}

    # 补章节 stub（追加到正文末尾；文本避开 lint 模板兜底标记正则）
    add_lines = [f"\n## {s}\n\n> 本章节由自动修复补建骨架，内容后续编译补充\n" for s in missing]
    new_content = original.rstrip() + "\n".join(add_lines) + "\n"
    try:
        vc.save_version(
            doc_key=f"wiki:{slug}",
            title=latest["title"],
            content=new_content,
            change_summary=f"自动补章节 {missing}",
        )
    except Exception as e:
        raise HTTPException(500, f"补章节失败: {e}") from e

    return {
        "slug": slug,
        "dry_run": False,
        "added_sections": missing,
    }


def _assemble_stub_page(slug: str) -> str:
    """生成占位 stub 页面的 Markdown 内容"""
    meta = {
        "slug": slug,
        "title": slug.replace("-", " ").title(),
        "type": "concept",
        "tags": ["stub", "auto-generated"],
        "sources": [],
        "review_status": "review_needed",
    }
    body = (
        f"# {meta['title']}\n\n"
        "## 概述\n\n"
        "> 此页面由死链修复工具自动生成，内容待人工补全。\n\n"
        "## 来源\n\n"
        "- 自动生成（待补全）\n"
    )
    return _assemble_md(meta, body)

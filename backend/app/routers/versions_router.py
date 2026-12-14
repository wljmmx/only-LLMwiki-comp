"""版本控制 API（P1-2）。

端点：
- GET  /versions/{doc_key}
- GET  /versions/{doc_key}/{version}
- GET  /versions/{doc_key}/diff/{v1}/{v2}
- POST /versions/{doc_key}/rollback/{target_version}
- POST /versions/{doc_key}/save
"""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, HTTPException

from app.auth import require_role, verify_token
from app.storage import get_version_control

logger = structlog.get_logger()
router = APIRouter()


@router.get("/versions/{doc_key}", dependencies=[Depends(verify_token)])
async def list_versions(doc_key: str) -> dict:
    """列出文档的所有版本"""
    try:
        vc = get_version_control()
        versions = vc.list_versions(doc_key)
        return {"doc_key": doc_key, "versions": versions, "count": len(versions)}
    except Exception as e:
        logger.error("list_versions_failed", doc_key=doc_key, error=str(e))
        raise HTTPException(500, f"操作失败: {e}") from e


@router.get("/versions/{doc_key}/{version}", dependencies=[Depends(verify_token)])
async def get_version(doc_key: str, version: int) -> dict:
    """获取指定版本内容"""
    vc = get_version_control()
    try:
        v = vc.get_version(doc_key, version)
    except Exception as e:
        logger.error("get_version_failed", doc_key=doc_key, version=version, error=str(e))
        raise HTTPException(500, f"操作失败: {e}") from e
    if not v:
        raise HTTPException(404, f"版本不存在: {doc_key} v{version}")
    return v


@router.get("/versions/{doc_key}/diff/{v1}/{v2}", dependencies=[Depends(verify_token)])
async def diff_versions(doc_key: str, v1: int, v2: int) -> dict:
    """对比两个版本"""
    vc = get_version_control()
    try:
        return vc.diff(doc_key, v1, v2)
    except Exception as e:
        logger.error("diff_versions_failed", doc_key=doc_key, error=str(e))
        raise HTTPException(500, f"操作失败: {e}") from e


@router.post(
    "/versions/{doc_key}/rollback/{target_version}",
    dependencies=[Depends(require_role("admin"))],
)
async def rollback_version(doc_key: str, target_version: int) -> dict:
    """回滚到指定版本"""
    vc = get_version_control()
    try:
        result = vc.rollback(doc_key, target_version)
    except Exception as e:
        logger.error("rollback_version_failed", doc_key=doc_key, error=str(e))
        raise HTTPException(500, f"操作失败: {e}") from e
    if "error" in result:
        raise HTTPException(404, result["error"])
    return result


@router.post("/versions/{doc_key}/save", dependencies=[Depends(require_role("admin"))])
async def save_version(
    doc_key: str, title: str, content: str, change_summary: str = ""
) -> dict:
    """保存新版本"""
    vc = get_version_control()
    try:
        return vc.save_version(doc_key, title, content, change_summary=change_summary)
    except Exception as e:
        logger.error("save_version_failed", doc_key=doc_key, error=str(e))
        raise HTTPException(500, f"操作失败: {e}") from e

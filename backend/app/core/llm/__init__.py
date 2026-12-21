import structlog

from app.core.llm.base import (
    ChatMessage,
    LLMAuthError,
    LLMBadRequestError,
    LLMClient,
    LLMConnectionError,
    LLMError,
    LLMRateLimitError,
    LLMResponse,
    LLMServerError,
    LLMTimeoutError,
)
from app.core.llm.router import get_llm_client

logger = structlog.get_logger()


async def embed_texts(
    texts: list[str],
    *,
    batch_size: int | None = None,
) -> list[list[float]] | None:
    """便捷封装：调用 LLM 生成 embedding

    失败时返回 None（不抛异常），调用方按 None 降级到纯关键词检索。

    Args:
        texts: 待向量化的文本列表
        batch_size: 分批大小，默认从 settings 读取
    """
    if not texts:
        return []
    try:
        from app.config import get_settings

        settings = get_settings()
        if not settings.embedding_model:
            # 未配置 embedding 模型 → 跳过
            return None
        bsz = batch_size or settings.embedding_batch_size
        client = get_llm_client()
        results: list[list[float]] = []
        for i in range(0, len(texts), bsz):
            batch = texts[i : i + bsz]
            embs = await client.embed(batch, model=settings.embedding_model)
            results.extend(embs)
        return results
    except Exception as e:
        logger.warning("embed_texts_failed", error=str(e))
        return None


async def embed_query(text: str) -> list[float] | None:
    """单条 query 向量化（便捷方法）"""
    embs = await embed_texts([text])
    if not embs:
        return None
    return embs[0]


def get_stage_llm_client(stage: str = "compile"):
    """按流程阶段获取 LLM 客户端（P0-fix: 多模型分工/MoA）

    读取 data/aiops_stage_config.json，为指定阶段构建独立客户端：
    - 配置了阶段专属后端+模型 → 用专属配置
    - 未配置 → 回退全局默认 get_llm_client()

    阶段：summary | compile | review | classify | qa | doc_gen
    """
    from pathlib import Path

    stage_config_path = (
        Path(__file__).parent.parent.parent.parent / "data" / "aiops_stage_config.json"
    )
    stage_cfg: dict = {}
    try:
        if stage_config_path.exists():
            import json

            all_cfg = json.loads(stage_config_path.read_text(encoding="utf-8"))
            stage_cfg = all_cfg.get(stage, {}) if isinstance(all_cfg, dict) else {}
    except Exception:
        pass

    backend = stage_cfg.get("backend", "")
    model = stage_cfg.get("model", "")

    # 未配置阶段专属模型 → 全局默认
    if not backend and not model:
        return get_llm_client()

    # 配置了专属模型 → 构建独立客户端
    try:
        from app.config import get_settings
        from app.core.llm.router import _build_raw_client

        settings = get_settings()
        client = _build_raw_client(backend or settings.llm_backend, settings)
        if model:
            client._model = model
        logger.info(
            "stage_llm_client_built",
            stage=stage,
            backend=backend or settings.llm_backend,
            model=model or "(default)",
        )
        return client
    except Exception as e:
        logger.warning("stage_llm_client_build_failed", stage=stage, error=str(e))
        return get_llm_client()


__all__ = [
    "ChatMessage",
    "LLMAuthError",
    "LLMBadRequestError",
    "LLMClient",
    "LLMConnectionError",
    "LLMError",
    "LLMRateLimitError",
    "LLMResponse",
    "LLMServerError",
    "LLMTimeoutError",
    "get_llm_client",
    "embed_texts",
    "embed_query",
    "get_stage_llm_client",
]

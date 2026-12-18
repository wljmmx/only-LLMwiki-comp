"""输出文档生成 API（P4-4）。

端点:
- GET  /output/templates          — 列出可用模板
- GET  /output/templates/{id}     — 获取模板详情
- POST /output/generate           — 生成标准化文档
- GET  /output/docs               — 列出已生成文档
- GET  /output/docs/{doc_id}      — 获取已生成文档
- GET  /output/docs/{doc_id}/download — 下载已生成文档
- POST /output/experience/distill — 经验蒸馏
- POST /output/index/rebuild      — 使用 IndexGenerator 重建目录树
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app.auth import verify_token
from app.output import DocumentGenerator, list_templates, load_template

router = APIRouter()


class GenerateRequest(BaseModel):
    """POST /output/generate 请求体"""
    template_id: str = Field(..., description="模板 ID")
    system_name: str = Field("", description="目标系统名称")
    custom_title: str = Field("", description="自定义标题")
    use_llm: bool = Field(True, description="是否使用 LLM")
    # P0-fix: Wiki 范围选择（all=全部页面 / topic=按主题 / slugs=指定页面）
    wiki_scope: str = Field("all", description="Wiki 范围: all | topic | slugs")
    topic: str = Field("", description="主题名（wiki_scope=topic 时生效）")
    slugs: list[str] = Field(default_factory=list, description="指定页面 slug 列表（wiki_scope=slugs 时生效）")
    # P0-fix: 输出格式（markdown | docx | html | pdf | okf）
    output_format: str = Field("markdown", description="输出格式: markdown | docx | html | pdf | okf")
    # P0-fix: 组织逻辑（template=按模板章节 / topic=按主题聚合 / structure=按文档结构）
    organize_by: str = Field("template", description="组织逻辑: template | topic | structure")
    # P0-fix: 输出目录（空则默认 data/output）
    output_dir: str = Field("", description="输出目录（可指定生成路径，空则用默认）")


class PreviewRequest(BaseModel):
    """POST /output/preview 请求体（结构预览，不生成文档）"""
    template_id: str = Field(..., description="模板 ID")
    wiki_scope: str = Field("all")
    topic: str = Field("")
    slugs: list[str] = Field(default_factory=list)
    organize_by: str = Field("template")


class RecallRequest(BaseModel):
    """POST /output/recall 请求体（输入目标 → 自动召回相关 Wiki 页面）"""
    goal: str = Field(..., description="文档生成目标（如：生成合作伙伴结算子系统权限开通操作手册）")
    limit: int = Field(20, description="召回页面数上限")


class DistillRequest(BaseModel):
    """POST /output/experience/distill 请求体"""
    wiki_slugs: list[str] = Field(default_factory=list, description="限定 Wiki 页面 slug 列表（空=全部）")
    use_llm: bool = Field(True, description="是否使用 LLM")


# ── 模板 API ──

@router.get("/output/templates")
async def output_templates() -> dict:
    """列出所有可用文档模板"""
    templates = list_templates()
    return {"count": len(templates), "templates": templates}


@router.get("/output/templates/{template_id}")
async def output_template_detail(template_id: str) -> dict:
    """获取模板详情"""
    template = load_template(template_id)
    if template is None:
        raise HTTPException(404, f"模板不存在: {template_id}")
    return {
        "template_id": template.template_id,
        "name": template.name,
        "description": template.description,
        "document_type": template.document_type,
        "target_audience": template.target_audience,
        "sections": [
            {
                "title": s.title,
                "section_type": s.section_type,
                "required": s.required,
                "description": s.description,
                "max_items": s.max_items,
            }
            for s in template.sections
        ],
        "style": template.style,
    }


# ── 文档生成 API ──

@router.post("/output/generate", dependencies=[Depends(verify_token)])
async def output_generate(body: GenerateRequest) -> dict:
    """生成标准化输出文档

    根据选定的模板，从 Wiki 知识库中提取相关内容，自动编排生成标准化文档。

    P0-fix: 支持 Wiki 范围选择（全部/按主题/指定页面）、输出格式（md/docx/html）、
    组织逻辑（按模板章节/按主题聚合/按文档结构）。
    """
    from app.knowledge import list_wiki_pages

    # 加载模板
    template = load_template(body.template_id)
    if template is None:
        raise HTTPException(400, f"模板不存在: {body.template_id}")

    # 收集 Wiki 页面（按范围过滤）
    all_pages = list_wiki_pages(limit=500)
    wiki_pages = _filter_wiki_pages(all_pages, body.wiki_scope, body.topic, body.slugs)

    wiki_summaries = [
        {
            "slug": p.get("slug", ""),
            "title": p.get("title", ""),
            "type": p.get("type", "concept"),
            "tags": p.get("tags", []),
            "body_md": p.get("content", ""),
            # P0-fix: 主题归属（organize_by=topic 时按主题聚合）
            "topic": p.get("topic", ""),
        }
        for p in wiki_pages
    ]

    if not wiki_summaries:
        raise HTTPException(400, "Wiki 知识库为空，无法生成文档")

    # 生成
    from app.core.llm import ChatMessage, get_llm_client

    llm = get_llm_client()
    async def llm_call(prompt: str) -> str:
        resp = await llm.chat(messages=[ChatMessage(role="user", content=prompt)])
        return resp.text or ""

    generator = DocumentGenerator(llm_call=llm_call if body.use_llm else None)
    result = await generator.generate(
        template_id=body.template_id,
        wiki_pages=wiki_summaries,
        system_name=body.system_name,
        custom_title=body.custom_title,
        use_llm=body.use_llm and llm_call is not None,
        # P0-fix: 组织逻辑传入生成器
        organize_by=body.organize_by,
        # P0-fix: 输出目录可指定
        output_dir=body.output_dir,
    )

    if not result.success:
        raise HTTPException(500, result.error or "文档生成失败")

    # P0-fix: 按输出格式落盘（markdown 原文 / docx / html）
    _save_output(result.document, body.output_format)

    return {
        "doc_id": result.document.doc_id,
        "title": result.document.title,
        "content": result.document.content,
        "generated_at": result.document.generated_at,
        "llm_used": result.llm_used,
        "stats": result.document.stats,
        "output_format": body.output_format,
        "sources": [
            {"slug": s.slug, "title": s.title, "section": s.section}
            for s in result.document.sources[:20]
        ],
    }


def _filter_wiki_pages(
    all_pages: list[dict],
    scope: str,
    topic: str,
    slugs: list[str],
) -> list[dict]:
    """按范围过滤 Wiki 页面

    - all: 全部页面
    - topic: 指定主题下的页面（topic-tree 语义映射结果）
    - slugs: 指定 slug 列表
    """
    if scope == "topic" and topic:
        return [p for p in all_pages if p.get("topic") == topic]
    if scope == "slugs" and slugs:
        slug_set = set(slugs)
        return [p for p in all_pages if p.get("slug") in slug_set]
    return all_pages


def _save_output(document, output_format: str) -> None:
    """按输出格式保存文档文件

    - markdown: 原 .md 文件（DocumentGenerator 已保存）
    - docx/html/pdf/okf: 额外导出对应格式文件
    """
    if output_format in ("docx", "html", "pdf", "okf"):
        try:
            from app.export.exporter import Exporter

            engine = Exporter()
            if output_format == "docx":
                data = engine.to_docx(document.title, document.content)
                path = document.file_path.replace(".md", ".docx")
            elif output_format == "html":
                data = engine.to_html(document.title, document.content)
                path = document.file_path.replace(".md", ".html")
            elif output_format == "pdf":
                data = engine.export(document.title, document.content, "pdf")[0]
                path = document.file_path.replace(".md", ".pdf")
            else:  # okf
                data = engine.to_okf(document.title, document.content)
                path = document.file_path.replace(".md", ".okf.md")
            with open(path, "wb") as f:
                f.write(data)
            document.file_path = path
        except Exception:  # noqa: BLE001
            pass  # 格式导出失败不影响主文档


@router.post("/output/preview", dependencies=[Depends(verify_token)])
async def output_preview(body: PreviewRequest) -> dict:
    """生成前结构预览（不调用 LLM，不生成文档）

    P0-fix: 让用户在生成前确认 Wiki 范围、章节大纲与各章节匹配的页面数。
    """
    from app.knowledge import list_wiki_pages

    template = load_template(body.template_id)
    if template is None:
        raise HTTPException(400, f"模板不存在: {body.template_id}")

    all_pages = list_wiki_pages(limit=500)
    wiki_pages = _filter_wiki_pages(all_pages, body.wiki_scope, body.topic, body.slugs)

    # 各章节匹配的页面数与标题
    sections_preview = []
    for section in template.sections:
        keywords = DocumentGenerator._extract_keywords(section.title)
        matched = []
        for p in wiki_pages:
            title = (p.get("title") or "").lower()
            content = (p.get("content") or "").lower()
            if any(kw in title or kw in content for kw in keywords):
                matched.append({"slug": p.get("slug", ""), "title": p.get("title", "")})
        if not matched:
            type_map = {
                "故障": "incident", "排查": "incident", "处置": "incident",
                "操作": "runbook", "部署": "runbook", "配置": "service",
                "架构": "concept",
            }
            target_type = next(
                (v for k, v in type_map.items() if k in section.title), ""
            )
            if target_type:
                matched = [
                    {"slug": p.get("slug", ""), "title": p.get("title", "")}
                    for p in wiki_pages
                    if p.get("type") == target_type
                ][:5]
        sections_preview.append({
            "title": section.title,
            "section_type": section.section_type,
            "required": section.required,
            "matched_count": len(matched),
            "matched_titles": [m["title"] for m in matched[:5]],
        })

    return {
        "template_id": body.template_id,
        "template_name": template.name,
        "wiki_scope": body.wiki_scope,
        "wiki_page_count": len(wiki_pages),
        "organize_by": body.organize_by,
        "sections": sections_preview,
        "sections_total": len(template.sections),
        "matched_total": sum(s["matched_count"] for s in sections_preview),
    }


@router.post("/output/recall", dependencies=[Depends(verify_token)])
async def output_recall(body: RecallRequest) -> dict:
    """输入文档生成目标 → 自动召回相关 Wiki 页面

    P0-fix v2: 文档生成参考问答模式——先输入目标，
    系统自动召回相关 wiki 页面（三路召回 + RRF 融合），
    人工可再筛选后套模板组织。
    """
    from app.knowledge.wiki_query import recall_pages

    hits = await recall_pages(body.goal, limit=body.limit)
    pages = [
        {
            "slug": h.slug,
            "title": h.title,
            "type": h.type,
            "score": round(h.score, 2),
            "snippet": h.snippet[:200],
        }
        for h in hits
    ]
    return {
        "goal": body.goal,
        "recalled_count": len(pages),
        "pages": pages,
    }


# ── 已生成文档 API ──

@router.get("/output/docs")
async def output_docs() -> dict:
    """列出所有已生成文档"""
    generator = DocumentGenerator()
    docs = generator.list_generated()
    return {"count": len(docs), "docs": docs}


@router.get("/output/docs/{doc_id}")
async def output_doc_get(doc_id: str) -> dict:
    """获取已生成文档"""
    generator = DocumentGenerator()
    doc = generator.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, f"文档不存在: {doc_id}")
    return {
        "doc_id": doc.doc_id,
        "content": doc.content,
        "generated_at": doc.generated_at,
        "file_path": doc.file_path,
    }


@router.get("/output/docs/{doc_id}/download")
async def output_doc_download(
    doc_id: str,
    format: str = "markdown",
):
    """下载已生成文档（P0-fix: 支持 markdown | docx | html 格式）"""
    generator = DocumentGenerator()
    doc = generator.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, f"文档不存在: {doc_id}")
    ext = ".md"
    media_type = "text/markdown"
    content: str | bytes = doc.content
    if format == "docx":
        try:
            from app.export.exporter import Exporter

            data = Exporter().to_docx(doc.title or doc_id, doc.content)
            ext = ".docx"
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            content = data
        except Exception:  # noqa: BLE001
            format = "markdown"  # 降级
    elif format == "html":
        try:
            from app.export.exporter import Exporter

            data = Exporter().to_html(doc.title or doc_id, doc.content)
            ext = ".html"
            media_type = "text/html"
            content = data
        except Exception:  # noqa: BLE001
            format = "markdown"  # 降级
    elif format == "pdf":
        try:
            from app.export.exporter import Exporter

            data = Exporter().export(doc.title or doc_id, doc.content, "pdf")[0]
            ext = ".pdf"
            media_type = "application/pdf"
            content = data
        except Exception:  # noqa: BLE001
            format = "markdown"  # 降级（wkhtmltopdf 未安装时）
    elif format == "okf":
        try:
            from app.export.exporter import Exporter

            data = Exporter().to_okf(doc.title or doc_id, doc.content)
            ext = ".okf.md"
            media_type = "text/markdown"
            content = data
        except Exception:  # noqa: BLE001
            format = "markdown"  # 降级
    return PlainTextResponse(
        content=content if isinstance(content, str) else content.decode("utf-8", errors="replace"),
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename={doc_id}{ext}"},
    )


@router.delete("/output/docs/{doc_id}", dependencies=[Depends(verify_token)])
async def output_doc_delete(doc_id: str) -> dict:
    """删除已生成文档（P0-fix: 删除文件 + 生成记录）"""
    generator = DocumentGenerator()
    doc = generator.get_document(doc_id)
    if doc is None:
        raise HTTPException(404, f"文档不存在: {doc_id}")
    generator.delete_document(doc_id)
    return {"deleted": True, "doc_id": doc_id}


# ── 经验蒸馏 API ──

@router.post("/output/experience/distill", dependencies=[Depends(verify_token)])
async def output_experience_distill(body: DistillRequest) -> dict:
    """从 Wiki 页面蒸馏运维经验模式

    批量分析 Wiki 页面，识别重复故障模式、最佳实践、反模式等。
    结果可作为经验页面保存到 Wiki。
    """
    from app.core.llm import ChatMessage, get_llm_client
    from app.knowledge import (
        ExperienceDistiller,
        list_wiki_pages,
        rebuild_index,
    )
    from app.storage import get_version_control

    # 收集页面摘要
    all_pages = list_wiki_pages(limit=200)
    if body.wiki_slugs:
        all_pages = [p for p in all_pages if p.get("slug") in body.wiki_slugs]

    summaries = [
        {
            "slug": p.get("slug", ""),
            "title": p.get("title", ""),
            "type": p.get("type", "concept"),
            "tags": p.get("tags", []),
            "summary": (p.get("content", "") or "")[:500],
            "entities": [],
            "incident_count": 1 if p.get("type") == "incident" else 0,
        }
        for p in all_pages
    ]

    if len(summaries) < 3:
        raise HTTPException(400, "需要至少 3 个 Wiki 页面才能蒸馏经验")

    # 蒸馏
    llm = get_llm_client()
    async def distill_llm_call(prompt: str) -> str:
        resp = await llm.chat(messages=[ChatMessage(role="user", content=prompt)])
        return resp.text or ""
    distiller = ExperienceDistiller(llm_call=distill_llm_call if body.use_llm else None)
    result = await distiller.distill(
        summaries,
        use_llm=body.use_llm and distill_llm_call is not None,
    )

    # 保存经验页面到 Wiki
    vc = get_version_control()
    saved_slugs: list[str] = []
    for ep in result.experience_pages:
        slug = ep["slug"]
        content = f"---\nslug: {slug}\ntitle: {ep['title']}\ntype: concept\ntags: {ep['tags']}\nreview_status: auto\ncreated_at: {result.generated_at}\nupdated_at: {result.generated_at}\n---\n\n{ep['body_md']}"
        vc.save_version(
            doc_key=f"wiki:{slug}",
            title=ep["title"],
            content=content,
            author="experience_distiller",
            change_summary="经验蒸馏自动生成",
        )
        saved_slugs.append(slug)

    # 重建索引
    rebuild_index()

    return {
        "generated_at": result.generated_at,
        "source_pages": result.source_page_count,
        "insights_count": len(result.insights),
        "saved_slugs": saved_slugs,
        "stats": result.stats,
        "insights": [
            {
                "type": i.insight_type,
                "title": i.title,
                "slug": i.slug,
                "severity": i.severity,
                "source_slugs": i.source_slugs,
            }
            for i in result.insights
        ],
    }


# ── 目录树生成 API ──

@router.post("/output/index/rebuild", dependencies=[Depends(verify_token)])
async def output_index_rebuild() -> dict:
    """使用 IndexGenerator 重建 Wiki 目录树"""
    from app.core.llm import ChatMessage, get_llm_client
    from app.knowledge import IndexGenerator, list_wiki_pages

    pages = list_wiki_pages(limit=200)
    summaries = [
        {
            "slug": p.get("slug", ""),
            "title": p.get("title", ""),
            "type": p.get("type", "concept"),
            "tags": p.get("tags", []),
            "summary": (p.get("content", "") or "")[:300],
        }
        for p in pages
    ]

    llm = get_llm_client()
    async def index_llm_call(prompt: str) -> str:
        resp = await llm.chat(messages=[ChatMessage(role="user", content=prompt)])
        return resp.text or ""
    generator = IndexGenerator(llm_call=index_llm_call)
    tree = await generator.generate(summaries)

    # 保存为 index 页面
    from app.storage import get_version_control
    index_md = tree.to_markdown()
    vc = get_version_control()
    vc.save_version(
        doc_key="wiki:index",
        title="Wiki 知识库目录",
        content=index_md,
        author="index_generator",
        change_summary="IndexGenerator 自动重建",
    )

    return {
        "total_pages": tree.total_pages,
        "root_count": len(tree.roots),
        "orphan_count": len(tree.orphan_pages),
        "stats": tree.stats,
        "index_md": index_md[:2000],
    }

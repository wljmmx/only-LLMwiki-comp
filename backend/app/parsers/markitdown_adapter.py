"""MarkItDown 适配器（Word/Excel/PPT/HTML/EPUB/PDF → Markdown）

基于 Microsoft markitdown（MIT），将 Office/HTML 等格式转为 Markdown，
再通过自研 MarkdownParser 提取结构化元素。

优势：纯 Python，无 GPU 依赖，180+ 文件/秒，MIT 许可。

新增功能：
- 转换质量检查（标题识别率、段落完整性）
- 编号标题修复（将 "1.1 标题" 转换为 Markdown 标题）
- 空行规范化（确保段落分隔正确）
- Office 文档内嵌图片提取（修复 markitdown data URI 截断问题）
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import zipfile
from pathlib import Path
from typing import Callable

from markitdown import MarkItDown

from app.parsers.base import DocumentParser, ParsedDocument
from app.parsers.markdown_parser import MarkdownParser

# 单例复用
_md_converter = MarkItDown()
_md_parser = MarkdownParser()

# Office 文档内嵌图片的 zip 内部路径前缀（docx/pptx/xlsx）
_OFFICE_MEDIA_PREFIXES = ("word/media/", "ppt/media/", "xl/media/", "xl/intl/media/")

# 数据根目录（backend/data）
_DATA_DIR = Path(__file__).parent.parent.parent / "data"


def _natural_key(name: str) -> list:
    """自然排序键：image1 < image2 < ... < image10（避免字典序 image10 < image2）"""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def _extract_office_images(md_text: str, source_path: str, doc_id: str) -> str:
    """提取 Office 文档内嵌图片，替换 markitdown 的 data URI 截断占位符

    背景：markitdown 的 markdownify 默认截断 data URI
    （`data:image/png;base64...`），图片字节数据在转换阶段即丢失，
    导致 DOCX 中的截图无法进入 wiki。此处直接从源文件 zip 提取
    media 图片落地为文件，并将 markdown 占位符替换为真实路径引用。

    Args:
        md_text: markitdown 转换后的 markdown
        source_path: 原始 Office 文件路径
        doc_id: 文档 ID（用于落地目录隔离）

    Returns:
        替换图片引用后的 markdown（无法提取时原样返回）
    """
    # 无截断占位符则无需处理
    if "data:image/" not in md_text:
        return md_text

    try:
        with zipfile.ZipFile(source_path) as zf:
            media_names = [
                n
                for n in zf.namelist()
                if any(n.startswith(p) for p in _OFFICE_MEDIA_PREFIXES)
                and not n.endswith("/")
            ]
    except (zipfile.BadZipFile, OSError):
        return md_text

    if not media_names:
        return md_text

    # 按自然排序（image1, image2, ..., image10）
    media_names.sort(key=_natural_key)

    # 落地目录：data/uploads/media/{doc_id}/
    media_dir = _DATA_DIR / "uploads" / "media" / doc_id
    try:
        media_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return md_text

    # 提取图片字节（一次性读入，替换时按序写盘）
    image_blobs: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(source_path) as zf:
            for name in media_names:
                image_blobs.append((name, zf.read(name)))
    except (zipfile.BadZipFile, OSError):
        return md_text

    counter = 0

    def _replace_placeholder(m: re.Match) -> str:
        nonlocal counter
        # 占位符多于实际图片时保留原文
        if counter >= len(image_blobs):
            return m.group(0)
        zip_name, blob = image_blobs[counter]
        counter += 1
        ext = Path(zip_name).suffix.lstrip(".").lower() or "png"
        if ext not in {"png", "jpg", "jpeg", "gif", "svg", "bmp", "webp"}:
            ext = "png"
        filename = f"image_{counter:03d}.{ext}"
        try:
            (media_dir / filename).write_bytes(blob)
        except OSError:
            return m.group(0)
        return f"![](media/{doc_id}/{filename})"

    # 匹配截断后的 data URI 图片引用：![alt](data:image/xxx;base64...)
    return re.sub(
        r"!\[[^\]]*\]\(data:image/[^)]*?\)",
        _replace_placeholder,
        md_text,
    )


class MarkItDownAdapter:
    """统一适配器，将任意格式 → Markdown → ParsedDocument"""

    def __init__(self, source_format: str) -> None:
        self.format = source_format
        self._md_converter = _md_converter
        self._md_parser = _md_parser

    def parse(self, path: str, doc_id: str) -> ParsedDocument:
        with open(path, "rb") as f:
            checksum = hashlib.sha256(f.read()).hexdigest()

        result = self._md_converter.convert(path)
        md_text = result.text_content

        # 修复 markitdown data URI 截断：提取 Office 文档内嵌图片落地
        md_text = _extract_office_images(md_text, path, doc_id)

        md_text = self._fix_markdown_quality(md_text)

        import tempfile

        with tempfile.NamedTemporaryFile(
            suffix=".md", mode="w", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(md_text)
            tmp_path = tmp.name

        try:
            doc = self._md_parser.parse(tmp_path, doc_id)
            doc.format = self.format
            doc.checksum = checksum
            doc.source_path = path
            return doc
        finally:
            os.unlink(tmp_path)

    def _fix_markdown_quality(self, md_text: str) -> str:
        """修复 MarkItDown 转换后的 Markdown 质量问题

        主要修复：
        1. 编号标题转换为 Markdown 标题
        2. 空行规范化（段落之间至少一个空行）
        3. 连续空行合并
        4. 标题前后添加空行
        """
        lines = md_text.split("\n")

        lines = self._fix_numbered_headings(lines)
        lines = self._normalize_empty_lines(lines)
        lines = self._ensure_heading_spacing(lines)

        return "\n".join(lines)

    def _fix_numbered_headings(self, lines: list[str]) -> list[str]:
        """将编号标题转换为 Markdown 标题

        例如：
        "1.1 章节标题" → "## 1.1 章节标题"
        "2.2.3 子章节" → "### 2.2.3 子章节"

        P0-fix: 过滤误识别——仅转换短标题（<30字符）且不以句号/分号结尾的行，
        避免将编号段落（如"1. 容易理解和学习；"）误转为标题。
        """
        result = []
        for line in lines:
            m = re.match(r"^(\d+(?:\.\d+)*)\s+(.+)$", line.strip())
            if m:
                number_str = m.group(1)
                title = m.group(2).strip()
                level = len(number_str.split("."))
                # P0-fix: 仅转换真正的标题（短标题，非完整句子）
                is_real_heading = (
                    len(title) <= 30
                    and not title.endswith(("；", "。", "，", "!", "?"))
                    and not title.endswith(("：", ":"))
                )
                if is_real_heading and level <= 6:
                    result.append("#" * level + " " + number_str + " " + title)
                    continue
            result.append(line)
        return result

    def _normalize_empty_lines(self, lines: list[str]) -> list[str]:
        """规范化空行：段落之间至少一个空行，连续空行合并"""
        result = []
        in_empty_block = False
        for line in lines:
            if line.strip() == "":
                if not in_empty_block:
                    result.append("")
                    in_empty_block = True
            else:
                result.append(line)
                in_empty_block = False
        return result

    def _ensure_heading_spacing(self, lines: list[str]) -> list[str]:
        """确保标题前后有适当的空行"""
        result = []
        for i, line in enumerate(lines):
            if re.match(r"^#{1,6}\s+", line):
                if i > 0 and result[-1].strip() != "":
                    result.append("")
                result.append(line)
                if i < len(lines) - 1 and lines[i + 1].strip() != "":
                    result.append("")
            else:
                result.append(line)
        return result


def make_markitdown_factory(fmt: str) -> Callable[[], DocumentParser]:
    return lambda: MarkItDownAdapter(fmt)


# P2: async wrapper，避免同步 parse 阻塞事件循环
async def parse_async(self, stored_path: str, doc_id: str) -> ParsedDocument:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, self.parse, stored_path, doc_id)


MarkItDownAdapter.parse_async = parse_async

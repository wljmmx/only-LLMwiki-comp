"""导出功能（P1-4）

支持将生成的文档导出为 Markdown / HTML / 纯文本格式。
PDF 导出需要额外依赖（wkhtmltopdf），可选。
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import structlog

logger = structlog.get_logger()


class Exporter:
    """文档导出器"""

    def to_markdown(self, title: str, content: str) -> bytes:
        """导出为 Markdown"""
        header = f"# {title}\n\n"
        return (header + content).encode("utf-8")

    def to_html(self, title: str, content: str, include_css: bool = True) -> bytes:
        """导出为 HTML（带基本样式）"""
        css = ""
        if include_css:
            css = """<style>
            body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                   max-width: 800px; margin: 40px auto; padding: 20px;
                   color: #333; line-height: 1.6; }
            h1 { color: #1a1a2e; border-bottom: 2px solid #16213e; padding-bottom: 10px; }
            h2 { color: #16213e; margin-top: 30px; }
            h3 { color: #0f3460; }
            code { background: #f4f4f4; padding: 2px 6px; border-radius: 3px;
                   font-family: 'Fira Code', monospace; font-size: 0.9em; }
            pre { background: #1e1e2e; color: #cdd6f4; padding: 16px;
                  border-radius: 8px; overflow-x: auto; }
            pre code { background: none; color: inherit; }
            table { border-collapse: collapse; width: 100%; margin: 16px 0; }
            th, td { border: 1px solid #ddd; padding: 8px 12px; text-align: left; }
            th { background: #f0f0f0; font-weight: 600; }
            blockquote { border-left: 4px solid #16213e; margin: 16px 0;
                        padding: 8px 16px; background: #f8f9fa; color: #555; }
            a { color: #0f3460; }
            </style>"""

        body_html = self._markdown_to_html(content)
        full_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)}</title>
{css}
</head>
<body>
<h1>{html.escape(title)}</h1>
{body_html}
</body>
</html>"""
        return full_html.encode("utf-8")

    def to_text(self, title: str, content: str) -> bytes:
        """导出为纯文本"""
        import re

        # 去除 Markdown 标记
        text = re.sub(r"^#+\s+", "", content, flags=re.MULTILINE)
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
        text = re.sub(r"`(.+?)`", r"\1", text)
        text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
        text = re.sub(r"^>\s+", "", text, flags=re.MULTILINE)
        text = re.sub(r"^[-*]\s+", "  - ", text, flags=re.MULTILINE)
        return f"{title}\n{'=' * len(title)}\n\n{text}".encode("utf-8")

    def to_docx(self, title: str, content: str) -> bytes:
        """导出为 Word 文档（.docx），保留章节层次结构

        将 Markdown 内容按标题层级映射为 Word 内置样式：
        - # → Heading 1（文档主标题）
        - ## → Heading 2（章节）
        - ### → Heading 3（小节）
        - 列表 → List Bullet / List Number
        - 代码块 → 等宽字体段落
        - 表格 → Word 表格
        - 引用 → 缩进斜体段落
        """
        import io

        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Inches, Pt, RGBColor

        doc = Document()

        # 全局字体设置
        style = doc.styles["Normal"]
        style.font.name = "Calibri"
        style.font.size = Pt(11)

        # 文档主标题
        h = doc.add_heading(title, level=0)
        h.alignment = WD_ALIGN_PARAGRAPH.CENTER

        lines = content.split("\n")
        in_code_block = False
        code_lines: list[str] = []
        table_rows: list[list[str]] = []
        in_table = False

        def flush_table():
            nonlocal table_rows, in_table
            if not table_rows:
                in_table = False
                return
            ncols = max(len(r) for r in table_rows)
            table = doc.add_table(rows=len(table_rows), cols=ncols)
            table.style = "Light Grid Accent 1"
            for i, row in enumerate(table_rows):
                for j in range(ncols):
                    cell_text = row[j] if j < len(row) else ""
                    cell = table.rows[i].cells[j]
                    cell.text = cell_text
                    if i == 0:
                        for p in cell.paragraphs:
                            for run in p.runs:
                                run.bold = True
            table_rows = []
            in_table = False

        def flush_code():
            nonlocal code_lines, in_code_block
            if not code_lines:
                in_code_block = False
                return
            p = doc.add_paragraph()
            run = p.add_run("\n".join(code_lines))
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
            p.paragraph_format.left_indent = Inches(0.3)
            code_lines = []
            in_code_block = False

        for line in lines:
            stripped = line.strip()

            # 代码块
            if stripped.startswith("```"):
                if in_code_block:
                    flush_code()
                else:
                    if in_table:
                        flush_table()
                    in_code_block = True
                continue
            if in_code_block:
                code_lines.append(line)
                continue

            # 图片：![alt](url)
            img_match = re.match(r"^!\[([^\]]*)\]\((.+?)\)\s*$", stripped)
            if img_match:
                if in_table:
                    flush_table()
                alt = img_match.group(1)
                url = img_match.group(2)
                self._add_image(doc, url, alt)
                continue

            # 表格
            if stripped.startswith("|") and stripped.endswith("|"):
                if not in_table:
                    in_table = True
                    table_rows = []
                # 跳过分隔行 |---|---|
                if re.match(r"^\|[\s:\-]+\|", stripped):
                    continue
                cells = [c.strip() for c in stripped.strip("|").split("|")]
                table_rows.append(cells)
                continue
            elif in_table:
                flush_table()

            # 标题（章节层次映射）
            if line.startswith("### "):
                doc.add_heading(line[4:].strip(), level=3)
                continue
            if line.startswith("## "):
                doc.add_heading(line[3:].strip(), level=2)
                continue
            if line.startswith("# "):
                doc.add_heading(line[2:].strip(), level=1)
                continue

            # 引用
            if line.startswith("> "):
                text = line[2:].strip()
                p = doc.add_paragraph()
                run = p.add_run(text)
                run.italic = True
                run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
                p.paragraph_format.left_indent = Inches(0.4)
                continue

            # 无序列表
            if re.match(r"^[-*]\s", line):
                text = re.sub(r"^[-*]\s", "", line).strip()
                text = self._strip_inline_md(text)
                doc.add_paragraph(text, style="List Bullet")
                continue

            # 有序列表
            m = re.match(r"^(\d+)\.\s+(.+)", line)
            if m:
                text = self._strip_inline_md(m.group(2).strip())
                doc.add_paragraph(text, style="List Number")
                continue

            # 空行
            if not stripped:
                continue

            # 公式块（$$...$$）
            if stripped.startswith("$$") and stripped.endswith("$$") and len(stripped) > 4:
                formula = stripped[2:-2].strip()
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                run = p.add_run(formula)
                run.font.name = "Cambria Math"
                run.font.size = Pt(12)
                run.italic = True
                continue

            # 普通段落（含行内公式 $...$）
            text = self._strip_inline_md(stripped)
            if text:
                # 处理行内公式 $...$
                if "$" in text:
                    p = doc.add_paragraph()
                    parts = re.split(r"(\$[^$]+\$)", text)
                    for part in parts:
                        if part.startswith("$") and part.endswith("$") and len(part) > 2:
                            run = p.add_run(part[1:-1])
                            run.font.name = "Cambria Math"
                            run.italic = True
                        else:
                            p.add_run(part)
                else:
                    doc.add_paragraph(text)

        if in_table:
            flush_table()
        if in_code_block:
            flush_code()

        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    @staticmethod
    def _add_image(doc, url: str, alt: str = "") -> None:
        """将图片嵌入 Word 文档

        支持 HTTP/HTTPS URL 和本地文件路径。
        下载失败或文件不存在时插入占位文本。
        """
        from docx.shared import Inches

        img_bytes = None
        try:
            if url.startswith(("http://", "https://")):
                import requests as _req

                resp = _req.get(url, timeout=15)
                if resp.status_code == 200:
                    img_bytes = resp.content
            else:
                # 本地文件路径
                from pathlib import Path as _P
                p = _P(url)
                if p.exists():
                    img_bytes = p.read_bytes()
        except Exception:
            img_bytes = None

        if img_bytes:
            try:
                import io as _io
                doc.add_picture(_io.BytesIO(img_bytes), width=Inches(5.5))
                if alt:
                    doc.paragraphs[-1].add_run(f"\n{alt}").italic = True
            except Exception:
                doc.add_paragraph(f"[图片无法嵌入: {alt or url}]")
        else:
            doc.add_paragraph(f"[图片缺失: {alt or url}]")

    @staticmethod
    def _strip_inline_md(text: str) -> str:
        """去除行内 Markdown 标记（粗体/代码/链接）"""
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
        text = re.sub(r"`(.+?)`", r"\1", text)
        text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
        return text

    def to_okf(
        self,
        title: str,
        content: str,
        *,
        doc_type: str = "document",
        resource: str = "",
    ) -> bytes:
        """导出为 OKF (Open Knowledge Format) v0.1 概念文件

        P0-fix: 文档生成的 OKF 输出——给文档组装 OKF frontmatter
        （type/title/description/resource/timestamp），正文保留 Markdown。
        """
        from app.knowledge.okf_adapter import normalize_frontmatter_for_okf

        # 文档本身无 frontmatter，构造 meta
        meta = {
            "type": doc_type,
            "title": title,
        }
        normalized = normalize_frontmatter_for_okf(meta, content, title)
        if resource:
            normalized["resource"] = resource

        import yaml

        clean = {k: v for k, v in normalized.items() if v is not None}
        fm = yaml.safe_dump(clean, allow_unicode=True, sort_keys=False).strip()
        okf_md = f"---\n{fm}\n---\n\n{content.strip()}\n"
        return okf_md.encode("utf-8")

    def export(
        self,
        title: str,
        content: str,
        fmt: str = "markdown",
    ) -> tuple[bytes, str, str]:
        """导出文档

        Returns:
            (content_bytes, media_type, file_extension)
        """
        if fmt == "markdown" or fmt == "md":
            return self.to_markdown(title, content), "text/markdown", ".md"
        elif fmt == "okf":
            return self.to_okf(title, content), "text/markdown", ".md"
        elif fmt == "html":
            return self.to_html(title, content), "text/html", ".html"
        elif fmt == "text" or fmt == "txt":
            return self.to_text(title, content), "text/plain", ".txt"
        elif fmt == "pdf":
            return self._to_pdf(title, content), "application/pdf", ".pdf"
        elif fmt == "docx" or fmt == "word":
            return self.to_docx(title, content), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"
        else:
            raise ValueError(f"不支持的导出格式: {fmt}")

    def _markdown_to_html(self, md: str) -> str:
        """简易 Markdown → HTML 转换（不依赖外部库）"""
        import re

        lines = md.split("\n")
        html_parts: list[str] = []
        in_code_block = False
        in_list = False
        in_table = False
        table_rows: list[str] = []

        for line in lines:
            # 代码块
            if line.strip().startswith("```"):
                if in_code_block:
                    html_parts.append("</code></pre>")
                    in_code_block = False
                else:
                    lang = line.strip()[3:]
                    html_parts.append(f'<pre><code class="{lang}">')
                    in_code_block = True
                continue
            if in_code_block:
                html_parts.append(html.escape(line))
                continue

            # 表格
            if line.strip().startswith("|"):
                table_rows.append(line.strip())
                in_table = True
                continue
            elif in_table:
                # 表格结束
                if table_rows:
                    html_parts.append(self._render_table(table_rows))
                    table_rows = []
                in_table = False

            # 标题
            if line.startswith("### "):
                html_parts.append(f"<h3>{html.escape(line[4:])}</h3>")
                continue
            if line.startswith("## "):
                if in_list:
                    html_parts.append("</ul>")
                    in_list = False
                html_parts.append(f"<h2>{html.escape(line[3:])}</h2>")
                continue
            if line.startswith("# "):
                if in_list:
                    html_parts.append("</ul>")
                    in_list = False
                html_parts.append(f"<h2>{html.escape(line[2:])}</h2>")
                continue

            # 引用
            if line.startswith("> "):
                html_parts.append(f"<blockquote>{html.escape(line[2:])}</blockquote>")
                continue

            # 列表
            if re.match(r"^[-*]\s", line):
                if not in_list:
                    html_parts.append("<ul>")
                    in_list = True
                html_parts.append(f"<li>{html.escape(line[2:])}</li>")
                continue
            elif in_list:
                html_parts.append("</ul>")
                in_list = False

            # 空行
            if not line.strip():
                continue

            # 普通段落
            # 处理行内代码和粗体
            text = html.escape(line)
            text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
            text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
            text = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', text)
            html_parts.append(f"<p>{text}</p>")

        # 收尾
        if in_list:
            html_parts.append("</ul>")
        if in_code_block:
            html_parts.append("</code></pre>")
        if table_rows:
            html_parts.append(self._render_table(table_rows))

        return "\n".join(html_parts)

    def _render_table(self, rows: list[str]) -> str:
        """渲染 Markdown 表格为 HTML"""
        html_rows = []
        for i, row in enumerate(rows):
            # 跳过分隔行 |---|---|
            if re.match(r"^\|[\s:\-]+\|", row):
                continue
            cells = [c.strip() for c in row.strip("|").split("|")]
            tag = "th" if i == 0 else "td"
            tds = "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in cells)
            html_rows.append(f"<tr>{tds}</tr>")
        return f"<table>{''.join(html_rows)}</table>"

    def _to_pdf(self, title: str, content: str) -> bytes:
        """导出 PDF

        优先 reportlab（含 CJK 字体支持，无需外部依赖），
        降级 wkhtmltopdf（需要系统安装）。
        """
        # 方案 1：reportlab（内置中文字体 STSong-Light）
        try:
            import io

            from reportlab.lib import colors
            from reportlab.lib.enums import TA_LEFT
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from reportlab.platypus import (
                Paragraph,
                SimpleDocTemplate,
                Spacer,
            )

            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

            buf = io.BytesIO()
            doc = SimpleDocTemplate(
                buf, pagesize=A4,
                leftMargin=50, rightMargin=50, topMargin=60, bottomMargin=60,
                title=title,
            )

            styles = getSampleStyleSheet()
            h1 = ParagraphStyle(
                "CnH1", parent=styles["Heading1"], fontName="STSong-Light",
                fontSize=18, spaceAfter=12, textColor=colors.HexColor("#1a1a2e"),
            )
            h2 = ParagraphStyle(
                "CnH2", parent=styles["Heading2"], fontName="STSong-Light",
                fontSize=14, spaceBefore=12, spaceAfter=6,
                textColor=colors.HexColor("#16213e"),
            )
            h3 = ParagraphStyle(
                "CnH3", parent=styles["Heading3"], fontName="STSong-Light",
                fontSize=12, spaceBefore=8, spaceAfter=4,
                textColor=colors.HexColor("#0f3460"),
            )
            body = ParagraphStyle(
                "CnBody", parent=styles["BodyText"], fontName="STSong-Light",
                fontSize=10.5, leading=16, alignment=TA_LEFT,
            )
            quote = ParagraphStyle(
                "CnQuote", parent=body, leftIndent=20, textColor=colors.HexColor("#555555"),
            )

            def esc(t: str) -> str:
                return (
                    t.replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                )

            story: list = []
            story.append(Paragraph(esc(title), h1))
            story.append(Spacer(1, 6))

            in_code = False
            code_buf: list[str] = []
            for raw_line in content.split("\n"):
                line = raw_line.rstrip()
                stripped = line.strip()

                # 代码块
                if stripped.startswith("```"):
                    if in_code:
                        story.append(Paragraph(
                            "<pre>%s</pre>" % esc("\n".join(code_buf)),
                            ParagraphStyle(
                                "CnCode", parent=body, fontName="Helvetica",
                                backColor=colors.HexColor("#f4f4f4"),
                                borderPadding=6, fontSize=9, leading=13,
                            ),
                        ))
                        code_buf = []
                        in_code = False
                    else:
                        in_code = True
                    continue
                if in_code:
                    code_buf.append(line)
                    continue

                # 标题
                if stripped.startswith("### "):
                    story.append(Paragraph(esc(stripped[4:]), h3))
                    continue
                if stripped.startswith("## "):
                    story.append(Paragraph(esc(stripped[3:]), h2))
                    continue
                if stripped.startswith("# "):
                    story.append(Paragraph(esc(stripped[2:]), h2))
                    continue

                # 引用
                if stripped.startswith("> "):
                    story.append(Paragraph(esc(stripped[2:]), quote))
                    continue

                # 列表
                if stripped.startswith(("- ", "* ")):
                    story.append(Paragraph("• " + esc(stripped[2:]), body))
                    continue
                m = re.match(r"^(\d+)\.\s+(.+)$", stripped)
                if m:
                    story.append(Paragraph(f"{m.group(1)}. {esc(m.group(2))}", body))
                    continue

                # 空行
                if not stripped:
                    continue

                # 普通段落（表格行跳过——reportlab 表格解析成本高）
                if stripped.startswith("|"):
                    continue
                story.append(Paragraph(esc(stripped), body))

            if in_code and code_buf:
                story.append(Paragraph(
                    "<pre>%s</pre>" % esc("\n".join(code_buf)),
                    ParagraphStyle(
                        "CnCode", parent=body, fontName="Helvetica",
                        backColor=colors.HexColor("#f4f4f4"),
                        borderPadding=6, fontSize=9, leading=13,
                    ),
                ))

            doc.build(story)
            return buf.getvalue()

        except ImportError:
            pass  # reportlab 不可用 → 降级 wkhtmltopdf
        except Exception:  # noqa: BLE001
            logger.warning("pdf_reportlab_failed", exc_info=True)

        # 方案 2：wkhtmltopdf（需要系统安装）
        try:
            import subprocess
            import tempfile

            html_content = self.to_html(title, content).decode("utf-8")
            with tempfile.NamedTemporaryFile(
                suffix=".html", delete=False, mode="w"
            ) as f:
                f.write(html_content)
                html_path = f.name
            pdf_path = html_path.replace(".html", ".pdf")
            subprocess.run(
                ["wkhtmltopdf", "--quiet", html_path, pdf_path],
                check=True,
                capture_output=True,
            )
            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()
            Path(html_path).unlink(missing_ok=True)
            Path(pdf_path).unlink(missing_ok=True)
            return pdf_bytes
        except FileNotFoundError:
            raise RuntimeError("PDF 导出失败：reportlab 与 wkhtmltopdf 均不可用")
        except Exception as e:
            raise RuntimeError(f"PDF 导出失败: {e}")


# 全局单例
_exporter: Exporter | None = None


def get_exporter() -> Exporter:
    global _exporter
    if _exporter is None:
        _exporter = Exporter()
    return _exporter

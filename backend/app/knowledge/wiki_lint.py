"""Wiki Lint / Health Check 引擎（P1-3）

Karpathy LLM Wiki 的健康检查防御层。LLM 编译的 wiki 是有损压缩（"知识漂移"），
漂移会沿引用链累积。Lint 是发现这些问题的第一道防线。

四类检测（AGENTS.md §七）：
1. **矛盾检测**（Contradictions）：同一概念在多个 wiki 页面有冲突描述
   - 例如：A 页面说"默认端口 80"，B 页面说"默认端口 8080"
   - S12-3 升级：regex 快速检测 + LLM 语义检测（可选）
2. **Stale 检测**：raw 文档 checksum 变化但 wiki 未重编译（P1-1 已实现，本模块复用）
3. **Orphan 检测**：wiki 页面无任何入链（P0-2 已实现，本模块复用）
4. **Missing Concept 检测**：死链 + 图谱实体无 wiki 页面

输出统一为 LintIssue，可推送至 ReviewQueue 人工裁定。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import structlog
import yaml

from app.knowledge.wiki_drift import list_stale_pages
from app.knowledge.wiki_index import _key_from_slug, list_wiki_pages
from app.knowledge.wikilink import (
    get_all_deadlinks,
    get_orphan_slugs,
    get_outlinks,
)
from app.storage.version_control import get_version_control

logger = structlog.get_logger()


# ────────── 数据模型 ──────────

# 严重度
SEV_INFO = "info"
SEV_WARN = "warn"
SEV_ERROR = "error"

# 问题类型
TYPE_CONTRADICTION = "contradiction"
TYPE_CONTRADICTION_SEMANTIC = "contradiction_semantic"  # S12-3 LLM 语义矛盾
TYPE_STALE = "stale"
TYPE_ORPHAN = "orphan"
TYPE_DEADLINK = "deadlink"
TYPE_MISSING_CONCEPT = "missing_concept"
TYPE_MISSING_CONCEPT_FROM_GRAPH = "missing_concept_from_graph"  # GS-3: 图谱实体无 wiki
TYPE_EMPTY_SECTION = "empty_section"
TYPE_MISSING_TYPE_SECTION = "missing_type_section"
TYPE_OKF_VIOLATION = "okf_violation"  # P2-1 OKF v0.1 合规违规


@dataclass
class LintIssue:
    """单个 lint 问题"""

    type: str  # TYPE_*
    severity: str  # SEV_*
    slug: str  # 受影响页面
    message: str
    detail: dict = field(default_factory=dict)


def compute_issue_key(issue_type: str, slug: str, message: str) -> str:
    """P1-12b: 派生 lint issue 的稳定标识

    lint issue 实时计算、无原生 ID，且 (type, slug) 不唯一（同 slug 可有多条
    missing_type_section，靠 message 区分）。用 sha1(type|slug|message)[:16]
    作为忽略表主键，保证幂等且跨调用稳定。
    """
    raw = f"{issue_type}|{slug}|{message}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class LintReport:
    """lint 报告"""

    issues: list[LintIssue] = field(default_factory=list)
    pages_checked: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    by_severity: dict[str, int] = field(default_factory=dict)
    # P1-12b: 被忽略的 issue 数（已从 issues/by_* 中扣除）
    ignored_count: int = 0

    def add(self, issue: LintIssue) -> None:
        self.issues.append(issue)
        self.by_type[issue.type] = self.by_type.get(issue.type, 0) + 1
        self.by_severity[issue.severity] = self.by_severity.get(issue.severity, 0) + 1

    def recompute(self) -> None:
        """根据当前 issues 重算 by_type / by_severity 计数"""
        self.by_type = {}
        self.by_severity = {}
        for issue in self.issues:
            self.by_type[issue.type] = self.by_type.get(issue.type, 0) + 1
            self.by_severity[issue.severity] = self.by_severity.get(issue.severity, 0) + 1

    def to_dict(self) -> dict:
        return {
            "pages_checked": self.pages_checked,
            "total_issues": len(self.issues),
            "ignored_count": self.ignored_count,
            "by_type": self.by_type,
            "by_severity": self.by_severity,
            "issues": [
                {
                    "issue_key": compute_issue_key(i.type, i.slug, i.message),
                    "type": i.type,
                    "severity": i.severity,
                    "slug": i.slug,
                    "message": i.message,
                    "detail": i.detail,
                }
                for i in self.issues
            ],
        }


# ────────── 类型必含章节规范（AGENTS.md §三）──────────

REQUIRED_SECTIONS: dict[str, list[str]] = {
    "entity": ["概述", "属性", "来源"],
    "concept": ["概述", "来源"],
    "incident": ["概述", "排查步骤", "处置方案", "来源"],
    "runbook": ["概述", "排查步骤", "处置方案", "来源"],
    "service": ["概述", "来源"],
    "host": ["概述", "来源"],
}

# "待 LLM 重编译补充"等模板兜底标记
TEMPLATE_PLACEHOLDER_RE = re.compile(r"待\s*(LLM|补全|人工)")


# ────────── 主入口 ──────────


def lint_all(*, include_stale: bool = True) -> LintReport:
    """运行全部 lint 检查

    Args:
        include_stale: 是否包含 stale 检测（依赖 wiki_drift，可关闭以加速）
    """
    report = LintReport()
    pages = list_wiki_pages(limit=10000)
    report.pages_checked = len(pages)

    # P0-fix: 排除 index-shard 系统导航页（自动生成的目录分片，非内容页，
    # 无需满足内容页章节/OKF 约束，避免大量误报）
    content_pages = [
        p for p in pages
        if p["type"] != "index-shard" and not p["slug"].startswith("index-")
    ]
    all_slugs = {p["slug"] for p in content_pages}
    all_slugs_with_index = all_slugs | {"index"}

    vc = get_version_control()

    # 加载每个页面的内容（避免重复 IO）
    page_contents: dict[str, str] = {}
    for p in content_pages:
        latest = vc.get_latest(_key_from_slug(p["slug"]))
        if latest:
            page_contents[p["slug"]] = latest["content"]

    # 1. 矛盾检测
    for issue in _check_contradictions(page_contents):
        report.add(issue)

    # 2. Stale 检测
    if include_stale:
        for stale in list_stale_pages():
            report.add(
                LintIssue(
                    type=TYPE_STALE,
                    severity=SEV_WARN,
                    slug=stale.slug,
                    message=f"raw 文档 {stale.source_doc_id} 已变化但 wiki 未重编译",
                    detail={
                        "source_doc_id": stale.source_doc_id,
                        "old_checksum": stale.old_checksum[:12],
                        "new_checksum": stale.new_checksum[:12],
                        "title": stale.title,
                        "type": stale.type,
                    },
                )
            )

    # 3. Orphan 检测
    orphans = get_orphan_slugs(all_slugs)
    for slug in orphans:
        report.add(
            LintIssue(
                type=TYPE_ORPHAN,
                severity=SEV_INFO,
                slug=slug,
                message="页面无任何入链，建议建立链接或归档",
            )
        )

    # 4. Missing Concept 检测（死链）
    dead = get_all_deadlinks(all_slugs_with_index)
    # 聚合：target → [source]
    dead_aggregated: dict[str, list[str]] = defaultdict(list)
    for d in dead:
        dead_aggregated[d.slug].append(d.source_slug)
    for target, sources in dead_aggregated.items():
        report.add(
            LintIssue(
                type=TYPE_MISSING_CONCEPT,
                severity=SEV_WARN,
                slug=target,
                message=f"被 {len(sources)} 个页面引用但页面不存在（死链）",
                detail={"cited_by": sources},
            )
        )

    # GS-3: 图谱实体缺失检测 — 图谱中有实体但 wiki 无对应页面
    try:
        from app.knowledge.graph_store import get_graph_store

        graph_store = get_graph_store()
        stats = graph_store.get_stats()
        if stats.get("total_entities", 0) > 0:
            # 获取所有图谱实体名称
            graph_entities = _get_graph_entity_names(graph_store)
            # 转换为 wiki slug 格式
            wiki_slug_set = all_slugs | {"index"}
            for ge_name in graph_entities:
                # 尝试多种 slug 映射方式
                candidate_slugs = _entity_to_wiki_slugs(ge_name)
                if not any(s in wiki_slug_set for s in candidate_slugs):
                    report.add(
                        LintIssue(
                            type=TYPE_MISSING_CONCEPT_FROM_GRAPH,
                            severity=SEV_WARN,
                            slug=candidate_slugs[0] if candidate_slugs else ge_name,
                            message=f"图谱实体 '{ge_name}' 无对应 wiki 页面，建议补全",
                            detail={
                                "graph_entity": ge_name,
                                "candidate_slugs": candidate_slugs,
                            },
                        )
                    )
    except Exception as e:
        logger.warning("wiki_lint_graph_missing_check_failed", error=str(e))

    # 5. 章节完整性 + 模板兜底检测
    for slug, content in page_contents.items():
        meta, body = _split_frontmatter(content)
        page_type = meta.get("type", "concept")
        page_severity = (
            SEV_WARN if meta.get("review_status") == "review_needed" else SEV_INFO
        )

        # 必含章节
        required = REQUIRED_SECTIONS.get(page_type, ["概述", "来源"])
        for sec in required:
            if not re.search(rf"^##\s+{sec}", body, re.MULTILINE):
                report.add(
                    LintIssue(
                        type=TYPE_MISSING_TYPE_SECTION,
                        severity=page_severity,
                        slug=slug,
                        message=f"{page_type} 类型页面缺少必含章节：{sec}",
                        detail={"page_type": page_type, "missing_section": sec},
                    )
                )

        # 模板兜底标记（LLM 未生成实质内容）
        placeholders = TEMPLATE_PLACEHOLDER_RE.findall(body)
        if placeholders:
            report.add(
                LintIssue(
                    type=TYPE_EMPTY_SECTION,
                    severity=SEV_INFO,
                    slug=slug,
                    message=f"页面含 {len(placeholders)} 处模板兜底标记，建议 LLM 重编译补全",
                    detail={"count": len(placeholders)},
                )
            )

    # 6. P2-1: OKF v0.1 合规检测
    try:
        from app.knowledge.okf_validator import to_lint_issues, validate_wiki

        okf_result = validate_wiki()
        for issue_dict in to_lint_issues(okf_result):
            report.add(
                LintIssue(
                    type=TYPE_OKF_VIOLATION,
                    severity=issue_dict["severity"],
                    slug=issue_dict["slug"],
                    message=issue_dict["message"],
                    detail=issue_dict["detail"],
                )
            )
    except Exception as e:
        logger.warning("wiki_lint_okf_check_failed", error=str(e))

    # P1-12b: 过滤已忽略的 issue（持久化在 lint_ignores 表）
    ignored_keys = _load_ignored_keys()
    if ignored_keys and report.issues:
        kept: list[LintIssue] = []
        ignored_count = 0
        for issue in report.issues:
            if compute_issue_key(issue.type, issue.slug, issue.message) in ignored_keys:
                ignored_count += 1
            else:
                kept.append(issue)
        if ignored_count:
            report.issues = kept
            report.recompute()
            report.ignored_count = ignored_count

    logger.info(
        "wiki_lint_done",
        pages=report.pages_checked,
        issues=len(report.issues),
        ignored=report.ignored_count,
        by_type=report.by_type,
    )
    return report


# ────────── 矛盾检测 ──────────

# 抽取"参数: 值"或"参数 = 值"模式
_PARAM_RE = re.compile(
    r"^\s*[-*]?\s*\*{0,2}([A-Za-z_][\w\- ]{0,40})\*{0,2}\s*[:：]\s*([^\n]+)",
    re.MULTILINE,
)


def _check_contradictions(page_contents: dict[str, str]) -> list[LintIssue]:
    """检测同一概念在多个页面的属性值冲突

    策略：
    - 抽取每个页面的"参数: 值"或"- **参数**: 值"行
    - 按"参数名"分组，比较各页面的值
    - 数值/枚举型完全不一致 → 标记矛盾
    """
    # param_name → [(slug, value)]
    param_values: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for slug, content in page_contents.items():
        _, body = _split_frontmatter(content)
        for m in _PARAM_RE.finditer(body):
            key = m.group(1).strip().strip("*").strip().lower()
            val = m.group(2).strip().rstrip("。.,;；")
            # 过滤太长或太短的无意义项
            if not key or len(key) < 2 or len(val) > 100:
                continue
            # 只保留看起来像参数（含数字/单位/路径/布尔）的值
            if not re.search(r"\d|true|false|yes|no|是|否|/|^\w+$", val, re.IGNORECASE):
                continue
            param_values[key].append((slug, val))

    # P0-fix: 编译元数据 / API 字段名黑名单——这些是文档结构字段
    # （不同 API 的字段本就有不同值），不构成"参数矛盾"误报
    _META_PARAM_BLACKLIST = {
        "checksum", "source_paragraph_index", "scope", "type", "msgid",
        "taxsum", "provincecode", "citycode", "buscount", "busprice",
        "businessdata", "contractprice", "costcentercode", "responsecentercode",
        "othersystemmainid", "writeoffinstancecode", "budgetset",
        "publiccustomerrepairdetailinfos", "version", "timestamp",
        "created_at", "updated_at", "slug", "title", "review_status",
        "stale", "tags", "sources", "resource", "description",
        # P0-fix: API 字段表通用字段名（key/value 对、布尔标记）——非配置参数
        "key", "value", "name", "desc", "found", "second", "data",
        "result", "msg", "code", "status", "message", "source_paragraph_found",
        "param", "params", "field", "fields", "item", "items",
        # HTTP/API 通用词（API 文档参数表高频字段名，非运维配置参数）
        "default_value", "oa", "shell", "url", "host",
        "body", "header", "path", "method", "type", "format", "length",
        "required", "nullable", "example", "default", "description",
        "feetype", "feetype", "fee", "contractprice", "contract_price",
    }

    issues: list[LintIssue] = []
    # 找矛盾：同一参数在 ≥2 个不同页面出现且值不一致
    for key, vals in param_values.items():
        if key in _META_PARAM_BLACKLIST:
            continue  # 编译元数据/API 字段——不同文档取值不同属正常
        if len(vals) < 2:
            continue
        # 按 slug 去重
        unique: dict[str, str] = {}
        for slug, v in vals:
            if slug not in unique:
                unique[slug] = v
        if len(unique) < 2:
            continue
        distinct_vals = set(unique.values())
        if len(distinct_vals) < 2:
            continue
        # 数值型矛盾优先报
        numeric_vals = [
            v for v in unique.values() if re.match(r"^\d+(\.\d+)?\s*\w*$", v)
        ]
        if len(numeric_vals) >= 2 and len(set(numeric_vals)) >= 2:
            issues.append(
                LintIssue(
                    type=TYPE_CONTRADICTION,
                    severity=SEV_ERROR,
                    slug=list(unique.keys())[0],
                    message=f"参数 '{key}' 在多个页面有冲突的数值：{dict(unique)}",
                    detail={"param": key, "values_per_page": unique},
                )
            )
        else:
            issues.append(
                LintIssue(
                    type=TYPE_CONTRADICTION,
                    severity=SEV_WARN,
                    slug=list(unique.keys())[0],
                    message=f"参数 '{key}' 在多个页面取值不一致：{dict(unique)}",
                    detail={"param": key, "values_per_page": unique},
                )
            )

    return issues


# ────────── 内部工具 ──────────


def _split_frontmatter(md: str) -> tuple[dict, str]:
    if not md.startswith("---"):
        return {}, md
    parts = md.split("---", 2)
    if len(parts) < 3:
        return {}, md
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    return meta, parts[2].lstrip("\n")


# ────────── S12-3 LLM 语义矛盾检测 ──────────


async def lint_all_async(
    *,
    include_stale: bool = True,
    include_semantic: bool = False,
    max_semantic_pairs: int = 10,
) -> LintReport:
    """异步 lint，支持 LLM 语义矛盾检测

    与 lint_all() 行为一致，额外支持 include_semantic 参数。
    LLM 不可用时自动降级为仅 regex 检测。

    Args:
        include_stale: 是否包含 stale 检测
        include_semantic: 是否启用 LLM 语义矛盾检测（成本较高）
        max_semantic_pairs: 限制 LLM 调用的最大页面配对数
    """
    # 复用同步实现完成 regex 部分
    report = lint_all(include_stale=include_stale)

    if not include_semantic:
        return report

    # 加载页面内容与元信息（排除 index-shard 系统导航页）
    pages = list_wiki_pages(limit=10000)
    vc = get_version_control()
    page_contents: dict[str, str] = {}
    page_metas: dict[str, dict] = {}
    for p in pages:
        if p["type"] == "index-shard" or p["slug"].startswith("index-"):
            continue
        latest = vc.get_latest(_key_from_slug(p["slug"]))
        if latest:
            page_contents[p["slug"]] = latest["content"]
            page_metas[p["slug"]] = p

    # 运行 LLM 语义检测
    try:
        semantic_issues = await _check_contradictions_semantic(
            page_contents, page_metas, max_pairs=max_semantic_pairs
        )
        for issue in semantic_issues:
            report.add(issue)
    except Exception as e:
        logger.warning("wiki_lint_semantic_failed", error=str(e))

    return report


async def _check_contradictions_semantic(
    page_contents: dict[str, str],
    page_metas: dict[str, dict],
    max_pairs: int = 10,
) -> list[LintIssue]:
    """LLM 辅助语义矛盾检测

    候选对筛选（避免 O(N²) LLM 调用）：
    - 共享至少一个 tag 的页面
    - 一个 outlink 到另一个

    P0-6: 批量调用 — 将所有候选对合并为一次 LLM 调用，而非逐对调用。
    """
    from app.core.llm import ChatMessage, get_llm_client

    llm = get_llm_client()

    # 收集候选对
    candidate_pairs = _collect_semantic_candidate_pairs(page_metas)
    if not candidate_pairs:
        return []

    # 限制对数（控制成本）
    candidate_pairs = candidate_pairs[:max_pairs]

    # P0-6: 批量构建 prompt — 将所有对合并为一次 LLM 调用
    pair_blocks: list[str] = []
    for i, (slug_a, slug_b) in enumerate(candidate_pairs):
        _, body_a = _split_frontmatter(page_contents[slug_a])
        _, body_b = _split_frontmatter(page_contents[slug_b])
        pair_blocks.append(
            f"## 对 {i + 1}：[[{slug_a}]] vs [[{slug_b}]]\n"
            f"### 页面 A\n{body_a[:1500]}\n\n"
            f"### 页面 B\n{body_b[:1500]}"
        )

    system = (
        "你是知识库审校员。判断每组 wiki 页面是否存在事实层面的矛盾。"
        "只关注可验证的事实冲突（数值、配置、流程、状态、关系），"
        "忽略措辞差异、详略差异、视角差异。"
    )
    prompt = (
        "请检查以下各组 wiki 页面是否存在事实矛盾。\n\n"
        + "\n\n".join(pair_blocks)
        + "\n\n# 输出格式\n"
        + "返回 JSON 数组，每项形如：\n"
        + '{"pair_index": 1, "slug_a": "...", "slug_b": "...", "conflicts": ['
        + '{"summary": "冲突概述", "evidence_a": "A 中的证据", "evidence_b": "B 中的证据"}]}\n'
        + "无矛盾的对不返回。只返回 JSON，不要其他文字。"
    )

    messages = [
        ChatMessage(role="system", content=system),
        ChatMessage(role="user", content=prompt),
    ]

    try:
        resp = await llm.chat(
            messages=messages,
            temperature=0.0,
            max_tokens=2000,
        )
        text = resp.text.strip()  # P1-3: LLMResponse 只有 .text 属性，.content 不存在
        # 清理 markdown 代码块
        if text.startswith("```"):
            text = re.sub(r"^```\w*\n?", "", text)
            text = re.sub(r"\n```\s*$", "", text)
        conflicts_data = json.loads(text)
        if not isinstance(conflicts_data, list):
            conflicts_data = []

        issues: list[LintIssue] = []
        for entry in conflicts_data:
            slug_a = entry.get("slug_a", "")
            slug_b = entry.get("slug_b", "")
            for c in entry.get("conflicts", []):
                issues.append(
                    LintIssue(
                        type=TYPE_CONTRADICTION_SEMANTIC,
                        severity=SEV_WARN,
                        slug=slug_a,
                        message=f"语义矛盾（与 [[{slug_b}]]）：{c.get('summary', '')}",
                        detail={
                            "other_slug": slug_b,
                            "conflicting_claim": c.get("summary", ""),
                            "evidence_a": c.get("evidence_a", ""),
                            "evidence_b": c.get("evidence_b", ""),
                            "detection": "semantic_llm_batch",
                        },
                    )
                )
        return issues

    except Exception as e:
        logger.warning("wiki_lint_semantic_batch_failed", error=str(e))
        return []


def _collect_semantic_candidate_pairs(
    page_metas: dict[str, dict],
) -> list[tuple[str, str]]:
    """收集可能存在矛盾的页面候选对

    规则：
    1. 共享至少一个 tag
    2. 一个页面 outlink 到另一个
    3. 排除自身对、重复对

    Returns:
        [(slug_a, slug_b), ...] 已去重
    """
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []

    # 规则 1: 共享 tag
    tag_to_slugs: dict[str, list[str]] = defaultdict(list)
    for slug, meta in page_metas.items():
        for tag in meta.get("tags", []) or []:
            tag_to_slugs[tag].append(slug)
    for slugs in tag_to_slugs.values():
        if len(slugs) < 2:
            continue
        for i, a in enumerate(slugs):
            for b in slugs[i + 1 :]:
                key = tuple(sorted([a, b]))
                if key not in seen:
                    seen.add(key)
                    pairs.append((a, b))

    # 规则 2: outlink
    for slug in page_metas:
        for ol in get_outlinks(slug):
            other = ol.target_slug
            if other == slug or other not in page_metas:
                continue
            key = tuple(sorted([slug, other]))
            if key not in seen:
                seen.add(key)
                pairs.append((slug, other))

    return pairs


def _parse_json_array(text: str) -> list[dict]:
    """容错解析 LLM 返回的 JSON 数组

    处理：
    - 去除 ```json ... ``` 代码块围栏
    - 提取首个 [ 到末尾 ] 之间的内容
    - 解析失败返回空列表
    """
    # 去除代码块围栏
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines)

    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end < 0 or end <= start:
        return []
    try:
        result = json.loads(text[start : end + 1])
        if isinstance(result, list):
            return [r for r in result if isinstance(r, dict)]
    except json.JSONDecodeError:
        pass
    return []


# ────────── 单条工具：缺失概念补全建议 ──────────


def suggest_missing_pages(limit: int = 20) -> list[dict]:
    """建议需要补全的缺失 wiki 页面（基于死链）

    Returns:
        [{slug, cited_by: [slug], priority}]
    """
    pages = list_wiki_pages(limit=10000)
    all_slugs = {p["slug"] for p in pages} | {"index"}
    dead = get_all_deadlinks(all_slugs)

    cited_count: dict[str, list[str]] = defaultdict(list)
    for d in dead:
        cited_count[d.slug].append(d.source_slug)

    suggestions = [
        {
            "slug": slug,
            "cited_by": sources,
            "priority": min(len(sources), 10),  # 被引用越多优先级越高
        }
        for slug, sources in cited_count.items()
    ]
    suggestions.sort(key=lambda x: x["priority"], reverse=True)
    return suggestions[:limit]


# ────────── P1-12b: lint issue 忽略持久化 ──────────


_LINT_DB_PATH = Path(__file__).parent.parent.parent / "data" / "wiki_lint.db"


def _get_lint_db() -> sqlite3.Connection:
    """获取 lint 忽略库连接（懒建表，复用项目既有 sqlite 惯例）"""
    _LINT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_LINT_DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lint_ignores (
            issue_key  TEXT PRIMARY KEY,
            type       TEXT NOT NULL,
            slug       TEXT NOT NULL,
            message    TEXT NOT NULL,
            reason     TEXT DEFAULT '',
            ignored_by TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    return conn


def ignore_issue(
    issue_key: str,
    *,
    type: str,
    slug: str,
    message: str,
    reason: str = "",
    ignored_by: str = "",
) -> dict:
    """忽略一个 lint issue（幂等：重复忽略仅更新 reason/ignored_by）"""
    conn = _get_lint_db()
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO lint_ignores (issue_key, type, slug, message, reason, ignored_by, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(issue_key) DO UPDATE SET
            reason = excluded.reason,
            ignored_by = excluded.ignored_by
        """,
        (issue_key, type, slug, message, reason, ignored_by, now),
    )
    conn.commit()
    conn.close()
    logger.info(
        "wiki_lint_issue_ignored", issue_key=issue_key, slug=slug, type=type
    )
    return {"issue_key": issue_key, "ignored": True}


def unignore_issue(issue_key: str) -> bool:
    """取消忽略一个 lint issue。返回是否确实删除了一条记录"""
    conn = _get_lint_db()
    cur = conn.execute("DELETE FROM lint_ignores WHERE issue_key = ?", (issue_key,))
    conn.commit()
    deleted = cur.rowcount > 0
    conn.close()
    if deleted:
        logger.info("wiki_lint_issue_unignored", issue_key=issue_key)
    return deleted


def list_ignored_issues() -> list[dict]:
    """列出所有已忽略的 lint issue（按忽略时间倒序）"""
    conn = _get_lint_db()
    rows = conn.execute(
        "SELECT issue_key, type, slug, message, reason, ignored_by, created_at "
        "FROM lint_ignores ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _load_ignored_keys() -> set[str]:
    """加载已忽略 issue 的 key 集合（供 lint_all 过滤）"""
    conn = _get_lint_db()
    rows = conn.execute("SELECT issue_key FROM lint_ignores").fetchall()
    conn.close()
    return {r["issue_key"] for r in rows}


# ────────── GS-3: 图谱实体缺失检测工具 ──────────


def _get_graph_entity_names(graph_store, limit: int = 500) -> list[str]:
    """从 Neo4j 获取所有实体名称"""
    try:
        driver = graph_store.driver
        with driver.session() as session:
            result = session.run(
                """
                MATCH (n:Entity)
                RETURN n.name AS name
                ORDER BY n.name
                LIMIT $limit
                """,
                limit=limit,
            )
            return [r["name"] for r in result]
    except Exception:
        return []


def _entity_to_wiki_slugs(name: str) -> list[str]:
    """将图谱实体名称映射为可能的 wiki slug 候选"""
    import re as _re

    candidates = [name]
    # kebab-case
    kebab = _re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", name).strip("-").lower()
    if kebab and kebab != name:
        candidates.append(kebab)
    # 常见前缀映射
    for prefix in ["host-", "service-", "component-", "incident-"]:
        if not name.lower().startswith(prefix):
            candidates.append(f"{prefix}{name}")
    return candidates
